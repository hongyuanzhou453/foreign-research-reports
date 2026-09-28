#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_summary_classification_eval.py
评估并比对结合大模型摘要后的分类增强效果。
对比官方元数据 (output/) 与增强元数据 (output/classified_with_summary/)。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from collections import Counter, defaultdict
from pathlib import Path

from lib.paths import OUTPUT_DIR, YEARS

DEFAULT_STAGING_DIR = OUTPUT_DIR / "classified_with_summary"


def load_jsonl(path: Path) -> dict[str, dict]:
    """以 filename 为 key 加载 JSONL"""
    if not path.is_file():
        return {}
    data = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            fn = item.get("filename")
            if fn:
                data[fn] = item
    return data


def evaluate_year(year: str, base_dir: Path, staging_dir: Path) -> dict:
    base_file = base_dir / f"{year}_report_meta.jsonl"
    stage_file = staging_dir / f"{year}_report_meta.jsonl"

    base_data = load_jsonl(base_file)
    stage_data = load_jsonl(stage_file)

    if not base_data or not stage_data:
        return {}

    common_keys = set(base_data.keys()) & set(stage_data.keys())
    common_total = len(common_keys)
    stage_total = len(stage_data)
    new_in_stage = len(stage_data) - common_total

    # 同集指标统计（苹果比苹果）
    base_stats = {
        "other": sum(1 for k in common_keys if base_data[k].get("industry_l1") == "其他"),
        "has_company": sum(1 for k in common_keys if base_data[k].get("company_name")),
        "has_rating": sum(1 for k in common_keys if base_data[k].get("rating")),
        "has_l2": sum(1 for k in common_keys if base_data[k].get("industry_l2")),
    }
    stage_stats = {
        "other": sum(1 for k in common_keys if stage_data[k].get("industry_l1") == "其他"),
        "has_company": sum(1 for k in common_keys if stage_data[k].get("company_name")),
        "has_rating": sum(1 for k in common_keys if stage_data[k].get("rating")),
        "has_l2": sum(1 for k in common_keys if stage_data[k].get("industry_l2")),
    }

    # 全量增强数据统计
    stage_all_stats = {
        "other": sum(1 for r in stage_data.values() if r.get("industry_l1") == "其他"),
        "has_company": sum(1 for r in stage_data.values() if r.get("company_name")),
        "has_rating": sum(1 for r in stage_data.values() if r.get("rating")),
        "has_l2": sum(1 for r in stage_data.values() if r.get("industry_l2")),
    }

    # 行业分布（同集）
    base_l1 = Counter(base_data[k].get("industry_l1", "其他") for k in common_keys)
    stage_l1 = Counter(stage_data[k].get("industry_l1", "其他") for k in common_keys)

    # 样本提取：解决的“其他”报告
    resolved_other = []
    for k in common_keys:
        b_meta = base_data[k]
        if b_meta.get("industry_l1") == "其他":
            s_meta = stage_data.get(k)
            if s_meta and s_meta.get("industry_l1") != "其他":
                resolved_other.append({
                    "filename": k,
                    "old_l1": "其他",
                    "new_l1": s_meta.get("industry_l1", ""),
                    "new_l2": s_meta.get("industry_l2", ""),
                    "company_name": s_meta.get("company_name", ""),
                    "stock_code": s_meta.get("stock_code", ""),
                    "rating": s_meta.get("rating", ""),
                })

    # 样本提取：新补全公司的典型报告
    new_companies = []
    for k in common_keys:
        b_meta = base_data[k]
        if not b_meta.get("company_name"):
            s_meta = stage_data.get(k)
            if s_meta and s_meta.get("company_name"):
                new_companies.append({
                    "filename": k,
                    "company_name": s_meta.get("company_name", ""),
                    "stock_code": s_meta.get("stock_code", ""),
                    "industry_l1": s_meta.get("industry_l1", ""),
                    "rating": s_meta.get("rating", ""),
                })

    return {
        "year": year,
        "total": common_total,
        "stage_total": stage_total,
        "new_in_stage": new_in_stage,
        "base_stats": base_stats,
        "stage_stats": stage_stats,
        "stage_all_stats": stage_all_stats,
        "base_l1": dict(base_l1),
        "stage_l1": dict(stage_l1),
        "resolved_other": resolved_other,
        "new_companies": new_companies,
    }


