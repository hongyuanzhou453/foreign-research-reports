#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
外资研报文件整理脚本
读取分类元数据(JSONL)，按 行业/子行业/公司 层级创建目录结构，并用符号链接指向原文件

用法:
    python3 organize_files.py --year 2025
    python3 organize_files.py --year 2026
    python3 organize_files.py --year all          # 整理所有年份
"""

import os
import re
import json
import argparse
from pathlib import Path
from collections import defaultdict, Counter


# ============================================================
# 工具函数
# ============================================================

def sanitize_dirname(name: str) -> str:
    """清理目录名：去除不合法字符，截断过长名称"""
    if not name:
        return "_未命名"
    # 替换文件系统不合法字符
    name = re.sub(r'[/\\:*?"<>|]', '_', name)
    # 去掉首尾空格和点
    name = name.strip(' .')
    # 截断过长名称（最长80字符）
    if len(name) > 80:
        name = name[:77] + "..."
    # 空名称兜底
    if not name:
        return "_未命名"
    return name


def get_company_dir_name(company_name: str, stock_code: str) -> str:
    """
    生成公司目录名
    格式: 公司名（代码.交易所）或仅公司名
    """
    if not company_name:
        return ""
    name = sanitize_dirname(company_name)
    if stock_code:
        name = f"{name}（{stock_code}）"
    return name


def create_symlink(src: str, dst: str, overwrite: bool = False) -> bool:
    """创建符号链接，处理已存在的情况"""
    if os.path.lexists(dst):
        if overwrite:
            os.remove(dst)
        else:
            status, final_path = plan_symlink(src, dst)
            if status == "exists_same":
                return True  # 已存在且正确
            dst = final_path
    try:
        os.symlink(src, dst)
        return True
    except OSError as e:
        print(f"  ⚠️ 创建链接失败: {dst} → {src} ({e})")
        return False


def plan_symlink(src: str, dst: str) -> tuple[str, str]:
    """
    预演符号链接创建。
    返回 (status, final_path):
    - create: 目标不存在，会创建
    - exists_same: 已存在且指向同一源文件
    - conflict: 目标存在但不是同一链接，会追加序号
    """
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


# ============================================================
# 主逻辑
# ============================================================

def organize_year(jsonl_path: str, output_root: str, year: str, dry_run: bool = False):
    """整理单个年份的研报文件"""
    print(f"\n{'='*60}")
    print(f"📅 整理 {year} 年研报" + ("（dry-run）" if dry_run else ""))
    print(f"{'='*60}")

    # 检查JSONL文件
    if not os.path.exists(jsonl_path):
        print(f"❌ 元数据文件不存在: {jsonl_path}")
        print(f"   请先运行: python3 classify_reports.py --year {year}")
        return

    # 读取元数据
    reports = []
    with open(jsonl_path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line:
                reports.append(json.loads(line))

    print(f"📄 读取到 {len(reports):,} 条记录")

    # 统计
    stats = {
        'total': 0,
        'linked': 0,
        'skipped_no_file': 0,
        'skipped_no_industry': 0,
        'dirs_created': 0,
        'existing_links': 0,
        'conflicts': 0,
        'by_industry': Counter(),
        'by_l2': Counter(),
        'by_company': Counter(),
    }
    conflict_samples = []

    # 年份输出目录
    year_dir = os.path.join(output_root, f"{year}年")
    planned_dirs = set()
    if dry_run:
        if not os.path.exists(year_dir):
            planned_dirs.add(year_dir)
    else:
        os.makedirs(year_dir, exist_ok=True)

    # 按层级分组处理
    # 结构: 行业/子行业/公司/文件
    for r in reports:
        stats['total'] += 1
        filepath = r['filepath']
        filename = r['filename']

        # 检查源文件是否存在
        if not os.path.exists(filepath):
            stats['skipped_no_file'] += 1
            continue

        # 确定目标路径
        l1 = r.get('industry_l1', '其他')
        l2 = r.get('industry_l2', '')
        company_name = r.get('company_name', '')
        stock_code = r.get('stock_code', '')

        if l1 == '其他':
            # 未分类文件 → 年份/未分类/
            target_dir = os.path.join(year_dir, "未分类")
        elif not l2:
            # 无子行业 → 年份/行业/综合/
            target_dir = os.path.join(year_dir, sanitize_dirname(l1), "综合")
        elif company_name:
            # 有公司 → 年份/行业/子行业/公司/
            target_dir = os.path.join(
                year_dir,
                sanitize_dirname(l1),
                sanitize_dirname(l2),
                get_company_dir_name(company_name, stock_code)
            )
        else:
            # 无公司（行业报告）→ 年份/行业/子行业/[行业总览]/
            target_dir = os.path.join(
                year_dir,
                sanitize_dirname(l1),
                sanitize_dirname(l2),
                "[行业总览]"
            )

        # 创建目录或 dry-run 记录
        if not os.path.exists(target_dir) and target_dir not in planned_dirs:
            if dry_run:
                planned_dirs.add(target_dir)
            else:
                os.makedirs(target_dir, exist_ok=True)
            stats['dirs_created'] += 1

        # 创建符号链接或 dry-run 记录
        target_path = os.path.join(target_dir, filename)
        if dry_run:
            link_status, final_path = plan_symlink(filepath, target_path)
            link_ok = True
            if link_status == "exists_same":
                stats['existing_links'] += 1
            else:
                stats['linked'] += 1
                if link_status == "conflict":
                    stats['conflicts'] += 1
                    if len(conflict_samples) < 10:
                        conflict_samples.append((target_path, final_path))
        else:
            link_ok = create_symlink(filepath, target_path)

        if link_ok:
            if not dry_run:
                stats['linked'] += 1
            stats['by_industry'][l1] += 1
            if l2:
                stats['by_l2'][f"{l1}/{l2}"] += 1
            if company_name:
                stats['by_company'][f"{l1}/{l2}/{company_name}"] += 1

    # 打印统计
    print(f"\n📊 整理统计:")
    print(f"   总文件: {stats['total']:,}")
    if dry_run:
        print(f"   计划新增链接: {stats['linked']:,}")
        print(f"   已存在正确链接: {stats['existing_links']:,}")
    else:
        print(f"   已链接: {stats['linked']:,}")
    print(f"   源文件不存在: {stats['skipped_no_file']:,}")
    print(f"   {'计划新建目录' if dry_run else '新建目录'}: {stats['dirs_created']:,}")
    print(f"   命名冲突需追加序号: {stats['conflicts']:,}")

    if conflict_samples:
        print(f"\n⚠️ 命名冲突样例:")
        for original, final_path in conflict_samples:
            print(f"   {original} -> {final_path}")

    print(f"\n📁 行业分布:")
    linked_total = stats['linked'] + stats['existing_links'] if dry_run else stats['linked']
    for industry, cnt in stats['by_industry'].most_common():
        pct = cnt / linked_total * 100 if linked_total > 0 else 0
        print(f"   {industry}: {cnt:,} ({pct:.1f}%)")

    # 生成目录索引
    if dry_run:
        print(f"\n🧪 dry-run 完成：未创建目录、未创建链接、未写入索引")
    else:
        _generate_folder_index(year_dir, year)


def _generate_folder_index(root_dir: str, year: str):
    """为整理后的目录生成一个简洁的索引文件"""
    index_path = os.path.join(root_dir, "_目录索引.txt")
    lines = []
    lines.append(f"{'='*60}")
    lines.append(f"  {year}年 外资研报分类目录索引")
    lines.append(f"  生成时间: {__import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append(f"{'='*60}")
    lines.append("")

    # 遍历目录结构
    for l1_dir in sorted(os.listdir(root_dir)):
        l1_path = os.path.join(root_dir, l1_dir)
        if not os.path.isdir(l1_path) or l1_dir.startswith('.'):
            continue
        if l1_dir == "_目录索引.txt":
            continue

        # 统计一级目录下的PDF文件数
        l1_count = _count_pdfs(l1_path)
        lines.append(f"📂 {l1_dir}/ ({l1_count:,} 篇)")

        for l2_dir in sorted(os.listdir(l1_path)):
            l2_path = os.path.join(l1_path, l2_dir)
            if not os.path.isdir(l2_path) or l2_dir.startswith('.'):
                continue
            l2_count = _count_pdfs(l2_path)
            lines.append(f"  📁 {l2_dir}/ ({l2_count:,} 篇)")

            # 列出公司级目录
            company_dirs = []
            for item in sorted(os.listdir(l2_path)):
                item_path = os.path.join(l2_path, item)
                if os.path.isdir(item_path) and not item.startswith('.'):
                    cnt = _count_pdfs(item_path)
                    company_dirs.append((item, cnt))

            if company_dirs:
                # 只显示前20个公司，太多则省略
                for name, cnt in company_dirs[:20]:
                    lines.append(f"    📄 {name}/ ({cnt} 篇)")
                if len(company_dirs) > 20:
                    lines.append(f"    ... 还有 {len(company_dirs) - 20} 个公司目录")

        lines.append("")

    with open(index_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    print(f"📋 目录索引已生成: {index_path}")


def _count_pdfs(directory: str) -> int:
    """统计目录下（含子目录）的PDF链接/文件数量"""
    count = 0
    for dirpath, dirnames, filenames in os.walk(directory):
        for fn in filenames:
            if fn.lower().endswith('.pdf') and not fn.startswith('._'):
                count += 1
    return count


# ============================================================
# 入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="外资研报文件整理（按分类层级创建符号链接目录）")
    parser.add_argument("--year", default="all",
                        help="年份 (2025/2026/all，默认all)")
    parser.add_argument("--output", default=None,
                        help="输出根目录（默认: 外资研报/整理后/）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只预演目录和符号链接创建，不写入任何文件")
    args = parser.parse_args()

    # 设置路径
    base_dir = Path(__file__).parent
    output_root = args.output or str(base_dir / "整理后")

    print(f"🎯 目标目录: {output_root}")

    if args.year == "all":
        # 检查可用的JSONL文件
        for year in ["2025", "2026"]:
            jsonl_path = str(base_dir / "output" / f"{year}_report_meta.jsonl")
            if os.path.exists(jsonl_path):
                organize_year(jsonl_path, output_root, year, dry_run=args.dry_run)
            else:
                print(f"\n⚠️ {year}年元数据不存在: {jsonl_path}")
                print(f"   请先运行: python3 classify_reports.py --year {year}")
    else:
        jsonl_path = str(base_dir / "output" / f"{args.year}_report_meta.jsonl")
        organize_year(jsonl_path, output_root, args.year, dry_run=args.dry_run)

    if args.dry_run:
        print(f"\n✅ dry-run 完成！目标目录: {output_root}")
        print(f"   提示: 本次未写入任何整理结果")
    else:
        print(f"\n✅ 整理完成！文件位于: {output_root}")
        print(f"   提示: 原始文件未被移动，新目录中为符号链接")


if __name__ == "__main__":
    main()
