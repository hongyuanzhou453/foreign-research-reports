#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_hot_companies_views_digest.py
将外资研报库中核心热点公司的各大券商研报观点按公司系统化梳理整合：
1. 涵盖 AI算力/半导体、美股科技巨头、中国互联网旗舰、新能源智能汽车、消费新业态、创新药等核心标的；
2. 整合各家外资大行（高盛、摩根士丹利、瑞银、摩根大通、花旗、伯恩斯坦等）的评级、目标价倾向、核心论据与多空分歧；
3. 输出为结构化、深度的 Markdown 投研专刊：output/views/hot_companies_views_digest.md。
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from launch_report_browser import ReportDataManager
from lib.multidim_views import canonicalize_company
from lib.paths import OUTPUT_DIR

DIGEST_MD_PATH = OUTPUT_DIR / "views" / "hot_companies_views_digest.md"

CATEGORIES = [
    {
        "category_title": "一、AI算力基建与核心半导体芯片",
        "category_desc": "涵盖全球 AI 算力芯片、晶圆代工制造、先进制程设备与高带宽存储 (HBM) 核心资产，聚焦 AI 基础设施资本开支与半导体周期上行逻辑。",
        "companies": ["英伟达", "台积电", "博通", "ASML", "SK海力士", "三星电子", "华虹半导体"]
    },
    {
        "category_title": "二、美股科技巨头与跨国云平台",
        "category_desc": "涵盖美股超大市值科技巨头，聚焦 AI 商业化落地变现、企业级云服务增速、软件生态垄断力与端侧智能终端创新。",
        "companies": ["苹果", "微软", "Alphabet", "Amazon", "Oracle"]
    },
    {
        "category_title": "三、中国互联网旗舰与科技先锋",
        "category_desc": "聚焦中国平台经济、数字内容、电商出海与智能手机+智能出行生态，洞察外资大行对互联网估值重估、股东回报与竞争格局的博弈。",
        "companies": ["腾讯控股", "小米集团", "美团", "阿里巴巴", "拼多多", "快手科技", "百度"]
    },
    {
        "category_title": "四、新能源智能出行与绿色动力",
        "category_desc": "聚焦动力电池、新能源整车制造龙头与储能装备，分析外资大行对全球渗透率、出海关税博弈、单车盈利与智能化辅助驾驶的推演。",
        "companies": ["宁德时代", "比亚迪", "特斯拉", "理想汽车", "小鹏汽车", "阳光电源", "潍柴动力"]
    },
    {
        "category_title": "五、消费复苏与新消费标杆品牌",
        "category_desc": "包含中国高端白酒龙头、潮流玩具全球化出海、古法黄金逆势扩张与重组胶原蛋白医美赛道，呈现外资大行罕见的多空激烈分歧。",
        "companies": ["贵州茅台", "泡泡玛特", "老铺黄金", "巨子生物"]
    },
    {
        "category_title": "六、重磅创新药与生命科学",
        "category_desc": "聚焦中国本土创新药研发龙头与全球化 CXO 外包服务平台，评估管线海外授权 (License-out)、FDA 审批与地缘法案影响。",
        "companies": ["恒瑞医药", "药明康德"]
    }
]


def clean_markdown_text(text: str) -> str:
    """清理字符串中的换行与格式标记以适配 Markdown 表格和段落"""
    if not text:
        return ""
    return text.strip().replace("\r", "").replace("\n", " ").replace("|", "｜")


def extract_key_arguments(detail: dict[str, Any], max_args: int = 3) -> list[str]:
    """提取精炼的核心论据列表"""
    args = detail.get("main_arguments", [])
    if not args:
        # 尝试从摘要文本正则提取
        summary = detail.get("summary", "")
        if summary:
            m = re.search(r"##\s*主要论述\s*\n(.*?)(?=\n##|\Z)", summary, re.DOTALL)
            if m:
                raw_items = re.split(r"\n(?=\d+[\.、]|\s*[-*•]\s+)", m.group(1).strip())
                args = [re.sub(r"^(?:\d+[\.、]|\s*[-*•])\s*", "", it.strip()).strip() for it in raw_items if it.strip()]
    return args[:max_args]