def main():
    parser = argparse.ArgumentParser(description="评估大模型摘要辅助分类增强效果")
    parser.add_argument("--base-dir", type=Path, default=OUTPUT_DIR, help="基准元数据目录")
    parser.add_argument("--staging-dir", type=Path, default=DEFAULT_STAGING_DIR, help="增强元数据目录")
    args = parser.parse_args()

    os.makedirs(args.staging_dir, exist_ok=True)
    report_lines = []
    w = report_lines.append

    w("# 外资研报结合大模型摘要分类增强评估报告\n")

    summary_stats = {}
    all_resolved = []

    for year in YEARS:
        res = evaluate_year(year, args.base_dir, args.staging_dir)
        if not res:
            continue
        summary_stats[year] = res
        all_resolved.extend(res["resolved_other"])

        total = res["total"]
        bs = res["base_stats"]
        ss = res["stage_stats"]

        w(f"## {year} 年分类增强核心指标\n")
        w(f"- **总报告数**: {total:,} 篇")
        w(f"- **未分类（其他）**: {bs['other']:,} ({bs['other']/total*100:.2f}%) ➔ **{ss['other']:,} ({ss['other']/total*100:.2f}%)** [减少 {bs['other'] - ss['other']:,} 篇, 解决率 {(bs['other'] - ss['other'])/bs['other']*100:.1f}%]")
        w(f"- **公司名识别**: {bs['has_company']:,} ({bs['has_company']/total*100:.1f}%) ➔ **{ss['has_company']:,} ({ss['has_company']/total*100:.1f}%)** [新增 +{ss['has_company'] - bs['has_company']:,} 篇]")
        w(f"- **投资评级识别**: {bs['has_rating']:,} ({bs['has_rating']/total*100:.1f}%) ➔ **{ss['has_rating']:,} ({ss['has_rating']/total*100:.1f}%)** [新增 +{ss['has_rating'] - bs['has_rating']:,} 篇]")
        w(f"- **二级子行业定位**: {bs['has_l2']:,} ({bs['has_l2']/total*100:.1f}%) ➔ **{ss['has_l2']:,} ({ss['has_l2']/total*100:.1f}%)** [提升 +{ss['has_l2'] - bs['has_l2']:,} 篇]\n")

        w(f"### {year} 年一级行业分布对比\n")
        w("| 行业 | 基准数量 | 基准占比 | 增强后数量 | 增强后占比 | 变化 |")
        w("|------|----------|----------|------------|------------|------|")
        all_industries = sorted(set(list(res["base_l1"].keys()) + list(res["stage_l1"].keys())))
        # 把其他放最后
        if "其他" in all_industries:
            all_industries.remove("其他")
            all_industries.append("其他")

        for ind in all_industries:
            b_cnt = res["base_l1"].get(ind, 0)
            s_cnt = res["stage_l1"].get(ind, 0)
            diff = s_cnt - b_cnt
            diff_str = f"+{diff:,}" if diff > 0 else (f"{diff:,}" if diff < 0 else "0")
            w(f"| {ind} | {b_cnt:,} | {b_cnt/total*100:.1f}% | {s_cnt:,} | {s_cnt/total*100:.1f}% | {diff_str} |")
        w("\n")

        # 典型示例
        w(f"### {year} 年从“其他”解决为具体行业的代表性样例\n")
        w("| 文件名 | 原分类 | 增强后一级行业 | 增强后二级行业 | 识别公司 | 股票代码 | 识别评级 |")
        w("|--------|--------|----------------|----------------|----------|----------|----------|")
        for sample in res["resolved_other"][:15]:
            fn_trunc = sample["filename"][:45] + ("..." if len(sample["filename"]) > 45 else "")
            w(f"| `{fn_trunc}` | 其他 | **{sample['new_l1']}** | {sample['new_l2'] or '-'} | {sample['company_name'] or '-'} | {sample['stock_code'] or '-'} | {sample['rating'] or '-'} |")
        w("\n---\n")

    # 写 Markdown 报告
    report_file = args.staging_dir / "summary_enhancement_report.md"
    report_file.write_text("\n".join(report_lines), encoding="utf-8")

    # 写样例 CSV
    csv_file = args.staging_dir / "resolved_other_samples.csv"
    if all_resolved:
        with open(csv_file, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["filename", "old_l1", "new_l1", "new_l2", "company_name", "stock_code", "rating"])
            writer.writeheader()
            writer.writerows(all_resolved)

    # 终端打印核心摘要
    print("\n" + "=" * 60)
    print("📈 外资研报结合大模型摘要分类增强评估结果")
    print("=" * 60)
    for year, res in summary_stats.items():
        tot = res["total"]
        bo = res["base_stats"]["other"]
        so = res["stage_stats"]["other"]
        bc = res["base_stats"]["has_company"]
        sc = res["stage_stats"]["has_company"]
        br = res["base_stats"]["has_rating"]
        sr = res["stage_stats"]["has_rating"]
        print(f"\n【{year}年】总数: {tot:,} 篇")
        print(f"  · 未分类(其他): {bo:,} ({bo/tot*100:.2f}%) ➔ {so:,} ({so/tot*100:.2f}%)  [减少 {bo-so:,} 篇! 解决率 {(bo-so)/bo*100:.1f}%]")
        print(f"  · 公司识别数:   {bc:,} ({bc/tot*100:.1f}%) ➔ {sc:,} ({sc/tot*100:.1f}%)  [+ {sc-bc:,} 篇]")
        print(f"  · 投资评级数:   {br:,} ({br/tot*100:.1f}%) ➔ {sr:,} ({sr/tot*100:.1f}%)  [+ {sr-br:,} 篇]")

    print(f"\n📄 详细评估报告已写入: {report_file}")
    print(f"📊 消除未分类明细已写入: {csv_file}")
    print("=" * 60 + "\n")


if __name__ == "__main__":
    main()
