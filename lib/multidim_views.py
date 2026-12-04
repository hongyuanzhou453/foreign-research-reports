# -*- coding: utf-8 -*-
"""
lib/multidim_views.py
外资研报多维分类视图生成核心库模块：
支持按板块（Sector）、按公司（Company Consensus）、按观点（Stance/Rating）三重视角的数据聚合与 Markdown 生成。
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from config import (
    COMPANY_ALIAS_CANONICAL,
    TICKER_COMPANY_ALIASES,
    INDUSTRY_ORDER,
)

INVALID_COMPANY_NAMES = {
    "无", "未提及", "不适用", "无具体", "无目标公司", "多家公司", "行业报告",
    "宏观报告", "行业整体", "大盘", "跨资产", "市场展望", "非针对特定公司",
    "n/a", "none", "nan", "null", "-", ""
}


def canonicalize_company(name: str, ticker: str = "") -> str:
    """归一化公司名，合并中英文变体、清除代码后缀并查表规范化"""
    if not name and not ticker:
        return ""

    raw_name = (name or "").strip()
    raw_ticker = (ticker or "").strip()

    # 清除括号中附带的代码
    clean = raw_name.replace("（", "(").replace("）", ")")
    if "(" in clean:
        clean = clean.split("(")[0].strip()

    clean = clean.strip(" -_：:;，,•*")

    if clean.lower() in INVALID_COMPANY_NAMES:
        return ""

    # 优先查 ticker 映射
    norm_t = raw_ticker.split(".")[0].upper() if raw_ticker else ""
    if norm_t in TICKER_COMPANY_ALIASES:
        return TICKER_COMPANY_ALIASES[norm_t]

    # 查规范别名表
    if clean in COMPANY_ALIAS_CANONICAL:
        return COMPANY_ALIAS_CANONICAL[clean]

    # 简化高频英文后缀
    norm_suffix = re.sub(r'\s+(?:Inc\.?|Corp\.?|Co\.?|Ltd\.?|Group|Holdings|PLC|AG|SA|SE)\b', '', clean, flags=re.IGNORECASE)
    norm_suffix = norm_suffix.strip()
    if norm_suffix in COMPANY_ALIAS_CANONICAL:
        return COMPANY_ALIAS_CANONICAL[norm_suffix]

    return clean or norm_suffix


HOT_COMPANY_DIVERGENCE_MAP: dict[str, str] = {
    "泡泡玛特": "popmart",
    "Pop Mart": "popmart",
    "9992": "popmart",
    "拼多多": "pdd",
    "PDD": "pdd",
    "特斯拉": "tesla",
    "Tesla": "tesla",
    "TSLA": "tesla",
    "宁德时代": "catl",
    "CATL": "catl",
    "300750": "catl",
    "苹果": "apple",
    "Apple": "apple",
    "AAPL": "apple",
    "华虹半导体": "huahong",
    "华虹": "huahong",
    "1347": "huahong",
    "理想汽车": "li_auto",
    "Li Auto": "li_auto",
    "2015": "li_auto",
    "LI": "li_auto",
    "药明康德": "wuxi",
    "WuXi AppTec": "wuxi",
    "2359": "wuxi",
    "603259": "wuxi",
    "美团": "meituan",
    "Meituan": "meituan",
    "3690": "meituan",
    "ASML": "asml",
    "阿斯麦": "asml",
    "英伟达": "nvda",
    "NVIDIA": "nvda",
    "NVDA": "nvda",
    "小米集团": "xiaomi",
    "小米": "xiaomi",
    "Xiaomi": "xiaomi",
    "1810": "xiaomi",
}


def resolve_divergence_report_id(company_name: str, stock_code: str = "") -> str:
    """若公司属于 12 大核心多空分歧专报标的，返回对应专报 ID（如 nvda, popmart），否则返回空字符串。"""
    cname = (company_name or "").strip()
    if cname in HOT_COMPANY_DIVERGENCE_MAP:
        return HOT_COMPANY_DIVERGENCE_MAP[cname]
    canon = canonicalize_company(cname, stock_code)
    if canon in HOT_COMPANY_DIVERGENCE_MAP:
        return HOT_COMPANY_DIVERGENCE_MAP[canon]
    bare_ticker = (stock_code or "").split(".")[0].strip().upper()
    if bare_ticker and bare_ticker in HOT_COMPANY_DIVERGENCE_MAP:
        return HOT_COMPANY_DIVERGENCE_MAP[bare_ticker]
    return ""


def normalize_report_stem(filename: str) -> str:
    """去除文件名尾部的 8~12 位十六进制哈希后缀与 .pdf 扩展名，用于识别同源重复副本。"""
    stem = (filename or "").strip()
    if stem.lower().endswith(".pdf"):
        stem = stem[:-4]
    stem = re.sub(r"-[0-9a-f]{8,12}$", "", stem, flags=re.IGNORECASE)
    stem = re.sub(r"\s*\(\d+\)$", "", stem)
    return stem.strip()


def clean_report_topic(topic: str, filename: str = "") -> str:
    """清理标题尾部残留的 -YYMMDD-hex 或 -YYYYMM 噪声后缀。"""
    t = (topic or "").strip()
    if not t and filename:
        t = normalize_report_stem(filename)
    t = re.sub(r"-[0-9a-f]{8,12}$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"[-_]?(?:20\d{2}|2\d)(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$", "", t)
    t = re.sub(r"[-_]?20\d{2}(?:0000|0[1-9]|1[0-2])$", "", t)
    return t.strip(" -_：:") or (topic or "")


def aggregate_by_company(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    按规范公司进行聚合，计算各券商覆盖数、投资评级分布、观点共识与最新研报（自动按同源归一化文件名去重）。
    """
    grouped = defaultdict(list)
    seen_per_company: dict[str, set[str]] = defaultdict(set)
    for r in reports:
        comp = r.get("company_name", "")
        ticker = r.get("stock_code", "")
        canon = canonicalize_company(comp, ticker)
        if canon:
            dedup_key = f"{r.get('broker', '')}::{normalize_report_stem(r.get('filename', ''))}"
            if dedup_key in seen_per_company[canon]:
                continue
            seen_per_company[canon].add(dedup_key)
            grouped[canon].append(r)

    results = []
    for canon, r_list in grouped.items():
        # 收集股票代码与行业
        tickers = Counter(r.get("stock_code") for r in r_list if r.get("stock_code"))
        primary_ticker = tickers.most_common(1)[0][0] if tickers else ""

        l1_counter = Counter(r.get("industry_l1") for r in r_list if r.get("industry_l1") and r.get("industry_l1") != "其他")
        primary_l1 = l1_counter.most_common(1)[0][0] if l1_counter else "其他"

        l2_counter = Counter(r.get("industry_l2") for r in r_list if r.get("industry_l2"))
        primary_l2 = l2_counter.most_common(1)[0][0] if l2_counter else ""

        brokers = set(r.get("broker") for r in r_list if r.get("broker") and r.get("broker") != "未知券商")
        ratings = Counter(r.get("rating") for r in r_list if r.get("rating"))
        actions = Counter(r.get("rating_action") for r in r_list if r.get("rating_action"))

        # 计算多空共识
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

        # 按日期降序排列报告
        sorted_reports = sorted(r_list, key=lambda x: (x.get("date") or "0000", x.get("broker", "")), reverse=True)
        latest_date = sorted_reports[0].get("date", "") if sorted_reports else ""
        div_id = resolve_divergence_report_id(canon, primary_ticker)

        results.append({
            "company_name": canon,
            "stock_code": primary_ticker,
            "industry_l1": primary_l1,
            "industry_l2": primary_l2,
            "report_count": len(r_list),
            "broker_count": len(brokers),
            "brokers": sorted(list(brokers)),
            "ratings": dict(ratings),
            "actions": dict(actions),
            "bullish_count": bullish_cnt,
            "neutral_count": neutral_cnt,
            "bearish_count": bearish_cnt,
            "consensus": consensus_label,
            "latest_date": latest_date,
            "divergence_id": div_id,
            "divergence_url": f"/views/reports/{div_id}_divergence.html" if div_id else "",
            "reports": sorted_reports,
        })

    # 按覆盖报告数降序排列
    results.sort(key=lambda x: (-x["report_count"], -x["broker_count"], x["company_name"]))
    return results


