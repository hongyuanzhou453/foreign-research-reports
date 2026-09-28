#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
organize_multidim_files.py
外资研报多维符号链接整理脚本：
支持按板块（--by sector）、按公司（--by company）、按观点（--by stance）或全部（--by all）创建层级符号链接。
严格遵循 AGENTS.md：默认执行 --dry-run 预演，报告拟建目录数、链接数与样本路径。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter
from pathlib import Path

from lib.multidim_views import canonicalize_company
from lib.paths import BASE_DIR, CATALOGUE_DIR, OUTPUT_DIR, YEARS

DEFAULT_META_DIR = OUTPUT_DIR / "classified_with_summary"


def sanitize_dirname(name: str) -> str:
    """清理目录名：去除不合法字符，截断过长名称"""
    if not name:
        return "_未命名"
    name = re.sub(r'[/\\:*?"<>|]', '_', name)
    name = name.strip(' .')
    if len(name) > 60:
        name = name[:57] + "..."
    return name or "_未命名"


def plan_symlink(src: str, dst: str) -> tuple[str, str]:
    """预演符号链接创建"""
    if not os.path.lexists(dst):
        return "create", dst
    if os.path.islink(dst) and os.readlink(dst) == src:
        return "exists_same", dst

    base, ext = os.path.splitext(dst)
    counter = 2
    final_path = f"{base}_{counter}{ext}"
    while os.path.lexists(final_path):
        if os.path.islink(final_path) and os.readlink(final_path) == src:
            return "exists_same", final_path
        counter += 1
        final_path = f"{base}_{counter}{ext}"
    return "conflict", final_path


def load_all_reports(meta_dir: Path, years: list[str]) -> list[dict]:
    import json
    reports = []
    for y in years:
        p = meta_dir / f"{y}_report_meta.jsonl"
        if not p.is_file():
            p = OUTPUT_DIR / f"{y}_report_meta.jsonl"
        if not p.is_file():
            continue
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    try:
                        reports.append(json.loads(line))
                    except Exception:
                        pass
    return reports


def organize_multidim(
    dimension: str,
    reports: list[dict],
    target_root: Path,
    dry_run: bool = True,
    min_company_reports: int = 2,
):
    print(f"\n{'='*60}")
    print(f"📁 整理维度: [{dimension.upper()}] " + ("(🔍 仅预演 DRY-RUN，未修改磁盘)" if dry_run else "(⚡ 实际执行 APPLY)"))
    print(f"{'='*60}")

    stats = Counter()
    sample_links = []

    for r in reports:
        src = r.get("filepath", "")
        fn = r.get("filename", "")
        if not os.path.exists(src):
            stats["skipped_missing_src"] += 1
            continue

        l1 = r.get("industry_l1", "其他")
        l2 = r.get("industry_l2") or "行业综合"
        comp = canonicalize_company(r.get("company_name", ""), r.get("stock_code", ""))
        ticker = r.get("stock_code", "")
        rating = r.get("rating", "")
        action = r.get("rating_action", "")

        target_dirs: list[Path] = []

        if dimension in ("sector", "all"):
            # 板块维度: 目标根/按板块/一级行业/二级行业/
            sec_dir = target_root / "按板块" / sanitize_dirname(l1) / sanitize_dirname(l2)
            target_dirs.append(sec_dir)

        if dimension in ("company", "all") and comp:
            # 公司维度: 目标根/按公司/公司名(代码)/
            comp_label = f"{comp}（{ticker}）" if ticker else comp
            comp_dir = target_root / "按公司" / sanitize_dirname(comp_label)
            target_dirs.append(comp_dir)

        if dimension in ("stance", "all"):
            # 观点维度:
            # 1. 谨慎看空与评级下调
            if rating in ("卖出", "减持") or action == "下调":
                target_dirs.append(target_root / "按观点" / "谨慎看空与评级下调")
            # 2. 评级上调与强力推荐
            if action == "上调" or (rating == "买入" and action == "首次覆盖"):
                target_dirs.append(target_root / "按观点" / "评级上调与强力推荐")
            # 3. 积极看多 (买入/增持)
            elif rating in ("买入", "增持"):
                target_dirs.append(target_root / "按观点" / "积极看多_买入与增持")
            # 4. 中性观望
            elif rating == "中性":
                target_dirs.append(target_root / "按观点" / "中性观望_持有")
            # 5. 宏观与策略
            if l1 == "宏观与策略":
                target_dirs.append(target_root / "按观点" / "宏观与策略研报")

        for t_dir in target_dirs:
            dst = t_dir / fn
            status, final_dst = plan_symlink(src, str(dst))
            stats[status] += 1
            if len(sample_links) < 5:
                sample_links.append((src, final_dst, status))

            if not dry_run:
                os.makedirs(t_dir, exist_ok=True)
                if status == "create":
                    try:
                        os.symlink(src, final_dst)
                    except OSError as e:
                        stats["error"] += 1
                elif status == "conflict":
                    try:
                        os.symlink(src, final_dst)
                    except OSError as e:
                        stats["error"] += 1

    print(f"\n📊 统计摘要:")
    print(f"   拟创建链接: {stats['create']:,} 个")
    print(f"   已存在相同: {stats['exists_same']:,} 个")
    print(f"   重名序号冲突: {stats['conflict']:,} 个")
    print(f"   缺失源文件跳过: {stats['skipped_missing_src']:,} 个")

    print("\n🔍 链接样本示例 (前 5 条):")
    for s_src, s_dst, s_stat in sample_links:
        print(f"   [{s_stat}] {os.path.basename(s_src)}")
        print(f"       ➔ {s_dst}")


def main():
    parser = argparse.ArgumentParser(description="外资研报多维符号链接整理工具")
    parser.add_argument("--dimension", choices=["sector", "company", "stance", "all"], default="all", help="整理维度：sector, company, stance, all（默认 all）")
    parser.add_argument("--meta-dir", type=Path, default=DEFAULT_META_DIR, help="元数据目录")
    parser.add_argument("--target-root", type=Path, default=CATALOGUE_DIR / "多维分类", help="目标符号链接根目录（默认 整理后/多维分类）")
    parser.add_argument("--apply", action="store_true", help="实际创建符号链接（默认 dry-run 仅预演）")
    parser.add_argument("--year", default="all", help="年份：2025, 2026, all")
    args = parser.parse_args()

    years = ["2025", "2026"] if args.year == "all" else [args.year]
    print(f"📂 读取元数据: {args.meta_dir}...")
    reports = load_all_reports(args.meta_dir, years)
    print(f"📄 载入研报记录: {len(reports):,} 篇")

    organize_multidim(
        dimension=args.dimension,
        reports=reports,
        target_root=args.target_root,
        dry_run=not args.apply,
    )


if __name__ == "__main__":
    main()