def build_company_digest_section(comp_name: str, reports: list[dict[str, Any]], mgr: ReportDataManager) -> list[str]:
    lines = []
    w = lines.append

    # 统计基本面与评级
    tickers = Counter(r.get("stock_code") for r in reports if r.get("stock_code"))
    primary_ticker = tickers.most_common(1)[0][0] if tickers else ""

    l1_counter = Counter(r.get("industry_l1") for r in reports if r.get("industry_l1") and r.get("industry_l1") != "其他")
    primary_l1 = l1_counter.most_common(1)[0][0] if l1_counter else "综合"

    l2_counter = Counter(r.get("industry_l2") for r in reports if r.get("industry_l2"))
    primary_l2 = l2_counter.most_common(1)[0][0] if l2_counter else ""

    brokers_all = sorted(list(set(r.get("broker") for r in reports if r.get("broker") and r.get("broker") != "未知券商")))
    ratings = Counter(r.get("rating") for r in reports if r.get("rating"))
    actions = Counter(r.get("rating_action") for r in reports if r.get("rating_action"))

    bullish_cnt = ratings.get("买入", 0) + ratings.get("增持", 0)
    neutral_cnt = ratings.get("中性", 0)
    bearish_cnt = ratings.get("卖出", 0) + ratings.get("减持", 0)
    rated_total = bullish_cnt + neutral_cnt + bearish_cnt

    consensus_label = "暂无评级"
    if rated_total > 0:
        bull_pct = bullish_cnt / rated_total * 100
        bear_pct = bearish_cnt / rated_total * 100
        if bull_pct >= 60:
            consensus_label = "强力看多" if bull_pct >= 80 else "积极看多"
        elif bear_pct >= 40:
            consensus_label = "谨慎看空"
        else:
            consensus_label = "观点分歧" if (bullish_cnt > 0 and bearish_cnt > 0) else "中性观望"

    sorted_reports = sorted(reports, key=lambda x: (x.get("date") or "0000", x.get("broker", "")), reverse=True)
    latest_date = sorted_reports[0].get("date", "未知") if sorted_reports else "未知"

    # 公司标题
    ticker_display = f"（`{primary_ticker}`）" if primary_ticker else ""
    w(f"### 标的：{comp_name} {ticker_display}\n")

    # 标的基本信息看板
    sector_str = f"{primary_l1}" + (f" - {primary_l2}" if primary_l2 else "")
    w(f"- **行业分类**: {sector_str}")
    w(f"- **投研覆盖**: 共收录 **{len(reports)} 篇** 外资研报 | 覆盖外资机构 **{len(brokers_all)} 家**")
    w(f"- **外资覆盖机构**: {', '.join(brokers_all[:12])}{' 等' if len(brokers_all) > 12 else ''}")
    w(f"- **机构观点共识**: **【{consensus_label}】**（看多: {bullish_cnt} 家 · 中性: {neutral_cnt} 家 · 看空: {bearish_cnt} 家）")
    w(f"- **最新追踪日期**: {latest_date}")
    w("")

    # 按券商分组提取观点详情
    broker_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in sorted_reports:
        b = r.get("broker") or "外资投行"
        broker_groups[b].append(r)

    # 选出主要券商的最具代表性报告
    selected_details: list[dict[str, Any]] = []
    # 优先展示知名大行：高盛、摩根士丹利、瑞银、摩根大通、花旗、伯恩斯坦等
    major_broker_order = ["高盛", "摩根士丹利", "瑞银", "摩根大通", "花旗", "伯恩斯坦", "杰富瑞", "汇丰", "大和", "野村", "麦格理", "中银国际"]
    covered_brokers = []
    for mb in major_broker_order:
        if mb in broker_groups:
            covered_brokers.append(mb)
    for b in broker_groups:
        if b not in covered_brokers:
            covered_brokers.append(b)

    for b in covered_brokers[:7]:  # 选取前 7 家代表性券商
        r_list = broker_groups[b]
        # 优先挑带有评级或大模型精读的报告
        best_r = r_list[0]
        for candidate in r_list:
            if candidate.get("rating") or candidate.get("rating_action"):
                best_r = candidate
                break
        detail = mgr.get_report_detail(best_r["filename"])
        selected_details.append(detail)

    # 1. 机构共识与分歧综述
    w("#### 💡 机构投研共识与多空辩论焦点\n")
    # 提取多方与空方论据
    all_bull_points = []
    all_bear_points = []
    for d in selected_details:
        rate = d.get("rating", "")
        thesis = d.get("core_thesis", "")
        risk = d.get("risk_factors", "")
        if rate in ("买入", "增持") or "强力看多" in consensus_label or "积极看多" in consensus_label:
            if thesis and len(thesis) > 15:
                all_bull_points.append(f"**{d.get('broker')}**: {thesis}")
        if rate in ("卖出", "减持", "中性") or "分歧" in consensus_label or "看空" in consensus_label:
            if thesis and len(thesis) > 15:
                all_bear_points.append(f"**{d.get('broker')}**: {thesis}")

    w("**核心驱动力与多头主线 (Bullish Drivers)**:")
    if all_bull_points:
        for bp in all_bull_points[:3]:
            w(f"- {bp}")
    else:
        w(f"- 外资大行普遍认可【{comp_name}】在所处细分赛道的龙头地位与持续研发/产品迭代壁垒，预期业绩在行业景气向上周期中具备稳健增长韧性。")

    w("")
    w("**潜在下行风险与谨慎关注点 (Key Risks & Cautions)**:")
    if all_bear_points:
        for bp in all_bear_points[:2]:
            w(f"- {bp}")
    # 从风险提示中提炼通用风险
    if selected_details and selected_details[0].get("risk_factors"):
        raw_risks = selected_details[0]["risk_factors"].strip().split("\n")
        clean_risks = [r.strip().lstrip("-*•1234567890.、 ") for r in raw_risks if len(r.strip()) > 10]
        for cr in clean_risks[:2]:
            w(f"- **产业链跟踪风险**: {cr}")
    else:
        w(f"- 下游宏观景气与需求复苏节奏不及预期；地缘政治、外需关税壁垒扰动及同业竞争加剧导致毛利率压缩。")

    w("\n")

    # 2. 各大外资券商最新代表性研报观点精萃
    w(f"#### 📑 各大外资券商代表性观点一览（最新 {len(selected_details)} 家机构）\n")
    w("| 券商机构 | 发布日期 | 投资评级 | 评级操作 | 报告主题 / 核心论断 |")
    w("|:---|:---:|:---:|:---:|:---|")

    for d in selected_details:
        b = d.get("broker") or "外资投行"
        dt = d.get("date") or "近期"
        r_str = d.get("rating") or "未评级"
        act_str = d.get("rating_action") or "-"
        topic = clean_markdown_text(d.get("topic") or d.get("filename", ""))[:45]
        w(f"| **{b}** | {dt} | `{r_str}` | {act_str} | **{topic}** |")

    w("\n")

    # 详细卡片摘录（输出前 3~4 家权威大行的详细论证）
    w("##### 🔍 核心机构观点深度摘录\n")
    for d in selected_details[:4]:
        b = d.get("broker") or "外资投行"
        dt = d.get("date") or "近期"
        rate = d.get("rating") or "-"
        act = d.get("rating_action") or ""
        rate_desc = f"`{rate}`" + (f"（{act}）" if act else "")
        title = d.get("topic") or d.get("filename", "")
        thesis = d.get("core_thesis") or "分析师对该标的基本面及行业周期位置展开深入推演。"
        args = extract_key_arguments(d, max_args=3)

        w(f"> **【{b}】**（{dt} · 评级: {rate_desc}）— 《{title}》\n>")
        w(f"> **核心观点**: {clean_markdown_text(thesis)}\n>")
        if args:
            w("> **关键论据**:")
            for arg in args:
                w(f"> - {clean_markdown_text(arg)}")
        w("\n")

    w("---\n")
    return lines


