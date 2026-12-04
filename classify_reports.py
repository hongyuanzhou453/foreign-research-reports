#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
外资研报分类索引 — 主脚本
扫描PDF文件名 → 解析元数据 → 行业分类 → 生成层级式Markdown文档

用法:
    python classify_reports.py [--year 2026] [--input DIR] [--output DIR]
"""

import os
import re
import json
import argparse
from pathlib import Path
from dataclasses import dataclass, asdict
from collections import defaultdict, Counter
from datetime import datetime

# 导入配置（同目录下）
import sys
sys.path.insert(0, str(Path(__file__).parent))
from config import (
    BROKER_ALIASES, BROKER_PATTERNS_SORTED,
    INDUSTRY_TAXONOMY, KEYWORD_WEIGHTS, DEFAULT_KEYWORD_WEIGHT,
    KNOWN_COMPANIES, TICKER_INDUSTRY, RATING_KEYWORDS, RATING_ACTION_KEYWORDS,
    INDUSTRY_ORDER, EXCLUDE_KEYWORDS,
    COMPANY_NOISE_PREFIXES, COMPANY_ALIAS_CANONICAL, TICKER_COMPANY_ALIASES,
    AMBIGUOUS_TEXT_TICKERS, NON_COMPANY_TICKERS, GENERIC_TICKER_CONTEXT_PATTERNS,
    COMPANY_SUB_INDUSTRY,
)
from lib.summary_classifier import load_summaries_index, enhance_report_meta_with_summary


# ============================================================
# 数据结构
# ============================================================

@dataclass
class ReportMeta:
    filepath: str          # 完整路径
    filename: str          # 文件名（含.pdf）
    broker: str            # 券商规范名
    broker_raw: str        # 券商原始名
    date: str              # 日期 YYYY-MM-DD
    topic: str             # 主题文本
    company_name: str      # 提取的公司名
    stock_code: str        # 股票代码
    industry_l1: str       # 一级行业
    industry_l2: str       # 二级子行业
    is_industry_report: bool  # 是否为行业/主题报告
    rating: str            # 评级
    rating_action: str     # 评级操作


# ============================================================
# 文件扫描
# ============================================================

def scan_pdf_files(root_dir: str) -> list[str]:
    """递归扫描所有PDF文件，排除macOS隐藏文件"""
    pdf_files = []
    for dirpath, dirnames, filenames in os.walk(root_dir):
        for fn in filenames:
            if fn.startswith("._"):
                continue
            if fn.lower().endswith(".pdf"):
                pdf_files.append(os.path.join(dirpath, fn))
    return pdf_files


# ============================================================
# 日期提取
# ============================================================

def extract_date_from_filename(stem: str) -> str:
    """从文件名中提取日期，返回 YYYY-MM-DD 格式或空字符串"""
    # 模式1: 尾部 YYMMDD（YY 窗口 20-29，支持可选哈希后缀，如 -260531-77e6a7f35e76）
    m = re.search(r'[-_](2\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:-[0-9a-f]{8,16})?$', stem, re.IGNORECASE)
    if m:
        yy, mm, dd = m.group(1), m.group(2), m.group(3)
        return f"20{yy}-{mm}-{dd}"

    # 模式2: 尾部 YYYYMMDD
    m = re.search(r'[-_](20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:-[0-9a-f]{8,16})?$', stem, re.IGNORECASE)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

    # 模式3: 头部 YYYY-MM-DD- 或 YYYY-MM-DD_
    m = re.match(r'^(20\d{2})[-_](0[1-9]|1[0-2])[-_](0[1-9]|[12]\d|3[01])[-_\s]', stem)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

    # 模式4: 头部 YYMMDD-
    m = re.match(r'^(2\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])[-_\s]', stem)
    if m:
        return f"20{m.group(1)}-{m.group(2)}-{m.group(3)}"

    # 模式5: 头部 YYYYMMDD-
    m = re.match(r'^(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])[-_\s]', stem)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

    # 模式6: 任意位置的 YYYYMMDD (宽松)
    m = re.search(r'(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])', stem)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

    return ""


def extract_date_from_path(filepath: str) -> str:
    """从目录路径提取日期 /2026年/5月/31日/ 或 /2026年/5月/5.30/"""
    parts = Path(filepath).parts
    year = ""
    month = ""
    day = ""
    for i, part in enumerate(parts):
        if part.endswith("年"):
            year = part.replace("年", "")
            if i + 1 < len(parts) and parts[i + 1].endswith("月"):
                month = parts[i + 1].replace("月", "")
                if i + 2 < len(parts):
                    day_part = parts[i + 2]
                    # 处理 "6.1" 格式: 最后一段是日
                    if "." in day_part:
                        day = day_part.split(".")[-1]
                    else:
                        day = day_part.replace("日", "")
    if year and month and day:
        try:
            return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
        except ValueError:
            return ""
    return ""


# ============================================================
# 券商识别
# ============================================================

def identify_broker(stem: str) -> tuple[str, str]:
    """
    从文件名stem中识别券商。
    返回 (broker_raw, remaining_topic)
    
    关键逻辑：优先用标准短横线"-"分割（券商格式标准），
    只有当"-"分割的前缀不匹配任何券商时，才尝试其他分隔符。
    """
    # 尝试按分隔符分割
    # 支持的分隔符: - (标准) _ — (em dash) 空格
    # 关键：优先尝试"-"，因为标准格式是"券商-主题-日期"
    # "—"通常是主题内部的中文破折号，不应作为券商分割符
    separators = ["-", "_", " ", "—"]

    for sep in separators:
        if sep not in stem:
            continue
        parts = stem.split(sep, 1)
        if len(parts) < 2:
            continue
        prefix = parts[0].strip()
        # 尝试匹配券商
        for pattern in BROKER_PATTERNS_SORTED:
            # 精确匹配前缀
            if prefix == pattern:
                remaining = stem[len(prefix) + len(sep):].strip()
                return pattern, remaining
            # 前缀包含券商名（如 "高盛集团" 包含 "高盛"）
            # 但前缀不能太长（避免"摩根大通-亚洲机器人"这种把整个行业名当prefix的情况）
            if pattern in prefix and len(prefix) <= len(pattern) + 4:
                remaining = stem[len(prefix) + len(sep):].strip()
                return pattern, remaining

    # 如果没有分隔符，尝试从开头匹配券商
    for pattern in BROKER_PATTERNS_SORTED:
        if stem.startswith(pattern):
            remaining = stem[len(pattern):].strip()
            # 去掉开头的分隔符
            for sep in separators:
                if remaining.startswith(sep):
                    remaining = remaining[len(sep):].strip()
                    break
            return pattern, remaining

    # 英文版格式处理：券商中文名紧跟数字年份（如 "摩根大通2026年..."）
    # 尝试匹配紧跟年份的券商名
    m = re.match(r'^(.+?)((?:20\d{2})年)', stem)
    if m:
        potential_broker = m.group(1).strip()
        for pattern in BROKER_PATTERNS_SORTED:
            if pattern in potential_broker or potential_broker in pattern:
                remaining = stem[len(potential_broker):].strip()
                return pattern, remaining

    # 英文格式：英文券商名紧跟年份（如 "Morgan Stanley-..."、"Goldman Sachs ..."
    # 但这些通常有分隔符，已在上面处理。此处处理空格分隔的英文券商
    # 如 "Morgan Stanley CIO Brief"
    for pattern in BROKER_PATTERNS_SORTED:
        if pattern in stem and len(pattern) >= 5:  # 只匹配长模式避免误匹配
            idx = stem.index(pattern)
            if idx == 0 or (idx > 0 and stem[idx-1] in separators):
                remaining = stem[idx + len(pattern):].strip()
                for sep in separators:
                    if remaining.startswith(sep):
                        remaining = remaining[len(sep):].strip()
                        break
                return pattern, remaining

    return "", stem


def normalize_broker(broker_raw: str) -> str:
    """归一化券商名"""
    if not broker_raw:
        return "未知券商"
    # 直接查表
    if broker_raw in BROKER_ALIASES:
        return BROKER_ALIASES[broker_raw]
    # 去除空格后查表
    cleaned = broker_raw.replace(" ", "")
    for k, v in BROKER_ALIASES.items():
        if k.replace(" ", "") == cleaned:
            return v
    return broker_raw  # 返回原名（非标准券商）


# ============================================================
# 公司名与股票代码提取
# ============================================================

# 中文/混合括号: 公司名（代码）/公司名(代码.交易所)
RE_CN_STOCK = re.compile(
    r'([^：:\n（）()]{1,80}?)\s*[（(]((?:\d{4,6}|[A-Z]{1,8})(?:\.[A-Z]{1,4})?)[）)]'
)
# 英文括号: Company Name (TICKER.EXCHANGE)
RE_EN_STOCK = re.compile(
    r'([A-Za-z][A-Za-z0-9\s&.\'-]{1,80}?)\s*\(([A-Z0-9]{1,8}\.[A-Z]{1,4})\)'
)
# 仅股票代码
RE_STOCK_ONLY = re.compile(r'[（(]((?:\d{4,6}|[A-Z]{1,8})(?:\.[A-Z]{1,4})?)[）)]')


def extract_company_and_code(topic: str) -> tuple[str, str]:
    """从主题文本中提取公司名和股票代码"""
    # 优先匹配中文括号模式
    m = RE_CN_STOCK.search(topic)
    if m:
        company = m.group(1).strip()
        code = m.group(2)
        return company, code

    # 英文括号模式
    m = RE_EN_STOCK.search(topic)
    if m:
        company = m.group(1).strip()
        code = m.group(2)
        return company, code

    # 仅股票代码（无公司名）
    m = RE_STOCK_ONLY.search(topic)
    if m:
        return "", m.group(1)

    return "", ""


def normalize_company_name(company_name: str, stock_code: str = "") -> str:
    """清洗公司名噪声，并用高置信 ticker 主别名统一公司名。"""
    ticker = _normalize_ticker(stock_code)
    company = (company_name or "").strip()

    if company:
        company = re.sub(r'\s+', ' ', company).strip(" -_：:;，,")
        company = _strip_company_noise_prefix(company, ticker)
        company = _canonicalize_company_alias(company)

    if ticker in TICKER_COMPANY_ALIASES:
        return TICKER_COMPANY_ALIASES[ticker]

    return company


def _strip_company_noise_prefix(company_name: str, ticker: str = "") -> str:
    """去掉 Cantor/Piper 这类文件名里的 ADV_/AI_/TICKER_ 前缀。"""
    m = re.match(r'^([A-Za-z0-9]{1,12})_(.+)$', company_name)
    if not m:
        return company_name

    prefix = m.group(1).upper()
    rest = m.group(2).strip(" -_：:;，,")
    if not rest:
        return company_name

    if prefix == ticker or prefix in COMPANY_NOISE_PREFIXES:
        return rest

    return company_name


def _canonicalize_company_alias(company_name: str) -> str:
    """将高频中英文别名归一为主展示名。"""
    if not company_name:
        return ""
    if company_name in COMPANY_ALIAS_CANONICAL:
        return COMPANY_ALIAS_CANONICAL[company_name]

    key = _company_alias_key(company_name)
    for alias, canonical in COMPANY_ALIAS_CANONICAL.items():
        if _company_alias_key(alias) == key:
            return canonical
    return company_name


def _company_alias_key(company_name: str) -> str:
    return re.sub(r'[^0-9a-z\u4e00-\u9fff]+', '', company_name.lower())


def _is_non_company_ticker(stock_code: str) -> bool:
    """识别宏观/汇率/指数代码，避免被当成公司 ticker。"""
    ticker = _normalize_ticker(stock_code)
    return bool(ticker and ticker in NON_COMPANY_TICKERS)


def _is_generic_ticker_context(topic: str) -> bool:
    """识别带前缀代码的晨会/策略/宏观标题，避免误回填成个股。"""
    if not topic:
        return False
    topic_l = topic.lower()
    return any(pattern.lower() in topic_l for pattern in GENERIC_TICKER_CONTEXT_PATTERNS)


# ============================================================
# 评级提取
# ============================================================

def extract_rating(topic: str) -> tuple[str, str]:
    """从主题文本中提取评级和评级操作"""
    rating = ""
    action = ""

    # 提取评级
    for keyword, normalized in RATING_KEYWORDS.items():
        if keyword in topic:
            rating = normalized
            break

    # 提取操作
    for keyword, normalized in RATING_ACTION_KEYWORDS.items():
        if keyword in topic:
            action = normalized
            break

    return rating, action


# ============================================================
# 行业分类
# ============================================================

def classify_industry(topic: str, company_name: str, stock_code: str = "") -> tuple[str, str, bool]:
    """
    对研报进行行业分类。
    返回 (industry_l1, industry_l2, is_industry_report)
    """
    # 1. 公司名直接映射
    if company_name:
        for known_name, industry in KNOWN_COMPANIES.items():
            if _matches_known_name(known_name, company_name) or _matches_known_name(company_name, known_name):
                l2 = infer_l2_from_company(topic, known_name, industry)
                return industry, l2, False

    # 1.2 股票代码/ticker 直接映射。处理 Company_note_LULU、BMO-ARX-NYSE 等格式。
    ticker = _normalize_ticker(stock_code)
    if ticker and ticker in TICKER_INDUSTRY:
        industry = TICKER_INDUSTRY[ticker]
        l2 = infer_l2_from_company(topic, ticker, industry)
        return industry, l2, False

    topic_ticker = _find_known_ticker(topic)
    if topic_ticker:
        industry = TICKER_INDUSTRY[topic_ticker]
        l2 = infer_l2_from_company(topic, topic_ticker, industry)
        return industry, l2, False

    # 1.5 即使没有提取到 company_name，也在 topic 中搜索已知公司名
    # (很多文件公司名不在括号中，而是在主题文本中)
    full_text = topic
    for known_name, industry in KNOWN_COMPANIES.items():
        if len(known_name) >= 2 and _matches_known_name(known_name, full_text):
            l2 = infer_l2_from_company(topic, known_name, industry)
            return industry, l2, False

    # 2. 关键词匹配（加权评分）
    best_l1 = ""
    best_l2 = ""
    best_score = 0.0

    for l1, config in INDUSTRY_TAXONOMY.items():
        l1_score = 0.0
        l2_best = ""
        l2_best_score = 0.0

        # 匹配一级关键词
        for kw in config["keywords_l1"]:
            if _keyword_matches(kw, topic):
                weight = KEYWORD_WEIGHTS.get(kw, DEFAULT_KEYWORD_WEIGHT)
                l1_score += weight

        # 匹配二级关键词
        for l2, keywords in config["sub_categories"].items():
            l2_score = 0.0
            for kw in keywords:
                if _keyword_matches(kw, topic):
                    weight = KEYWORD_WEIGHTS.get(kw, DEFAULT_KEYWORD_WEIGHT)
                    l2_score += weight
            if l2_score > l2_best_score:
                l2_best_score = l2_score
                l2_best = l2

        total_score = l1_score + l2_best_score
        if total_score > best_score:
            best_score = total_score
            best_l1 = l1
            best_l2 = l2_best

    if best_score > 0:
        is_industry = best_l2 == "" or not _has_company_indicator(topic)
        return best_l1, best_l2, is_industry

    # 3. 无法分类
    return "其他", "", True


def _matches_known_name(needle: str, haystack: str) -> bool:
    """公司名匹配：中文走原样匹配，英文长词允许大小写不敏感。"""
    if not needle or not haystack:
        return False
    if re.fullmatch(r'[A-Za-z0-9&.\'\- ]+', needle):
        if len(re.sub(r'[^A-Za-z0-9]+', '', needle)) < 3:
            return False
        return _contains_ascii_phrase(needle, haystack)
    if needle in haystack:
        return True
    # 避免 BP/GM/GE 这类短英文代码在普通单词里误伤。
    if len(needle) < 3:
        return False
    return needle.lower() in haystack.lower()


def _contains_ascii_phrase(needle: str, haystack: str) -> bool:
    """大小写不敏感的 ASCII 词边界匹配，避免每次动态编译正则。"""
    needle_l = needle.lower().replace("_", " ")
    haystack_l = haystack.lower().replace("_", " ")
    start = haystack_l.find(needle_l)
    while start != -1:
        end = start + len(needle_l)
        before_ok = start == 0 or not haystack_l[start - 1].isalnum()
        after_ok = end == len(haystack_l) or not haystack_l[end:end + 1].isalnum()
        if before_ok and after_ok:
            return True
        start = haystack_l.find(needle_l, start + 1)
    return False


def _keyword_matches(keyword: str, text: str) -> bool:
    """行业关键词匹配：短 ASCII 关键词（AI/EV/PC/5G/FX 等）必须整词命中，
    否则 'ev' 会命中 'Revenue'、'ai' 会命中 'Daily'；长关键词沿用宽松子串匹配。"""
    if not keyword or not text:
        return False
    if len(keyword) <= 3 and keyword.isascii():
        return _contains_ascii_phrase(keyword, text)
    return keyword.lower() in text.lower()


def _normalize_ticker(stock_code: str) -> str:
    """把 0700.HK / CHPT.NSDQ / BBT 等规范为 ticker 主体。"""
    if not stock_code:
        return ""
    ticker = stock_code.strip().upper()
    if "." in ticker:
        ticker = ticker.split(".", 1)[0]
    return ticker


def _find_known_ticker(text: str) -> str:
    """在文本中查找高置信 ticker，避免把普通英文单词当作代码。"""
    if not text:
        return ""
    candidates = []
    seen = set()
    for token in re.findall(r'(?<![A-Za-z0-9])([A-Z0-9]{2,8}(?:\.[A-Z]{1,4})?)(?![A-Za-z0-9])', text):
        ticker = token.split(".", 1)[0]
        if ticker in AMBIGUOUS_TEXT_TICKERS:
            continue
        if ticker in TICKER_INDUSTRY and ticker not in seen:
            candidates.append(ticker)
            seen.add(ticker)
    return candidates[0] if candidates else ""


def infer_l2_from_company(topic: str, company_name: str, l1: str) -> str:
    """根据公司名和主题推断二级子行业"""
    # 1. 优先查公司与二级子行业直映映射表
    if company_name and COMPANY_SUB_INDUSTRY and l1 in INDUSTRY_TAXONOMY:
        valid_subcats = INDUSTRY_TAXONOMY[l1]["sub_categories"]
        if company_name in COMPANY_SUB_INDUSTRY:
            mapped_l2 = COMPANY_SUB_INDUSTRY[company_name]
            if mapped_l2 in valid_subcats:
                return mapped_l2

        for comp, mapped_l2 in COMPANY_SUB_INDUSTRY.items():
            if _matches_known_name(comp, company_name) or _matches_known_name(company_name, comp):
                if mapped_l2 in valid_subcats:
                    return mapped_l2

    # 2. 匹配主题关键词
    if l1 not in INDUSTRY_TAXONOMY:
        return ""
    config = INDUSTRY_TAXONOMY[l1]
    best_l2 = ""
    best_score = 0.0
    for l2, keywords in config["sub_categories"].items():
        score = 0.0
        for kw in keywords:
            if _keyword_matches(kw, topic):
                score += KEYWORD_WEIGHTS.get(kw, DEFAULT_KEYWORD_WEIGHT)
        if score > best_score:
            best_score = score
            best_l2 = l2
    return best_l2


def _has_company_indicator(topic: str) -> bool:
    """判断主题文本中是否包含公司名指示符"""
    # 有股票代码 → 个股报告
    if RE_CN_STOCK.search(topic) or RE_EN_STOCK.search(topic) or RE_STOCK_ONLY.search(topic):
        return False  # 有公司，不是行业报告
    # 有关键词"公司"且非纯行业研究
    return True


# ============================================================
# 文件名解析主函数
# ============================================================

def parse_filename(filepath: str) -> ReportMeta:
    """解析单个PDF文件名，返回ReportMeta"""
    filename = os.path.basename(filepath)
    stem = filename
    if stem.lower().endswith(".pdf"):
        stem = stem[:-4]
    # 去掉重复后缀 (1)
    stem = re.sub(r'\s*\(\d+\)$', '', stem)

    # 去掉【XX页】后缀及随后的_XXXX标记（如【17页】_BI53）
    stem = re.sub(r'【\d+页?】(_[A-Za-z0-9]{2,6})?$', '', stem)
    # 也处理【XX页】在中间的情况（后面还有内容）
    stem = re.sub(r'【\d+页?】', '', stem)
    # 去除尾部哈希后缀（如 -260531-77e6a7f35e76）；只认紧跟 6 位以上日期数字的哈希，
    # 否则会把「-20260301」这类 8 位日期当成哈希删掉（2026-11-03 修正，影响 152 行旧记录）
    stem = re.sub(r'(?<=\d{6})-[0-9a-f]{8,16}$', '', stem, flags=re.I)

    # 提取日期
    date = extract_date_from_filename(stem)
    if not date:
        date = extract_date_from_path(filepath)

    # ★ 关键改动：在识别券商前，先去掉头部日期前缀 ★
    # 2025年格式多为 YYYYMMDD-Broker-Topic 或 YYYY-MM-DD_Broker_Topic
    # 需要先去掉日期，identify_broker才能正确识别券商
    broker_stem = stem
    prefix_stock_code = ""
    # 去掉头部 YYYYMMDD- / YYMMDD- / YYYY-MM-DD-
    m = re.match(r'^(?:20\d{2}[-_]?\d{2}[-_]?\d{2}|2\d{5})[-_]', broker_stem)
    if m:
        broker_stem = broker_stem[m.end():]

    # 识别券商（使用去掉日期前缀后的文本）
    broker_raw, remaining = identify_broker(broker_stem)

    # 如果broker_stem去掉日期后没识别到券商，也尝试用完整stem识别
    # （可能是中文格式 券商-主题-日期，日期在尾部）
    if not broker_raw and broker_stem != stem:
        broker_raw2, remaining2 = identify_broker(stem)
        if broker_raw2:
            broker_raw = broker_raw2
            remaining = remaining2

    # 通用格式：YYYY-MM-DD-TICKER.EX-Broker-Topic
    # 如 2025-12-05-DOCU.OQ-JPMorgan-DocuSign...
    m_prefixed = re.match(r'^([A-Z0-9]{1,8}\.[A-Z]{1,4})[-_](.+)', broker_stem, re.IGNORECASE)
    if m_prefixed:
        prefix_stock_code = m_prefixed.group(1).upper()
        if not broker_raw:
            broker_raw, remaining = identify_broker(m_prefixed.group(2))

    # ★ CLSA特殊格式处理 ★
    # 格式: YYYY-MM-DD-STOCKCODE-CLSA-Topic (如 2025-09-01-STEG.SI-CLSA-Asean Morning Notes)
    # 或:   YYYY-MM-DD-CLSA-Topic (无股票代码)
    if not broker_raw:
        m_clsa = re.match(r'^[A-Z0-9]{2,6}\.[A-Z]{2,3}-(.+)', broker_stem)
        if m_clsa:
            broker_raw, remaining = identify_broker(m_clsa.group(1))
            if not broker_raw and m_clsa.group(1).startswith("CLSA"):
                broker_raw = "CLSA"
                remaining = m_clsa.group(1)[4:].lstrip("-_")

    # ★ BMO/RBC 格式: Broker-STOCKCODE-EXCHANGE-Topic ★
    # 如 BMO-BIIB-NSDQ-A-Beta Turns SubQ → 已识别BMO为broker，但topic含STOCKCODE-EXCHANGE
    # 需要在topic中识别并移除这类股票代码前缀

    # 去掉尾部日期部分（已提取）
    topic = remaining
    if date:
        # 去掉主题中的日期后缀
        date_patterns = [
            r'[-_]?20\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:-[0-9a-f]{8,16})?$',
            r'(?<!\d)[-_]?2\d(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:-[0-9a-f]{8,16})?$',
        ]
        for pat in date_patterns:
            m = re.search(pat, topic, re.IGNORECASE)
            if m:
                topic = topic[:m.start()].strip()
                break

    # 兜底清理任何残留的尾部哈希后缀
    topic = re.sub(r'(?<=\d{6})-[0-9a-f]{8,16}$', '', topic, flags=re.IGNORECASE).strip(" -_：:")

    # 去掉头部日期（YYYYMMDD- 格式）
    m = re.match(r'^\d{8}[-_\s]', topic)
    if m:
        topic = topic[m.end():].strip()

    # ★ 去掉BMO/RBC格式中topic开头的STOCKCODE-EXCHANGE-前缀 ★
    # 如 "BIIB-NSDQ-A-Beta Turns SubQ" → 去掉 "BIIB-NSDQ-"
    m = re.match(r'^([A-Z0-9]{1,6})-([A-Z]{2,5})-', topic)
    if m:
        prefix_stock_code = f"{m.group(1)}.{m.group(2)}"
        topic = topic[m.end():].strip()
    elif broker_raw in {"BMO", "RBC"}:
        m = re.match(r'^([A-Z0-9]{2,6})-', topic)
        if m:
            prefix_stock_code = m.group(1)
            topic = topic[m.end():].strip()

    # ★ 去掉CLSA格式中topic开头的STOCKCODE前缀 ★
    # 如 "4967.T-Japan Morning Notes" → 去掉 "4967.T-"
    m = re.match(r'^([0-9A-Z]{2,6}\.[A-Z]{1,4})-', topic)
    if m:
        prefix_stock_code = m.group(1)
        topic = topic[m.end():].strip()

    # ★ 去掉主题中的残余【页数】标记 ★
    topic = re.sub(r'【\d+页?】', '', topic)

    # 归一化券商
    broker = normalize_broker(broker_raw)

    # 提取公司名和股票代码
    company_name, stock_code = extract_company_and_code(topic)
    stock_code_from_prefix = False
    if not stock_code and prefix_stock_code:
        stock_code = prefix_stock_code
        stock_code_from_prefix = True
    if stock_code_from_prefix and _is_generic_ticker_context(topic):
        stock_code = ""
    if stock_code and _is_non_company_ticker(stock_code):
        stock_code = ""
    company_name = normalize_company_name(company_name, stock_code)

    # 去掉公司名+股票代码部分，得到更干净的主题
    clean_topic = topic
    if company_name and stock_code:
        clean_topic = RE_CN_STOCK.sub('', clean_topic, count=1).strip()
        clean_topic = RE_EN_STOCK.sub('', clean_topic, count=1).strip()
    elif stock_code:
        clean_topic = RE_STOCK_ONLY.sub('', clean_topic, count=1).strip()
    clean_topic = clean_topic.strip(" -_：:")

    # 提取评级
    rating, rating_action = extract_rating(topic)

    # 行业分类：使用原始topic（含公司名和股票代码），以便匹配已知公司名
    industry_l1, industry_l2, is_industry_report = classify_industry(topic, company_name, stock_code)

    return ReportMeta(
        filepath=filepath,
        filename=filename,
        broker=broker,
        broker_raw=broker_raw,
        date=date,
        topic=clean_topic or topic,
        company_name=company_name,
        stock_code=stock_code,
        industry_l1=industry_l1,
        industry_l2=industry_l2,
        is_industry_report=is_industry_report,
        rating=rating,
        rating_action=rating_action,
    )


# ============================================================
# Markdown 生成
# ============================================================

def generate_markdown(reports: list[ReportMeta], output_path: str, year: str):
    """生成层级式Markdown文档"""

    # 按行业分组
    industry_groups = defaultdict(lambda: defaultdict(list))
    other_reports = []

    for r in reports:
        if r.industry_l1 == "其他":
            other_reports.append(r)
        else:
            l2 = r.industry_l2 or "综合"
            industry_groups[r.industry_l1][l2].append(r)

    # 统计
    total = len(reports)
    classified = total - len(other_reports)
    coverage = classified / total * 100 if total > 0 else 0
    broker_set = set(r.broker for r in reports if r.broker != "未知券商")

    lines = []
    w = lines.append  # shorthand

    # 标题
    w(f"# {year}年外资研报分类索引\n")
    w(f"> 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    w(f"> 文件总数: {total:,} | 已分类: {classified:,} ({coverage:.1f}%) | 未分类: {len(other_reports):,}")
    w(f"> 覆盖券商: {len(broker_set)} 家\n")
    w("---\n")

    # 目录
    w("## 目录\n")
    for l1 in INDUSTRY_ORDER:
        if l1 in industry_groups:
            l2_count = len(industry_groups[l1])
            report_count = sum(len(v) for v in industry_groups[l1].values())
            anchor = l1.replace(" ", "-")
            w(f"- [{l1}](#{anchor}) ({report_count:,} 篇)")
            for l2 in sorted(industry_groups[l1].keys()):
                l2_anchor = l2.replace(" ", "-")
                w(f"  - [{l2}](#{l2_anchor}) ({len(industry_groups[l1][l2]):,} 篇)")
    if other_reports:
        w(f"- [其他](#其他) ({len(other_reports):,} 篇)")
    w("\n---\n")

    # 各行业章节
    section_num = 0
    for l1 in INDUSTRY_ORDER:
        if l1 not in industry_groups:
            continue
        section_num += 1
        l1_reports = industry_groups[l1]
        total_l1 = sum(len(v) for v in l1_reports.values())

        # 行业统计
        broker_counter = Counter()
        for l2_reports in l1_reports.values():
            for r in l2_reports:
                broker_counter[r.broker] += 1
        broker_stat = ", ".join(f"{b}({c})" for b, c in broker_counter.most_common(8))

        w(f"## {_cn_num(section_num)}、{l1}\n")
        w(f"> 共 {total_l1:,} 篇 | 覆盖券商: {broker_stat}\n")

        # 二级子行业
        for l2 in sorted(l1_reports.keys()):
            l2_reports = l1_reports[l2]
            w(f"### {l2}\n")
            w(f"> 共 {len(l2_reports):,} 篇\n")

            # 按公司分组
            company_groups = defaultdict(list)
            industry_level_reports = []
            for r in l2_reports:
                if r.company_name:
                    company_groups[r.company_name].append(r)
                else:
                    industry_level_reports.append(r)

            # 先输出行业总览报告
            if industry_level_reports:
                w(f"#### [行业总览] {l2}\n")
                _write_report_table(w, industry_level_reports, show_company=False)
                w("")

            # 再输出公司报告
            for comp_name in sorted(company_groups.keys()):
                comp_reports = company_groups[comp_name]
                # 尝试获取股票代码
                code = ""
                for r in comp_reports:
                    if r.stock_code:
                        code = r.stock_code
                        break
                header = f"{comp_name}"
                if code:
                    header += f" ({code})"
                w(f"#### {header}\n")
                _write_report_table(w, comp_reports, show_company=False)

                # 券商观点汇总
                if comp_reports:
                    rating_counter = Counter()
                    for r in comp_reports:
                        if r.rating:
                            rating_counter[r.rating] += 1
                    if rating_counter:
                        summary = " | ".join(f"{k}({v}家)" for k, v in rating_counter.most_common())
                        w(f"> **券商观点汇总**: {summary}\n")
                w("")

        w("---\n")

    # 其他
    if other_reports:
        w("## 其他\n")
        w(f"> 共 {len(other_reports):,} 篇无法自动分类\n")
        _write_report_table(w, other_reports[:500], show_company=True)  # 限制数量
        if len(other_reports) > 500:
            w(f"\n> ... 仅显示前 500 篇，共 {len(other_reports):,} 篇\n")
        w("---\n")

    # 附录A：分类统计
    w("## 附录A：分类统计\n")
    w("### A.1 一级行业分布\n")
    w("| 行业 | 文件数 | 占比 |")
    w("|------|--------|------|")
    for l1 in INDUSTRY_ORDER:
        if l1 in industry_groups:
            cnt = sum(len(v) for v in industry_groups[l1].values())
            pct = cnt / total * 100
            w(f"| {l1} | {cnt:,} | {pct:.1f}% |")
    if other_reports:
        pct = len(other_reports) / total * 100
        w(f"| 其他 | {len(other_reports):,} | {pct:.1f}% |")
    w("")

    w("### A.2 二级子行业分布\n")
    w("| 一级行业 | 二级子行业 | 文件数 |")
    w("|----------|-----------|--------|")
    for l1 in INDUSTRY_ORDER:
        if l1 in industry_groups:
            for l2 in sorted(industry_groups[l1].keys()):
                cnt = len(industry_groups[l1][l2])
                w(f"| {l1} | {l2} | {cnt:,} |")
    w("")

    w("### A.3 券商覆盖统计\n")
    w("| 券商 | 文件数 | 覆盖行业数 |")
    w("|------|--------|-----------|")
    broker_industry = defaultdict(set)
    for r in reports:
        if r.broker != "未知券商":
            broker_industry[r.broker].add(r.industry_l1)
    for broker, industries in sorted(broker_industry.items(), key=lambda x: -len(x[1])):
        cnt = sum(1 for r in reports if r.broker == broker)
        w(f"| {broker} | {cnt:,} | {len(industries)} |")
    w("")

    w("### A.4 高频公司覆盖统计（前50）\n")
    w("| 公司 | 文件数 | 覆盖券商数 | 所属行业 |")
    w("|------|--------|-----------|----------|")
    company_broker = defaultdict(lambda: defaultdict(set))
    company_industry = {}
    for r in reports:
        if r.company_name:
            company_broker[r.company_name][r.broker].add(r.date)
            company_industry[r.company_name] = r.industry_l1
    company_by_count = sorted(
        company_broker.items(),
        key=lambda x: -sum(len(dates) for dates in x[1].values())
    )[:50]
    for comp, broker_dates in company_by_count:
        cnt = sum(len(dates) for dates in broker_dates.values())
        broker_cnt = len(broker_dates)
        ind = company_industry.get(comp, "")
        w(f"| {comp} | {cnt:,} | {broker_cnt} | {ind} |")
    w("")

    # 附录B：券商名称归一化对照表
    w("## 附录B：券商名称归一化对照表\n")
    w("| 规范名 | 变体列表 |")
    w("|--------|---------|")
    broker_variants = defaultdict(list)
    for variant, canonical in BROKER_ALIASES.items():
        if variant != canonical:
            broker_variants[canonical].append(variant)
    for canonical in sorted(broker_variants.keys()):
        variants = "、".join(sorted(broker_variants[canonical], key=len, reverse=True))
        w(f"| {canonical} | {variants} |")
    w("")

    # 附录C：未分类文件
    if other_reports:
        w("## 附录C：未分类文件列表\n")
        for r in other_reports[:200]:
            w(f"- `{r.filename}` | 券商: {r.broker} | 日期: {r.date or '未知'}")
        if len(other_reports) > 200:
            w(f"\n> ... 共 {len(other_reports):,} 篇，仅显示前 200 篇")
        w("")

    # 写入文件
    with open(output_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"✅ Markdown 已生成: {output_path}")
    print(f"   总文件数: {total:,}")
    print(f"   已分类: {classified:,} ({coverage:.1f}%)")
    print(f"   未分类: {len(other_reports):,}")
    print(f"   覆盖券商: {len(broker_set)} 家")


def _cn_num(n: int) -> str:
    """数字转中文序号"""
    cn = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十",
          "十一", "十二", "十三", "十四", "十五"]
    if 0 < n < len(cn):
        return cn[n]
    return str(n)


def _write_report_table(w, reports: list[ReportMeta], show_company: bool = False):
    """写入研报表格"""
    # 按日期降序、券商名排序
    reports_sorted = sorted(reports, key=lambda r: (r.date or "0000", r.broker), reverse=True)

    # 表头
    if show_company:
        w("| 券商 | 日期 | 公司 | 评级 | 操作 | 报告标题 |")
        w("|------|------|------|------|------|----------|")
    else:
        w("| 券商 | 日期 | 评级 | 操作 | 报告标题 |")
        w("|------|------|------|------|----------|")

    for r in reports_sorted:
        # 简化路径显示
        short_path = r.topic[:80] if r.topic else r.filename.replace(".pdf", "")
        # 转义Markdown表格中的管道符
        short_path = short_path.replace("|", "｜")

        if show_company:
            comp = r.company_name or "-"
            w(f"| {r.broker} | {r.date or '未知'} | {comp} | {r.rating or '-'} | {r.rating_action or '-'} | {short_path} |")
        else:
            w(f"| {r.broker} | {r.date or '未知'} | {r.rating or '-'} | {r.rating_action or '-'} | {short_path} |")


# ============================================================
# JSONL 输出
# ============================================================

def save_jsonl(reports: list[ReportMeta], output_path: str):
    """保存元数据为JSONL格式"""
    with open(output_path, "w", encoding="utf-8") as f:
        for r in reports:
            f.write(json.dumps(asdict(r), ensure_ascii=False) + "\n")
    print(f"✅ JSONL 已保存: {output_path} ({len(reports):,} 条记录)")


# ============================================================
# 主流程
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="外资研报分类索引生成器")
    parser.add_argument("--year", default="2026", help="年份（默认2026）")
    parser.add_argument("--input", default=None, help="输入目录（默认 /Volumes/NAMEZY/外资研报/{year}年/）")
    parser.add_argument("--output", default=None, help="输出目录（默认 ./output/）")
    parser.add_argument("--no-summary", action="store_true", help="禁用大模型摘要增强（纯文件名基线模式）")
    parser.add_argument("--summary-path", default=None, help="自定义摘要 JSONL 路径（默认自动发现）")
    args = parser.parse_args()

    # 设置路径
    base_dir = Path(__file__).parent
    input_dir = args.input or str(base_dir / f"{args.year}年")
    output_dir = args.output or str(base_dir / "output")
    os.makedirs(output_dir, exist_ok=True)

    print(f"📂 扫描目录: {input_dir}")

    # Step 1: 扫描文件
    pdf_files = scan_pdf_files(input_dir)
    print(f"📄 发现 PDF 文件: {len(pdf_files):,} 个")

    # Step 2: 载入摘要索引（若开启）
    summaries_index = {}
    if not args.no_summary:
        summaries_index = load_summaries_index(args.summary_path)
        if summaries_index:
            print(f"🧠 载入大模型结构化摘要: {len(summaries_index):,} 篇")
        else:
            print("ℹ️ 未发现摘要文件或摘要为空，回退至纯文件名模式")

    # Step 3: 解析与分类
    reports = []
    parse_errors = 0
    summary_hits = 0
    enhanced_other_count = 0
    enhanced_comp_count = 0
    enhanced_rate_count = 0

    for fp in pdf_files:
        try:
            r = parse_filename(fp)
            if summaries_index:
                fn = os.path.basename(fp)
                s_entry = summaries_index.get(fn) or summaries_index.get(fp) or summaries_index.get(Path(fn).stem)
                if s_entry:
                    summary_hits += 1
                    was_other = (r.industry_l1 == "其他")
                    had_comp = bool(r.company_name)
                    had_rate = bool(r.rating)

                    r, reasons = enhance_report_meta_with_summary(
                        r,
                        s_entry,
                        normalize_comp_fn=normalize_company_name,
                        infer_l2_fn=infer_l2_from_company,
                    )
                    if was_other and r.industry_l1 != "其他":
                        enhanced_other_count += 1
                    if not had_comp and r.company_name:
                        enhanced_comp_count += 1
                    if not had_rate and r.rating:
                        enhanced_rate_count += 1

            reports.append(r)
        except Exception as e:
            parse_errors += 1
            if parse_errors <= 5:
                print(f"⚠️ 解析失败: {fp} — {e}")

    if parse_errors > 5:
        print(f"⚠️ 共 {parse_errors} 个文件解析失败")

    print(f"✅ 解析完成: {len(reports):,} 条记录")
    if summaries_index:
        print(f"   摘要命中: {summary_hits:,} 篇 ({summary_hits/len(reports)*100:.1f}%)" if reports else "")
        print(f"   消除未分类(其他): +{enhanced_other_count:,} 篇")
        print(f"   补全公司名称: +{enhanced_comp_count:,} 篇")
        print(f"   补全投资评级: +{enhanced_rate_count:,} 篇")

    # Step 4: 保存中间数据
    jsonl_path = os.path.join(output_dir, f"{args.year}_report_meta.jsonl")
    save_jsonl(reports, jsonl_path)

    # Step 5: 生成Markdown
    md_path = os.path.join(output_dir, f"{args.year}_report_index.md")
    generate_markdown(reports, md_path, args.year)

    # Step 6: 快速统计
    print("\n📊 快速统计:")
    total = len(reports)
    l1_counter = Counter(r.industry_l1 for r in reports)
    for l1, cnt in l1_counter.most_common():
        pct = cnt / total * 100 if total > 0 else 0
        print(f"   {l1}: {cnt:,} ({pct:.1f}%)")

    comp_count = sum(1 for r in reports if r.company_name)
    rate_count = sum(1 for r in reports if r.rating)
    print(f"\n   公司覆盖率: {comp_count:,}/{total:,} ({comp_count/total*100:.1f}%)" if total else "")
    print(f"   评级覆盖率: {rate_count:,}/{total:,} ({rate_count/total*100:.1f}%)" if total else "")

    broker_counter = Counter(r.broker for r in reports)
    print(f"\n   Top 5 券商:")
    for broker, cnt in broker_counter.most_common(5):
        print(f"   {broker}: {cnt:,}")


if __name__ == "__main__":
    main()
