#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_multidim_classification.py
生成外资研报库的多维度立体分类视图：
1. 按板块与精细子赛道 (By Sector & Sub-industries) -> index_by_sector.md
2. 按研究类型与报告形态 (By Report Type) -> index_by_report_type.md
3. 按市场地域与资产类别 (By Market & Geography) -> index_by_market.md
4. 按核心投资主题与大趋势 (By Thematic Megatrends) -> index_by_theme.md
5. 按公司覆盖与机构共识 (By Company & Consensus) -> index_by_company.md
6. 按观点立场与Alpha信号 (By Stance, Rating & Actions) -> index_by_stance.md
7. 多维度综合导航总览 (Multidimensional Overview) -> multidim_overview.md
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from config import INDUSTRY_ORDER
from lib.multidim_views import (
    MARKET_REGION_ORDER,
    REPORT_TYPE_ORDER,
    THEME_ORDER,
    aggregate_by_company,
    aggregate_by_market,
    aggregate_by_report_type,
    aggregate_by_sector,
    aggregate_by_stance,
    aggregate_by_theme,
)
from lib.paths import OUTPUT_DIR, YEARS

DEFAULT_META_DIR = OUTPUT_DIR / "classified_with_summary"
DEFAULT_VIEWS_DIR = OUTPUT_DIR / "views"


def load_reports_from_dir(meta_dir: Path, years: list[str]) -> list[dict]:
    """读取指定年份的元数据 JSONL"""
    reports = []
    for y in years:
        p = meta_dir / f"{y}_report_meta.jsonl"
        if not p.is_file():
            # 尝试回退到 output/
            p = OUTPUT_DIR / f"{y}_report_meta.jsonl"
        if not p.is_file():
            continue
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        reports.append(json.loads(line))
                    except Exception:
                        pass
    return reports


# ============================================================
# Markdown 视图生成器
# ============================================================