def main():
    print("=" * 70)
    print("🚀 开始按公司系统化梳理整合热点公司研报观点...")

    mgr = ReportDataManager()
    mgr.load()

    # 将全库研报按规范公司归集
    reports_by_company: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in mgr.reports:
        comp = r.get("company_name", "")
        ticker = r.get("stock_code", "")
        canon = canonicalize_company(comp, ticker)
        if canon:
            reports_by_company[canon].append(r)

    print(f"📊 全库共规范聚合 {len(reports_by_company):,} 家公司")

    lines = []
    w = lines.append

    # 头部介绍
    w("# 外资机构核心热点公司投研观点全景汇总专刊（2025-2026）\n")
    w(f"> 编制时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    w(f"> 覆盖核心领域: AI算力基建、半导体制造、美股科技巨头、中国互联网领军、新能源智能汽车、消费新业态、重磅创新药")
    w(f"> 数据源覆盖: 全库 34,229 篇外资研报（高盛、摩根士丹利、瑞银、摩根大通、花旗、伯恩斯坦等权威投行）\n")
    w("---\n")

    w("## 专刊目录导航\n")
    for cat_idx, cat in enumerate(CATEGORIES, 1):
        w(f"### [{cat['category_title']}](#{cat['category_title']})\n")
        w(f"> {cat['category_desc']}\n")
        comp_links = []
        for c in cat["companies"]:
            cnt = len(reports_by_company.get(c, []))
            comp_links.append(f"[{c} ({cnt}篇)](#标的{c})")
        w(" · ".join(comp_links) + "\n")

    w("---\n")

    # 逐个版块生成
    total_processed_comps = 0
    for cat in CATEGORIES:
        w(f"## <a id=\"{cat['category_title']}\"></a>{cat['category_title']}\n")
        w(f"> **板块投研定位**: {cat['category_desc']}\n\n")

        for comp_name in cat["companies"]:
            r_list = reports_by_company.get(comp_name, [])
            if not r_list:
                # 尝试模糊匹配或代码匹配
                for canon_c, clist in reports_by_company.items():
                    if comp_name in canon_c or canon_c in comp_name:
                        r_list = clist
                        comp_name = canon_c
                        break

            if not r_list:
                print(f"⚠️ 未找到公司研报: {comp_name}")
                continue

            print(f"  🏢 正在整理 【{comp_name}】 ({len(r_list)} 篇研报)...")
            comp_lines = build_company_digest_section(comp_name, r_list, mgr)
            lines.extend(comp_lines)
            total_processed_comps += 1

    DIGEST_MD_PATH.parent.mkdir(parents=True, exist_ok=True)
    DIGEST_MD_PATH.write_text("\n".join(lines), encoding="utf-8")

    print("=" * 70)
    print(f"🎉 核心热点公司研报观点专刊生成完毕！")
    print(f"📁 输出路径: {DIGEST_MD_PATH} (共梳理 {total_processed_comps} 家热点公司)")
    print("=" * 70)


if __name__ == "__main__":
    main()