def aggregate_by_stance(reports: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """
    按观点与立场分类研报：
    - upgrades: 评级上调
    - downgrades: 评级下调
    - initiations: 首次覆盖
    - strong_buy: 买入/超配/跑赢大盘
    - overweight: 增持
    - neutral: 中性/持有
    - bearish: 卖出/减持
    - macro_calls: 宏观与策略观点
    """
    stance_groups: dict[str, list[dict[str, Any]]] = {
        "upgrades": [],
        "downgrades": [],
        "initiations": [],
        "strong_buy": [],
        "overweight": [],
        "neutral": [],
        "bearish": [],
        "macro_calls": [],
    }

    for r in reports:
        rate = r.get("rating", "")
        act = r.get("rating_action", "")
        l1 = r.get("industry_l1", "")

        # 变动优先
        if act == "上调":
            stance_groups["upgrades"].append(r)
        elif act == "下调":
            stance_groups["downgrades"].append(r)
        elif act == "首次覆盖":
            stance_groups["initiations"].append(r)

        # 观点立场
        if rate == "买入":
            stance_groups["strong_buy"].append(r)
        elif rate == "增持":
            stance_groups["overweight"].append(r)
        elif rate == "中性":
            stance_groups["neutral"].append(r)
        elif rate in ("卖出", "减持"):
            stance_groups["bearish"].append(r)

        # 宏观策略独立归集
        if l1 == "宏观与策略":
            stance_groups["macro_calls"].append(r)

    # 组内排序
    for k in stance_groups:
        stance_groups[k].sort(key=lambda x: (x.get("date") or "0000", x.get("broker", "")), reverse=True)

    return stance_groups


def aggregate_by_sector(reports: list[dict[str, Any]]) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """按一级行业与二级子行业分组"""
    sector_tree: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for r in reports:
        l1 = r.get("industry_l1", "其他")
        l2 = r.get("industry_l2", "") or "行业综合"
        sector_tree[l1][l2].append(r)

    for l1 in sector_tree:
        for l2 in sector_tree[l1]:
            sector_tree[l1][l2].sort(key=lambda x: (x.get("date") or "0000", x.get("broker", "")), reverse=True)
    return sector_tree


# ============================================================
# 新增多维分类维度：研究类型、市场地域、核心投资主题
# ============================================================

REPORT_TYPE_ORDER = [
    "公司深度研究",
    "业绩点评与前瞻",
    "调研纪要与对话",
    "行业深度与专题",
    "策略与宏观研判",
    "高频跟踪与周报",
    "公司快评与动态",
    "行业快评与动态",
]

MARKET_REGION_ORDER = [
    "中国A股",
    "中国香港/港股",
    "中概美股",
    "美股与北美市场",
    "日本与成熟亚太",
    "中国市场与大中华综合",
    "欧洲与新兴市场",
    "全球跨市场与宏观",
]

THEME_ORDER = [
    "AI算力与大模型革命",
    "半导体自主可控与先进制造",
    "重磅创新药与生命科学",
    "具身智能与人形机器人",
    "中国企业出海与全球化",
    "新型电力系统与能源转型",
    "稳增长政策与内需复苏",
    "高股息红利与类固收防守",
    "常规行业与公司基本面",
]

KNOWN_ADR_TICKERS = {
    "BABA", "PDD", "JD", "NTES", "BIDU", "NIO", "XPEV", "LI", "BILI",
    "FUTU", "TME", "YMM", "BEKE", "VIPS", "TCOM", "JKS", "DQ", "KC",
    "ATAT", "MNSO", "TAL", "EDU", "HTHT", "ZTO", "LU", "YUMC", "BGNE",
    "ZLAB", "HBM", "GOTU", "CAN", "WB", "IQ", "HUYA", "DOYU", "TIGR"
}

INVESTMENT_THEME_RULES: list[tuple[str, re.Pattern]] = [
    ("AI算力与大模型革命", re.compile(r"AI|人工智能|大模型|算力|GPU|HBM|光模块|服务器|液冷|AIDC|英伟达|Nvidia|CPO|CoWoS|Agent|ChatGPT|GenAI|生成式|Anthropic|OpenAI", re.I)),
    ("半导体自主可控与先进制造", re.compile(r"半导体|自主可控|国产替代|国产化|光刻机|刻蚀|薄膜沉积|晶圆代工|EDA|先进封装|高端制造|台积电|ASML|中芯国际", re.I)),
    ("重磅创新药与生命科学", re.compile(r"创新药|ADC|GLP-1|减肥药|双抗|单抗|靶向|临床|FDA|License-out|出海授权|生物科技|Biotech|医药创新", re.I)),
    ("具身智能与人形机器人", re.compile(r"具身智能|人形机器人|机器人|减速器|谐波|执行器|灵巧手|空心杯|特斯拉Bot|Optimus|宇树", re.I)),
    ("中国企业出海与全球化", re.compile(r"出海|全球化|跨境电商|海外建厂|外需|国际化|海外营收|海外市场|出口|关税|Temu|Shein", re.I)),
    ("新型电力系统与能源转型", re.compile(r"新型电力系统|电网|特高压|变压器|电表|储能|大储|光储|海风|海上风电|绿电|碳中和|能源转型|宁德时代|阳光电源", re.I)),
    ("稳增长政策与内需复苏", re.compile(r"稳增长|政策|刺激|降息|降准|专项债|超长期特别国债|内需|消费券|以旧换新|消费复苏|促消费|地产支持", re.I)),
    ("高股息红利与类固收防守", re.compile(r"红利|高股息|股息率|分红|现金流|防御|中特估|央国企|公用事业|水电|煤炭|高分红", re.I)),
]


def classify_report_type(r: dict[str, Any]) -> str:
    """按研报研究类型进行分类"""
    fn = (r.get("filename") or "").lower()
    topic = (r.get("topic") or "").lower()
    text = f"{fn} {topic}"
    act = r.get("rating_action") or ""
    comp = r.get("company_name") or ""
    is_ind = r.get("is_industry_report", False)
    l1 = r.get("industry_l1") or ""

    # 1. 调研纪要与管理层交流
    if any(k in text for k in ["调研", "纪要", "ndr", "路演", "会议纪要", "会议要点", "炉边", "fireside", "对话", "访谈", "交流要点", "交流纪要", "管理层", "考察", "专家会", "反向路演", "reverse ndr", "call takeaways", "minutes"]):
        return "调研纪要与对话"

    # 2. 高频跟踪与周报月报
    if any(k in text for k in ["周报", "双周报", "月报", "旬报", "tracker", "weekly", "monthly", "bi-weekly", "高频", "出货量", "销量跟踪", "运价", "价格监测"]):
        return "高频跟踪与周报"

    # 3. 业绩点评与前瞻
    if any(k in text for k in ["业绩", "财报", "季报", "年报", "中报", "一季报", "三季报", "半年报", "q1", "q2", "q3", "q4", "1q", "2q", "3q", "4q", "fy2", "fy3", "fy4", "earnings", "preview", "review", "results", "快报", "预告", "营收", "利润", "指引", "guidance"]):
        return "业绩点评与前瞻"

    # 4. 公司深度研究 (含首次覆盖)
    if act == "首次覆盖" or any(k in text for k in ["首次覆盖", "首次评级", "首度覆盖", "首发", "首次推荐", "initiation", "deep dive", "全面梳理", "投资价值", "价值重估", "公司深度", "initiate"]):
        return "公司深度研究"
    if comp and any(k in text for k in ["深度", "剖析", "重构", "复盘", "探秘", "立足"]):
        return "公司深度研究"

    # 5. 行业深度与专题
    if is_ind or not comp:
        if any(k in text for k in ["深度", "专题", "产业链", "全景", "图谱", "展望", "白皮书", "thematic", "industry", "primer", "overview", "sector", "格局", "变革", "演进", "重塑"]):
            return "行业深度与专题"

    # 6. 策略与宏观研判
    if l1 == "宏观与策略" or any(k in text for k in ["策略", "宏观", "大类资产", "流动性", "降息", "降准", "汇率", "通胀", "gdp", "国债", "资产配置", "asset allocation", "macro", "strategy", "展望20", "outlook", "年中展望"]):
        return "策略与宏观研判"

    # 7. 兜底
    if is_ind or not comp:
        return "行业快评与动态"
    return "公司快评与动态"


def classify_market_region(r: dict[str, Any]) -> str:
    """按资产标的所处市场与地域分类"""
    code = (r.get("stock_code") or "").upper()
    comp = r.get("company_name") or ""
    fn = r.get("filename") or ""
    topic = r.get("topic") or ""
    text = f"{fn} {topic} {comp}"

    # 1. 中国A股
    if re.search(r"\.(SH|SZ|SS|BJ)\b", code) or re.match(r"^(600|601|603|605|688|000|001|002|003|300|301)\d{3}$", code):
        return "中国A股"
    if re.search(r"\bA股\b|沪深|科创板|创业板|北交所|中证|上证|深证|申万", text):
        return "中国A股"

    # 2. 中国香港/港股
    if re.search(r"\.HK\b", code) or re.match(r"^\d{4,5}$", code):
        return "中国香港/港股"
    if re.search(r"\b港股\b|\bH股\b|恒指|恒生|港交所", text):
        return "中国香港/港股"

    # 3. 中概美股
    bare_code = code.split(".")[0]
    if code.endswith(".US") or bare_code in KNOWN_ADR_TICKERS:
        if bare_code in KNOWN_ADR_TICKERS or any(c in comp for c in ["阿里", "拼多多", "京东", "网易", "百度", "蔚来", "小鹏", "理想", "哔哩哔哩", "富途", "腾讯", "满帮", "贝壳", "唯品", "携程", "晶科", "大全", "金山", "亚朵", "名创", "好未来", "新东方", "华住", "中通", "百济", "再鼎", "微博"]):
            return "中概美股"
        elif any(c in text for c in ["中概", "ADR", "海外中资"]):
            return "中概美股"
        elif code and not any("\u4e00" <= c <= "\u9fff" for c in comp):
            return "美股与北美市场"

    # 4. 美股与北美市场
    if re.search(r"\b美股\b|美联储|标普|纳斯达克|道琼斯|S&P|Nasdaq|\bUS\b|美国", text):
        return "美股与北美市场"
    if code and code.isalpha() and len(code) <= 5 and not any("\u4e00" <= c <= "\u9fff" for c in comp):
        return "美股与北美市场"

    # 5. 日本与成熟亚太
    if re.search(r"\.(T|TW|KS|SI|AX)\b", code) or any(k in text for k in ["日本", "日股", "日经", "东证", "台湾", "台股", "台积电", "联发科", "韩国", "韩股", "三星", "海力士", "索尼", "丰田", "基恩士", "东京电子", "亚太", "澳大利亚", "澳洲", "新加坡"]):
        return "日本与成熟亚太"

    # 6. 欧洲与新兴市场
    if re.search(r"欧洲|欧央行|欧洲央行|英国|德国|法国|印度|东南亚|越南|印尼|东盟|中东|沙特|阿联酋|拉美|巴西|墨西哥|泛欧|EM\b|Emerging", text):
        return "欧洲与新兴市场"

    # 7. 中国市场与大中华综合
    if any(k in text for k in ["中国", "国内", "内需", "央行", "财政部", "发改委", "全国", "618", "双十一", "地产", "地方债", "地方政府", "以旧换新", "消费券", "大中华"]):
        return "中国市场与大中华综合"
    if comp and any("\u4e00" <= c <= "\u9fff" for c in comp):
        return "中国市场与大中华综合"

    # 8. 全球跨市场与宏观
    return "全球跨市场与宏观"


def classify_investment_themes(r: dict[str, Any]) -> list[str]:
    """提取研报所属的核心投资主题（可多选，无命中则归入常规基本面）"""
    text = f"{r.get('filename','')} {r.get('topic','')} {r.get('company_name','')} {r.get('industry_l2','')}"
    matched = []
    for theme_name, pat in INVESTMENT_THEME_RULES:
        if pat.search(text):
            matched.append(theme_name)
    return matched or ["常规行业与公司基本面"]


def aggregate_by_report_type(reports: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """按研究类型聚合研报"""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in reports:
        rtype = classify_report_type(r)
        grouped[rtype].append(r)

    # 组内按日期倒序
    for rtype in grouped:
        grouped[rtype].sort(key=lambda x: (x.get("date") or "0000", x.get("broker", "")), reverse=True)
    return grouped


def aggregate_by_market(reports: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """按市场与地域聚合研报"""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in reports:
        mkt = classify_market_region(r)
        grouped[mkt].append(r)

    # 组内按日期倒序
    for mkt in grouped:
        grouped[mkt].sort(key=lambda x: (x.get("date") or "0000", x.get("broker", "")), reverse=True)
    return grouped


def aggregate_by_theme(reports: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """按投资主题聚合研报（单篇研报可能映射到 1~2 个主题）"""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in reports:
        themes = classify_investment_themes(r)
        for t in themes:
            grouped[t].append(r)

    # 组内按日期倒序
    for t in grouped:
        grouped[t].sort(key=lambda x: (x.get("date") or "0000", x.get("broker", "")), reverse=True)
    return grouped