def generate_company_view_md(companies: list[dict], output_path: Path, year_label: str):
    """生成按公司维度的聚合 Markdown 索引"""
    lines = []
    w = lines.append

    total_comps = len(companies)
    top_comps = [c for c in companies if c["report_count"] >= 3]
    w(f"# 外资研报分类索引 — 按公司聚合视角（{year_label}）\n")
    w(f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    w(f"> 覆盖公司数: {total_comps:,} 家 | 重点覆盖公司（≥3篇）: {len(top_comps):,} 家\n")
    w("---\n")

    w("## 重点覆盖公司观点共识总览（Top 100）\n")
    w("| 序号 | 公司名称 | 代码 | 一级行业 | 研报数 | 券商数 | 观点共识 | 评级分布(买入/中性/卖出) | 最新研报日期 |")
    w("|:---:|:---|:---:|:---|:---:|:---:|:---:|:---:|:---:|")

    for idx, c in enumerate(top_comps[:100], 1):
        rates = c["ratings"]
        b_cnt = c["bullish_count"]
        n_cnt = c["neutral_count"]
        be_cnt = c["bearish_count"]
        dist_str = f"{b_cnt} / {n_cnt} / {be_cnt}"
        ticker_str = f"`{c['stock_code']}`" if c['stock_code'] else "-"
        w(f"| {idx} | **[{c['company_name']}](#{c['company_name']})** | {ticker_str} | {c['industry_l1']} | {c['report_count']} 篇 | {c['broker_count']} 家 | **{c['consensus']}** | {dist_str} | {c['latest_date'] or '-'} |")

    w("\n---\n")

    w("## 公司研报时间线与券商观点详情\n")
    for c in top_comps[:200]:
        anchor = c["company_name"]
        code_suffix = f" (`{c['stock_code']}`)" if c["stock_code"] else ""
        w(f"### <a id=\"{anchor}\"></a>{c['company_name']}{code_suffix}\n")
        w(f"- **行业归属**: {c['industry_l1']} - {c['industry_l2'] or '综合'}")
        w(f"- **研报覆盖**: 共 {c['report_count']} 篇 | 覆盖券商: {', '.join(c['brokers'])}")
        w(f"- **观点共识**: **{c['consensus']}** (看多: {c['bullish_count']}家 | 中性: {c['neutral_count']}家 | 看空: {c['bearish_count']}家)")
        w("")
        w("| 券商 | 日期 | 评级 | 操作 | 报告标题 |")
        w("|:---|:---:|:---:|:---:|:---|")
        for r in c["reports"][:15]:
            title = r.get("topic") or r.get("filename", "").replace(".pdf", "")
            title = title[:80].replace("|", "｜")
            w(f"| {r.get('broker')} | {r.get('date') or '未知'} | {r.get('rating') or '-'} | {r.get('rating_action') or '-'} | {title} |")
        if len(c["reports"]) > 15:
            w(f"\n> ... 更多 {len(c['reports']) - 15} 篇研报略")
        w("\n")

    output_path.write_text("\n".join(lines), encoding="utf-8")


def generate_stance_view_md(stance_groups: dict, companies: list[dict], output_path: Path, year_label: str):
    """生成按观点/评级维度的 Markdown 索引"""
    lines = []
    w = lines.append

    w(f"# 外资研报分类索引 — 按观点与立场视角（{year_label}）\n")
    w(f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    w(f"> 观点统计: 评级上调 {len(stance_groups['upgrades']):,} 篇 | 评级下调 {len(stance_groups['downgrades']):,} 篇 | 首次覆盖 {len(stance_groups['initiations']):,} 篇 | 看多/买入 {len(stance_groups['strong_buy'])+len(stance_groups['overweight']):,} 篇 | 谨慎看空 {len(stance_groups['bearish']):,} 篇\n")
    w("---\n")

    # 目录
    w("## 目录\n")
    w("- [一、谨慎看空与评级下调预警池](#一谨慎看空与评级下调预警池)")
    w("- [二、评级上调与重磅推荐池](#二评级上调与重磅推荐池)")
    w("- [三、外资券商首次覆盖标的池](#三外资券商首次覆盖标的池)")
    w("- [四、重点公司多空分歧焦点池](#四重点公司多空分歧焦点池)")
    w("- [五、宏观与策略观点研报专区](#五宏观与策略观点研报专区)")
    w("\n---\n")

    # 1. 看空预警
    w("## 一、谨慎看空与评级下调预警池\n")
    w("> 包含所有被外资券商评为 **卖出 / 减持** 或 **下调评级** 的研报（机构观点罕见看空，具备高预警价值）。\n")
    w("| 券商 | 日期 | 目标公司 | 股票代码 | 评级 | 操作 | 报告标题 |")
    w("|:---|:---:|:---|:---:|:---:|:---:|:---|")
    bearish_combined = stance_groups["downgrades"] + [r for r in stance_groups["bearish"] if r not in stance_groups["downgrades"]]
    bearish_combined.sort(key=lambda x: (x.get("date") or "0000", x.get("broker", "")), reverse=True)

    for r in bearish_combined[:150]:
        title = r.get("topic") or r.get("filename", "").replace(".pdf", "")
        title = title[:80].replace("|", "｜")
        comp = r.get("company_name") or "-"
        ticker = f"`{r.get('stock_code')}`" if r.get('stock_code') else "-"
        w(f"| {r.get('broker')} | {r.get('date') or '未知'} | **{comp}** | {ticker} | **{r.get('rating') or '-'}** | **{r.get('rating_action') or '-'}** | {title} |")
    if len(bearish_combined) > 150:
        w(f"\n> ... 仅展示前 150 篇，共 {len(bearish_combined):,} 篇")
    w("\n---\n")

    # 2. 评级上调
    w("## 二、评级上调与重磅推荐池\n")
    w("> 包含外资券商明确给出 **上调评级** 操作的重点公司研报。\n")
    w("| 券商 | 日期 | 目标公司 | 股票代码 | 评级 | 操作 | 报告标题 |")
    w("|:---|:---:|:---|:---:|:---:|:---:|:---|")
    for r in stance_groups["upgrades"][:100]:
        title = r.get("topic") or r.get("filename", "").replace(".pdf", "")
        title = title[:80].replace("|", "｜")
        comp = r.get("company_name") or "-"
        ticker = f"`{r.get('stock_code')}`" if r.get('stock_code') else "-"
        w(f"| {r.get('broker')} | {r.get('date') or '未知'} | **{comp}** | {ticker} | {r.get('rating') or '-'} | **上调** | {title} |")
    if len(stance_groups["upgrades"]) > 100:
        w(f"\n> ... 仅展示前 100 篇，共 {len(stance_groups['upgrades']):,} 篇")
    w("\n---\n")

    # 3. 首次覆盖
    w("## 三、外资券商首次覆盖标的池\n")
    w("> 包含券商发布 **首次覆盖（Initiate）** 的个股，通常标志着机构建立新投研跟踪。\n")
    w("| 券商 | 日期 | 目标公司 | 股票代码 | 评级 | 报告标题 |")
    w("|:---|:---:|:---|:---:|:---|")
    for r in stance_groups["initiations"][:100]:
        title = r.get("topic") or r.get("filename", "").replace(".pdf", "")
        title = title[:80].replace("|", "｜")
        comp = r.get("company_name") or "-"
        ticker = f"`{r.get('stock_code')}`" if r.get('stock_code') else "-"
        w(f"| {r.get('broker')} | {r.get('date') or '未知'} | **{comp}** | {ticker} | {r.get('rating') or '-'} | {title} |")
    w("\n---\n")

    # 4. 多空分歧焦点池
    w("## 四、重点公司多空分歧焦点池\n")
    w("> 筛选外资大行之间既有买入又有卖出/减持评级的标的，呈现机构激烈分歧点。\n")
    w("| 公司名称 | 股票代码 | 所属行业 | 研报总数 | 看多数量 | 中性数量 | 看空数量 | 券商分歧明细 |")
    w("|:---|:---:|:---|:---:|:---:|:---:|:---:|:---|")
    divergent_comps = [c for c in companies if c["bullish_count"] > 0 and c["bearish_count"] > 0]
    divergent_comps.sort(key=lambda x: -x["bearish_count"])

    for c in divergent_comps[:50]:
        rate_detail = ", ".join(f"{k}:{v}" for k, v in c["ratings"].items())
        ticker_str = f"`{c['stock_code']}`" if c['stock_code'] else "-"
        w(f"| **{c['company_name']}** | {ticker_str} | {c['industry_l1']} | {c['report_count']} 篇 | {c['bullish_count']} 家 | {c['neutral_count']} 家 | **{c['bearish_count']} 家** | {rate_detail} |")
    w("\n---\n")

    # 5. 宏观与策略
    w("## 五、宏观与策略观点研报专区\n")
    w(f"> 共收录宏观经济、利率、外汇、全球资产配置等策略报告 {len(stance_groups['macro_calls']):,} 篇。\n")
    w("| 券商 | 日期 | 二级子板块 | 报告标题 |")
    w("|:---|:---:|:---|:---:|:---|")
    for r in stance_groups["macro_calls"][:120]:
        title = r.get("topic") or r.get("filename", "").replace(".pdf", "")
        title = title[:80].replace("|", "｜")
        l2 = r.get("industry_l2") or "宏观综合"
        w(f"| {r.get('broker')} | {r.get('date') or '未知'} | {l2} | {title} |")
    if len(stance_groups["macro_calls"]) > 120:
        w(f"\n> ... 仅展示前 120 篇，共 {len(stance_groups['macro_calls']):,} 篇")

    output_path.write_text("\n".join(lines), encoding="utf-8")


def generate_sector_view_md(sector_tree: dict, companies: list[dict], output_path: Path, year_label: str):
    """生成按板块与主题维度的 Markdown 索引"""
    lines = []
    w = lines.append

    total_reports = sum(sum(len(l2_r) for l2_r in l1_v.values()) for l1_v in sector_tree.values())
    w(f"# 外资研报分类索引 — 按板块与行业视角（{year_label}）\n")
    w(f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    w(f"> 收录研报: {total_reports:,} 篇 | 覆盖板块: {len(sector_tree)} 个一级板块\n")
    w("---\n")

    w("## 板块全景与分布统计\n")
    w("| 板块名称 | 研报数 | 占比 | 包含子行业数 | 重点覆盖标的（Top 3） |")
    w("|:---|:---:|:---:|:---:|:---|")

    sorted_l1 = sorted(sector_tree.keys(), key=lambda l1: sum(len(v) for v in sector_tree[l1].values()), reverse=True)
    l1_top_comps = defaultdict(list)
    for c in companies:
        if c["industry_l1"]:
            l1_top_comps[c["industry_l1"]].append(c["company_name"])

    for l1 in sorted_l1:
        cnt = sum(len(v) for v in sector_tree[l1].values())
        pct = cnt / total_reports * 100 if total_reports > 0 else 0
        l2_cnt = len(sector_tree[l1])
        top_c = ", ".join(l1_top_comps[l1][:3]) or "-"
        anchor = l1.replace(" ", "-")
        w(f"| **[{l1}](#{anchor})** | {cnt:,} 篇 | {pct:.1f}% | {l2_cnt} 个 | {top_c} |")

    w("\n---\n")

    for l1 in sorted_l1:
        anchor = l1.replace(" ", "-")
        l1_reports = sector_tree[l1]
        l1_total = sum(len(v) for v in l1_reports.values())
        w(f"## <a id=\"{anchor}\"></a>{l1}（共 {l1_total:,} 篇）\n")

        for l2, r_list in sorted(l1_reports.items(), key=lambda x: -len(x[1])):
            w(f"### {l2}（{len(r_list):,} 篇）\n")
            w("| 券商 | 日期 | 公司标的 | 评级 | 报告标题 |")
            w("|:---|:---:|:---|:---:|:---|")
            for r in r_list[:30]:
                title = r.get("topic") or r.get("filename", "").replace(".pdf", "")
                title = title[:80].replace("|", "｜")
                comp = r.get("company_name") or "-"
                w(f"| {r.get('broker')} | {r.get('date') or '未知'} | {comp} | {r.get('rating') or '-'} | {title} |")
            if len(r_list) > 30:
                w(f"\n> ... 仅显示前 30 篇，共 {len(r_list):,} 篇")
            w("")
        w("---\n")

    output_path.write_text("\n".join(lines), encoding="utf-8")


def generate_report_type_view_md(type_groups: dict, output_path: Path, year_label: str):
    """生成按研究类型维度的 Markdown 索引"""
    lines = []
    w = lines.append

    total_reports = sum(len(v) for v in type_groups.values())
    w(f"# 外资研报分类索引 — 按研究类型视角（{year_label}）\n")
    w(f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    w(f"> 收录研报: {total_reports:,} 篇 | 覆盖类型: {len(type_groups)} 大研究类型\n")
    w("---\n")

    w("## 研究类型全景与分布统计\n")
    w("| 研究类型 | 研报数 | 占比 | 核心特征与适用场景 | 代表性样本 |")
    w("|:---|:---:|:---:|:---|:---|")

    desc_map = {
        "公司深度研究": "首次覆盖、商业模式长逻辑拆解与长期估值空间推演，研究深度最高",
        "业绩点评与前瞻": "季报/年报业绩拆解、财报指引更新与业绩会电话快评，时效性极强",
        "调研纪要与对话": "NDR路演、管理层闭门交流要点与行业专家电话会纪要，一手增量信息密集",
        "行业深度与专题": "产业全景纵览、产业链上下游供需格局与颠覆性新赛道研判",
        "策略与宏观研判": "大类资产配置、流动性与降息降准、利率汇率与跨市场宏观趋势",
        "高频跟踪与周报": "行业周报/月报、出货量高频监测、销量景气度跟踪与数据跟踪",
        "公司快评与动态": "公司突发事件点评、订单与业务新进展、目标价小幅微调",
        "行业快评与动态": "政策动态快评、行业突发热点解读与短期边际催化剂跟踪",
    }

    for rtype in REPORT_TYPE_ORDER:
        r_list = type_groups.get(rtype, [])
        if not r_list:
            continue
        pct = len(r_list) / total_reports * 100 if total_reports > 0 else 0
        anchor = rtype.replace(" ", "-")
        desc = desc_map.get(rtype, "常规研报")
        sample_title = (r_list[0].get("topic") or r_list[0].get("filename", "").replace(".pdf", ""))[:30]
        w(f"| **[{rtype}](#{anchor})** | {len(r_list):,} 篇 | {pct:.1f}% | {desc} | {sample_title}... |")

    w("\n---\n")

    for rtype in REPORT_TYPE_ORDER:
        r_list = type_groups.get(rtype, [])
        if not r_list:
            continue
        anchor = rtype.replace(" ", "-")
        w(f"## <a id=\"{anchor}\"></a>{rtype}（共 {len(r_list):,} 篇）\n")
        w("| 券商 | 日期 | 标的/公司 | 一级行业 | 评级 | 报告标题 |")
        w("|:---|:---:|:---|:---:|:---:|:---|")
        for r in r_list[:40]:
            title = r.get("topic") or r.get("filename", "").replace(".pdf", "")
            title = title[:80].replace("|", "｜")
            comp = r.get("company_name") or "-"
            ticker = f" (`{r.get('stock_code')}`)" if r.get("stock_code") else ""
            w(f"| {r.get('broker')} | {r.get('date') or '未知'} | **{comp}**{ticker} | {r.get('industry_l1') or '-'} | {r.get('rating') or '-'} | {title} |")
        if len(r_list) > 40:
            w(f"\n> ... 仅显示前 40 篇，共 {len(r_list):,} 篇")
        w("\n---\n")

    output_path.write_text("\n".join(lines), encoding="utf-8")


def generate_market_view_md(market_groups: dict, output_path: Path, year_label: str):
    """生成按市场与地域维度的 Markdown 索引"""
    lines = []
    w = lines.append

    total_reports = sum(len(v) for v in market_groups.values())
    w(f"# 外资研报分类索引 — 按市场与地域视角（{year_label}）\n")
    w(f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    w(f"> 收录研报: {total_reports:,} 篇 | 覆盖市场: {len(market_groups)} 大市场板块\n")
    w("---\n")

    w("## 市场与地域全景与分布统计\n")
    w("| 市场/地域 | 研报数 | 占比 | 涵盖标的范围与特征 | 代表标的/主题 |")
    w("|:---|:---:|:---:|:---|:---|")

    desc_map = {
        "中国A股": "上交所主板/科创板、深交所主板/创业板、北交所上市公司",
        "中国香港/港股": "香港联交所主板上市公司、恒生指数成分股、红筹与H股",
        "中概美股": "在美挂牌的中概知名中资企业 ADR（阿里、拼多多、网易等）",
        "美股与北美市场": "标普500、纳斯达克及美股核心科技龙头与跨国巨头",
        "日本与成熟亚太": "东京交易所、台湾证交所(台积电/联发科)、韩国(三星/海力士)等",
        "中国市场与大中华综合": "聚焦中国宏观经济、消费内需、政策周期及大中华未分市场报告",
        "欧洲与新兴市场": "泛欧市场、英国、德国、印度、东南亚、拉美与中东市场",
        "全球跨市场与宏观": "全球资产配置、大宗商品、跨国宏观研究与全球战略",
    }

    for mkt in MARKET_REGION_ORDER:
        r_list = market_groups.get(mkt, [])
        if not r_list:
            continue
        pct = len(r_list) / total_reports * 100 if total_reports > 0 else 0
        anchor = mkt.replace(" ", "-")
        desc = desc_map.get(mkt, "跨市场研究")
        comp_counts = Counter(r.get("company_name") for r in r_list if r.get("company_name"))
        top_c = ", ".join([c for c, _ in comp_counts.most_common(3)]) or "宏观/综合"
        w(f"| **[{mkt}](#{anchor})** | {len(r_list):,} 篇 | {pct:.1f}% | {desc} | {top_c} |")

    w("\n---\n")

    for mkt in MARKET_REGION_ORDER:
        r_list = market_groups.get(mkt, [])
        if not r_list:
            continue
        anchor = mkt.replace(" ", "-")
        w(f"## <a id=\"{anchor}\"></a>{mkt}（共 {len(r_list):,} 篇）\n")
        w("| 券商 | 日期 | 标的/公司 | 代码 | 行业板块 | 评级 | 报告标题 |")
        w("|:---|:---:|:---|:---:|:---:|:---:|:---|")
        for r in r_list[:40]:
            title = r.get("topic") or r.get("filename", "").replace(".pdf", "")
            title = title[:80].replace("|", "｜")
            comp = r.get("company_name") or "-"
            ticker = f"`{r.get('stock_code')}`" if r.get("stock_code") else "-"
            w(f"| {r.get('broker')} | {r.get('date') or '未知'} | **{comp}** | {ticker} | {r.get('industry_l1') or '-'} | {r.get('rating') or '-'} | {title} |")
        if len(r_list) > 40:
            w(f"\n> ... 仅显示前 40 篇，共 {len(r_list):,} 篇")
        w("\n---\n")

    output_path.write_text("\n".join(lines), encoding="utf-8")


def generate_theme_view_md(theme_groups: dict, output_path: Path, year_label: str):
    """生成按核心投资主题维度的 Markdown 索引"""
    lines = []
    w = lines.append

    thematic_total = sum(len(v) for k, v in theme_groups.items() if k != "常规行业与公司基本面")
    w(f"# 外资研报分类索引 — 按核心投资主题与主线大趋势视角（{year_label}）\n")
    w(f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    w(f"> 聚焦大趋势研报: {thematic_total:,} 篇 | 核心投资主线: {len(THEME_ORDER)-1} 大趋势赛道\n")
    w("---\n")

    w("## 核心投资主题全景与分布统计\n")
    w("| 投资主题与主线 | 研报数 | 占比(主题池) | 产业逻辑与核心催化剂 | 重点覆盖标的/赛道 |")
    w("|:---|:---:|:---:|:---|:---|")

    desc_map = {
        "AI算力与大模型革命": "算力芯片、大模型军备竞赛、服务器/液冷、光模块/CPO及AI Agent应用落地",
        "半导体自主可控与先进制造": "晶圆代工产能扩张、先进制程与封装、半导体设备/材料国产化替代突破",
        "重磅创新药与生命科学": "ADC药物靶向突破、GLP-1减肥代谢药物放量、双抗研发与出海License-out",
        "具身智能与人形机器人": "特斯拉Optimus量产前瞻、减速器/丝杠/灵巧手供应链验证与产业化加速",
        "中国企业出海与全球化": "跨境电商平台突围、制造业海外产能布局、外需景气度跟踪与关税对冲策略",
        "新型电力系统与能源转型": "全球电网升级与特高压出海、大储与光储协同、海上风电与绿电消纳",
        "稳增长政策与内需复苏": "宏观逆周期调控、降息降准、专项债支持、以旧换新消费补贴与地产止跌企稳",
        "高股息红利与类固收防守": "优质央国企重估、稳定充裕自由现金流、高股息分红率与防御性资产配置",
        "常规行业与公司基本面": "涵盖各行业常规跟踪、财报季更新及非主题性日常研报",
    }

    for theme in THEME_ORDER:
        r_list = theme_groups.get(theme, [])
        if not r_list:
            continue
        pct = len(r_list) / thematic_total * 100 if (thematic_total > 0 and theme != "常规行业与公司基本面") else 0
        pct_str = f"{pct:.1f}%" if theme != "常规行业与公司基本面" else "基准底池"
        anchor = theme.replace(" ", "-")
        desc = desc_map.get(theme, "行业主题研究")
        comp_counts = Counter(r.get("company_name") for r in r_list if r.get("company_name"))
        top_c = ", ".join([c for c, _ in comp_counts.most_common(3)]) or "行业专题"
        w(f"| **[{theme}](#{anchor})** | {len(r_list):,} 篇 | {pct_str} | {desc} | {top_c} |")

    w("\n---\n")

    for theme in THEME_ORDER:
        r_list = theme_groups.get(theme, [])
        if not r_list:
            continue
        anchor = theme.replace(" ", "-")
        w(f"## <a id=\"{anchor}\"></a>{theme}（共 {len(r_list):,} 篇）\n")
        w("| 券商 | 日期 | 公司/标的 | 一级行业 | 评级 | 报告标题 |")
        w("|:---|:---:|:---|:---:|:---:|:---|")
        for r in r_list[:40]:
            title = r.get("topic") or r.get("filename", "").replace(".pdf", "")
            title = title[:80].replace("|", "｜")
            comp = r.get("company_name") or "-"
            ticker = f" (`{r.get('stock_code')}`)" if r.get("stock_code") else ""
            w(f"| {r.get('broker')} | {r.get('date') or '未知'} | **{comp}**{ticker} | {r.get('industry_l1') or '-'} | {r.get('rating') or '-'} | {title} |")
        if len(r_list) > 40:
            w(f"\n> ... 仅显示前 40 篇，共 {len(r_list):,} 篇")
        w("\n---\n")

    output_path.write_text("\n".join(lines), encoding="utf-8")


def generate_multidim_overview_md(
    companies: list[dict],
    stance_groups: dict,
    sector_tree: dict,
    type_groups: dict,
    market_groups: dict,
    theme_groups: dict,
    output_path: Path,
    year_label: str
):
    """生成多维度立体分类综合导航看板"""
    lines = []
    w = lines.append

    total_reports = sum(sum(len(l2_r) for l2_r in l1_v.values()) for l1_v in sector_tree.values())
    w(f"# 外资研报多维度立体分类总览与导航看板（{year_label}）\n")
    w(f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    w(f"> 研报总量: {total_reports:,} 篇 | 规范标的: {len(companies):,} 家 | 观点覆盖: {sum(len(v) for k, v in stance_groups.items() if k != 'macro_calls'):,} 篇\n")
    w("---\n")

    w("## 核心分类视角立体导航矩阵\n")
    w("研报库现已构建 **6 大正交视角互补** 的立体分类体系，您可以根据具体投研与配置需求选择入口：\n\n")

    w("1. 📊 **[按板块与行业视角 (index_by_sector.md)](./index_by_sector.md)**")
    w("   - 适用于**中观产业链跟踪与行业比较**；覆盖 13 大产业一级门类、67 个精细子赛道。")
    w("")
    w("2. 📑 **[按研究类型视角 (index_by_report_type.md)](./index_by_report_type.md)**")
    w("   - 适用于**研究形态筛选**；区分**公司深度、业绩点评、调研路演纪要、行业深度、策略宏观、高频周报**。")
    w("")
    w("3. 🌐 **[按市场与地域视角 (index_by_market.md)](./index_by_market.md)**")
    w("   - 适用于**跨市场资产配置与地域轮动**；划分**中国A股、港股、中概美股、美股核心、日本与成熟亚太、新兴市场与全球**。")
    w("")
    w("4. 🚀 **[按核心投资主题视角 (index_by_theme.md)](./index_by_theme.md)**")
    w("   - 适用于**大趋势主线捕获**；追踪**AI算力、半导体自主可控、创新药、人形机器人、供应链出海、新型电网、稳增长复苏、高股息红利**。")
    w("")
    w("5. 🏢 **[按公司与共识视角 (index_by_company.md)](./index_by_company.md)**")
    w("   - 适用于**个股微观研究与财报季跟踪**；呈现 6,000+ 家标的的外资机构覆盖度、多空共识标签与券商评级矩阵。")
    w("")
    w("6. 🎯 **[按观点与立场视角 (index_by_stance.md)](./index_by_stance.md)**")
    w("   - 适用于**挖掘 Alpha、发现机构分歧与风险防范**；专设**看空预警池、评级上调池、首次覆盖池与多空激烈分歧池**。")
    w("")
    w("7. 🔥 **[热点公司多券商观点精粹专刊 (hot_companies_views_digest.md)](./hot_companies_views_digest.md)**")
    w("   - 适用于**核心热点公司研报观点一站式对照查阅**；系统化梳理英伟达、苹果、台积电、腾讯、小米、美团、泡泡玛特、特斯拉、宁德时代等 32 家核心热点标的各大外资投行（高盛、摩根士丹利、瑞银、小摩、花旗等）的最新研报核心论据与多空辩论焦点。")
    w("")
    w("8. ⚡ **[热点公司多空分歧与观点演变深度专报 (hot_companies_divergence_and_trends.md)](./hot_companies_divergence_and_trends.md)**")
    w("   - 适用于**穿透机构认知冲突与评级异动轨迹**；深度解剖泡泡玛特（买14 vs 卖8）、拼多多（集体下调至中性）、特斯拉（AI期权 vs 汽车毛利）、宁德时代（5次密集上修）、药明康德（6次超预期上修）等十大博弈标的之底层论辩。")
    w("")
    w("9. 🌐 **[热点公司多空分歧与观点演变交互式 HTML 专报门户 (hot_companies_divergence_report.html)](./hot_companies_divergence_report.html)**")
    w("   - 适用于**机构级交互式深度查阅与关键报表分析**；涵盖 12 大最具博弈价值龙头（英伟达、泡泡玛特、拼多多、特斯拉、宁德时代、苹果、华虹半导体、理想汽车、药明康德、美团、ASML、小米集团），**直接提取外资大行真实财务与运营预测表格，并提供深度投研解析**；支持一键切换与 [12 份独立 HTML 专报导出](./reports/)。")
    w("\n---\n")

    # 核心统计快照
    w("## 核心视角数据快照\n")

    # 1. 行业板块
    w("### 1. 行业板块 Top 5 分布")
    w("| 排名 | 板块名称 | 研报数量 | 占比 | 重点标的 | 详细索引 |")
    w("|:---:|:---|:---:|:---:|:---|:---|")
    sorted_l1 = sorted(sector_tree.keys(), key=lambda l1: sum(len(v) for v in sector_tree[l1].values()), reverse=True)
    for idx, l1 in enumerate(sorted_l1[:5], 1):
        cnt = sum(len(v) for v in sector_tree[l1].values())
        pct = cnt / total_reports * 100 if total_reports > 0 else 0
        w(f"| {idx} | **{l1}** | {cnt:,} 篇 | {pct:.1f}% | [查看子行业](./index_by_sector.md#{l1.replace(' ', '-')}) | [板块研报](./index_by_sector.md#{l1.replace(' ', '-')}) |")
    w("")

    # 2. 研究类型
    w("### 2. 研究类型分布快照")
    w("| 研究类型 | 研报数量 | 占比 | 特征说明 | 详情入口 |")
    w("|:---|:---:|:---:|:---|:---|")
    for rtype in REPORT_TYPE_ORDER[:6]:
        r_list = type_groups.get(rtype, [])
        pct = len(r_list) / total_reports * 100 if total_reports > 0 else 0
        w(f"| **{rtype}** | {len(r_list):,} 篇 | {pct:.1f}% | 详见类型索引 | [进入列表](./index_by_report_type.md#{rtype}) |")
    w("")

    # 3. 市场地域
    w("### 3. 市场与地域分布快照")
    w("| 市场/地域 | 研报数量 | 占比 | 包含标的范围 | 详情入口 |")
    w("|:---|:---:|:---:|:---|:---|")
    for mkt in MARKET_REGION_ORDER:
        r_list = market_groups.get(mkt, [])
        pct = len(r_list) / total_reports * 100 if total_reports > 0 else 0
        w(f"| **{mkt}** | {len(r_list):,} 篇 | {pct:.1f}% | 涵盖该市场个股与专题 | [进入列表](./index_by_market.md#{mkt}) |")
    w("")

    # 4. 投资主题
    w("### 4. 核心投资主题与大趋势前 5")
    w("| 投资主线 | 研报数量 | 行业热度 | 详情入口 |")
    w("|:---|:---:|:---:|:---|")
    sorted_themes = [t for t in THEME_ORDER if t != "常规行业与公司基本面"]
    sorted_themes.sort(key=lambda t: len(theme_groups.get(t, [])), reverse=True)
    for t in sorted_themes[:5]:
        r_list = theme_groups.get(t, [])
        w(f"| **{t}** | {len(r_list):,} 篇 | ⭐⭐⭐⭐⭐ | [查看主题研报](./index_by_theme.md#{t}) |")
    w("")

    # 5. 覆盖度最高热门标的
    w("### 5. 覆盖度最高的热门标的 Top 10（及多空共识）")
    w("| 公司名称 | 代码 | 一级行业 | 研报数 | 券商数 | 机构观点共识 |")
    w("|:---|:---:|:---|:---:|:---:|:---:|")
    for c in companies[:10]:
        t_str = f"`{c['stock_code']}`" if c['stock_code'] else "-"
        w(f"| **[{c['company_name']}](./index_by_company.md#{c['company_name']})** | {t_str} | {c['industry_l1']} | {c['report_count']} 篇 | {c['broker_count']} 家 | **{c['consensus']}** ({c['bullish_count']}买/{c['neutral_count']}中/{c['bearish_count']}卖) |")
    w("")

    # 6. 观点立场
    w("### 6. 观点立场与异动矩阵")
    w("| 观点立场 | 研报篇数 | 核心特征说明 | 详情入口 |")
    w("|:---|:---:|:---|:---|")
    w(f"| **强烈看多 (买入/增持)** | {len(stance_groups['strong_buy']) + len(stance_groups['overweight']):,} 篇 | 外资大行主流多头推荐仓位 | [进入](./index_by_stance.md) |")
    w(f"| **中性观望 (中性/持有)** | {len(stance_groups['neutral']):,} 篇 | 短期催化剂不足或估值匹配充分 | [进入](./index_by_stance.md) |")
    w(f"| **谨慎看空 (卖出/减持)** | {len(stance_groups['bearish']):,} 篇 | 行业景气下行、毛利承压预警 | [看空预警池](./index_by_stance.md#一谨慎看空与评级下调预警池) |")
    w(f"| **评级异动 (上调/下调)** | {len(stance_groups['upgrades']) + len(stance_groups['downgrades']):,} 篇 | 机构态度发生边际反转 | [评级上调池](./index_by_stance.md#二评级上调与重磅推荐池) |")

    output_path.write_text("\n".join(lines), encoding="utf-8")


# ============================================================
# 主流程
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="生成外资研报多维度立体分类视图")
    parser.add_argument("--meta-dir", type=Path, default=DEFAULT_META_DIR, help="元数据目录（默认 output/classified_with_summary）")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_VIEWS_DIR, help="输出视图目录（默认 output/views）")
    parser.add_argument("--year", default="all", help="年份选择：2025, 2026, all（默认 all）")
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)
    years = ["2025", "2026"] if args.year == "all" else [args.year]
    year_label = "全库 2025-2026" if args.year == "all" else f"{args.year}年"

    print(f"📂 载入元数据（来源: {args.meta_dir}）...")
    reports = load_reports_from_dir(args.meta_dir, years)
    print(f"📄 成功载入 {len(reports):,} 篇研报记录")

    if not reports:
        print("❌ 未发现任何研报记录，退出")
        return

    # 1. 聚合公司维度
    print("🏢 聚合按公司视图...")
    companies = aggregate_by_company(reports)
    print(f"   提取规范公司: {len(companies):,} 家")

    # 2. 聚合观点维度
    print("🎯 聚合按观点/评级视图...")
    stance_groups = aggregate_by_stance(reports)
    print(f"   观点分类: 买入/增持={len(stance_groups['strong_buy'])+len(stance_groups['overweight']):,} 篇, 谨慎看空={len(stance_groups['bearish']):,} 篇, 评级变动={len(stance_groups['upgrades'])+len(stance_groups['downgrades']):,} 篇")

    # 3. 聚合板块维度
    print("📊 聚合按板块/行业视图...")
    sector_tree = aggregate_by_sector(reports)
    print(f"   一级板块数: {len(sector_tree)} 个")

    # 4. 聚合研究类型维度
    print("📑 聚合按研究类型视图...")
    type_groups = aggregate_by_report_type(reports)
    print(f"   覆盖研究类型: {len(type_groups)} 类")

    # 5. 聚合市场地域维度
    print("🌐 聚合按市场地域视图...")
    market_groups = aggregate_by_market(reports)
    print(f"   覆盖市场地域: {len(market_groups)} 类")

    # 6. 聚合核心投资主题维度
    print("🚀 聚合按核心投资主题视图...")
    theme_groups = aggregate_by_theme(reports)
    thematic_count = sum(len(v) for k, v in theme_groups.items() if k != "常规行业与公司基本面")
    print(f"   命中核心投资主线研报: {thematic_count:,} 篇")

    # 7. 输出 Markdown 索引
    print("\n📝 正在生成 Markdown 立体分类索引文档...")
    comp_md_path = args.output_dir / "index_by_company.md"
    generate_company_view_md(companies, comp_md_path, year_label)
    print(f"   ✅ [公司视角索引已生成]: {comp_md_path}")

    stance_md_path = args.output_dir / "index_by_stance.md"
    generate_stance_view_md(stance_groups, companies, stance_md_path, year_label)
    print(f"   ✅ [观点立场索引已生成]: {stance_md_path}")

    sector_md_path = args.output_dir / "index_by_sector.md"
    generate_sector_view_md(sector_tree, companies, sector_md_path, year_label)
    print(f"   ✅ [板块行业索引已生成]: {sector_md_path}")

    type_md_path = args.output_dir / "index_by_report_type.md"
    generate_report_type_view_md(type_groups, type_md_path, year_label)
    print(f"   ✅ [研究类型索引已生成]: {type_md_path}")

    market_md_path = args.output_dir / "index_by_market.md"
    generate_market_view_md(market_groups, market_md_path, year_label)
    print(f"   ✅ [市场地域索引已生成]: {market_md_path}")

    theme_md_path = args.output_dir / "index_by_theme.md"
    generate_theme_view_md(theme_groups, theme_md_path, year_label)
    print(f"   ✅ [核心主题索引已生成]: {theme_md_path}")

    overview_md_path = args.output_dir / "multidim_overview.md"
    generate_multidim_overview_md(companies, stance_groups, sector_tree, type_groups, market_groups, theme_groups, overview_md_path, year_label)
    print(f"   ✅ [多维立体导航看板已生成]: {overview_md_path}")

    # 8. 输出结构化 JSON 视图（供快速程序/前端调用）
    json_comp_path = args.output_dir / "companies_consensus.json"
    with open(json_comp_path, "w", encoding="utf-8") as f:
        json.dump([
            {k: v for k, v in c.items() if k != "reports"}
            for c in companies[:300]
        ], f, ensure_ascii=False, indent=2)

    json_stance_path = args.output_dir / "stance_summary.json"
    with open(json_stance_path, "w", encoding="utf-8") as f:
        json.dump({k: len(v) for k, v in stance_groups.items()}, f, ensure_ascii=False, indent=2)

    json_types_path = args.output_dir / "report_types_summary.json"
    with open(json_types_path, "w", encoding="utf-8") as f:
        json.dump({k: len(v) for k, v in type_groups.items()}, f, ensure_ascii=False, indent=2)

    json_market_path = args.output_dir / "market_regions_summary.json"
    with open(json_market_path, "w", encoding="utf-8") as f:
        json.dump({k: len(v) for k, v in market_groups.items()}, f, ensure_ascii=False, indent=2)

    json_theme_path = args.output_dir / "themes_summary.json"
    with open(json_theme_path, "w", encoding="utf-8") as f:
        json.dump({k: len(v) for k, v in theme_groups.items()}, f, ensure_ascii=False, indent=2)

    print(f"   ✅ [结构化 JSON 视图已生成]: companies, stance, types, markets, themes")

    print("\n" + "=" * 60)
    print(f"🎉 外资研报多维度立体分类系统生成完毕！总目录: {args.output_dir}")
    print("=" * 60 + "\n")


if __name__ == "__main__":
    main()
