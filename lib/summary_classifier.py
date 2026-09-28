# -*- coding: utf-8 -*-
"""
lib/summary_classifier.py
结合大模型抽取摘要（T5/T4）完善研报元数据与行业分类的核心共享库模块。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from config import (
    INDUSTRY_TAXONOMY,
    KEYWORD_WEIGHTS,
    DEFAULT_KEYWORD_WEIGHT,
    KNOWN_COMPANIES,
    TICKER_INDUSTRY,
    RATING_KEYWORDS,
    RATING_ACTION_KEYWORDS,
)
from lib.paths import RAG_DATA_DIR

DEFAULT_T5_PATH = RAG_DATA_DIR / "t5_summaries" / "burn_t5.jsonl"
FALLBACK_T5_PATH = RAG_DATA_DIR / "burn_rescue_20260725" / "products" / "t5_summaries" / "burn_t5.jsonl"


def resolve_summary_path(custom_path: Path | str | None = None) -> Path | None:
    """解析摘要文件路径，优先自定义路径，其次标准路径，最后兜底抢救快照路径。"""
    if custom_path:
        p = Path(custom_path)
        if p.is_file():
            return p
    if DEFAULT_T5_PATH.is_file():
        return DEFAULT_T5_PATH
    if FALLBACK_T5_PATH.is_file():
        return FALLBACK_T5_PATH
    return None


def load_summaries_index(summary_path: Path | str | None = None) -> dict[str, dict[str, Any]]:
    """
    高效加载摘要 JSONL，建立多重索引映射：
    - 按文件名（filename）精确索引
    - 按文件全路径（filepath）索引
    - 按去除扩展名后的 stem 索引作为兜底
    """
    resolved = resolve_summary_path(summary_path)
    if not resolved:
        return {}

    index: dict[str, dict[str, Any]] = {}
    with open(resolved, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except Exception:
                continue

            fn = data.get("filename")
            fp = data.get("filepath")
            if fn:
                index[fn] = data
                stem = Path(fn).stem
                if stem not in index:
                    index[stem] = data
            if fp:
                index[fp] = data

    return index


# ============================================================
# 摘要关键信息提取器
# ============================================================

RE_BULLET = re.compile(r'-\s*\*\*([^*]+)\*\*[:：]\s*(.+)')
RE_CORE_THESIS = re.compile(r'##\s*核心观点\s*\n(.*?)(?=\n##|\Z)', re.DOTALL)
RE_COMP_WITH_CODE = re.compile(r'([^（()]+?)\s*[（(]([A-Za-z0-9_.\s]+)[）)]')


def parse_summary_bullets(summary_text: str) -> dict[str, str]:
    """提取摘要中 ## 关键信息 下的所有 bullet 项"""
    bullets: dict[str, str] = {}
    if not summary_text:
        return bullets

    for m in RE_BULLET.finditer(summary_text):
        key = m.group(1).strip()
        val = m.group(2).strip()
        bullets[key] = val
    return bullets


def extract_core_thesis(summary_text: str) -> str:
    """提取摘要中的核心观点文本"""
    if not summary_text:
        return ""
    m = RE_CORE_THESIS.search(summary_text)
    if m:
        return m.group(1).strip()
    return ""


def parse_target_company(raw_comp: str) -> tuple[str, str, bool]:
    """
    从目标公司文本中提取公司名与代码，并判定是否为行业/多标的/宏观分析。
    返回: (company_name, stock_code, is_industry_or_multi)
    """
    if not raw_comp:
        return "", "", True

    raw = raw_comp.strip()
    # 判定行业/宏观或未提及标记
    na_indicators = [
        "未提及", "行业分析", "宏观", "不适用", "无具体", "无目标公司",
        "本研报为行业", "本报告为宏观", "未针对单一", "涉及多家",
        "涵盖多个", "多公司", "行业整体", "全行业", "跨多个行业",
        "本报告为跨资产", "市场展望", "非针对特定公司"
    ]
    if any(ind in raw for ind in na_indicators):
        return "", "", True

    # 包含逗号、分号、顿号等分割多个公司实体
    # 排除名称内常见的 "&" 或 "."
    if any(sep in raw for sep in [",", "，", "、", ";", "；"]) and not raw.startswith("-"):
        return "", "", True

    # 单公司匹配 CompanyName (CODE) 或 CompanyName（CODE）
    m = RE_COMP_WITH_CODE.search(raw)
    if m:
        c_name = m.group(1).strip(" -*•")
        c_code = m.group(2).strip()
        # 清除前缀
        c_name = re.sub(r'^(?:目标公司|公司|目标标的)[:：\s]+', '', c_name)
        return c_name, c_code, False

    # 纯公司名（不含括号），如果长度合理且不是整段描述
    clean_name = raw.strip(" -*•")
    clean_name = re.sub(r'^(?:目标公司|公司|目标标的)[:：\s]+', '', clean_name)
    if 2 <= len(clean_name) <= 50 and not any(p in clean_name for p in ["。", "！", "？", "\n"]):
        return clean_name, "", False

    return "", "", True


# ============================================================
# 行业匹配算法
# ============================================================

def _contains_ascii_phrase(needle: str, haystack: str) -> bool:
    """大小写不敏感的 ASCII 词边界匹配"""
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


def keyword_matches(keyword: str, text: str) -> bool:
    """短英文整词匹配，长词宽松子串匹配"""
    if not keyword or not text:
        return False
    if len(keyword) <= 3 and keyword.isascii():
        return _contains_ascii_phrase(keyword, text)
    return keyword.lower() in text.lower()


def match_sector_to_taxonomy(text: str) -> tuple[str, str, float]:
    """
    将文本（行业板块文本或核心观点）匹配到现有的 13 大行业体系及二级子行业。
    返回: (best_l1, best_l2, best_score)
    """
    if not text:
        return "", "", 0.0

    best_l1 = ""
    best_l2 = ""
    best_score = 0.0

    for l1, config in INDUSTRY_TAXONOMY.items():
        l1_score = 0.0
        l2_best = ""
        l2_best_score = 0.0

        # 一级行业关键词
        for kw in config["keywords_l1"]:
            if keyword_matches(kw, text):
                weight = KEYWORD_WEIGHTS.get(kw, DEFAULT_KEYWORD_WEIGHT)
                l1_score += weight

        # 二级子行业关键词
        for l2, kws in config["sub_categories"].items():
            l2_score = 0.0
            for kw in kws:
                if keyword_matches(kw, text):
                    weight = KEYWORD_WEIGHTS.get(kw, DEFAULT_KEYWORD_WEIGHT)
                    l2_score += weight
            if l2_score > l2_best_score:
                l2_best_score = l2_score
                l2_best = l2

        tot = l1_score + l2_best_score
        if tot > best_score:
            best_score = tot
            best_l1 = l1
            best_l2 = l2_best

    return best_l1, best_l2, best_score


def normalize_summary_rating(raw_rating: str) -> tuple[str, str]:
    """
    从摘要中的评级字段提取规范评级和操作。
    如 '买入 (Buy)' -> ('买入', '')
    """
    if not raw_rating:
        return "", ""

    raw = raw_rating.strip()
    if any(k in raw for k in ["未提及", "不适用", "-", "无评级", "未给出"]):
        return "", ""

    rating = ""
    action = ""

    # 查评级表
    for kw, norm in RATING_KEYWORDS.items():
        if keyword_matches(kw, raw):
            rating = norm
            break

    # 查操作表
    for kw, norm in RATING_ACTION_KEYWORDS.items():
        if keyword_matches(kw, raw):
            action = norm
            break

    return rating, action


# ============================================================
# 核心增强函数
# ============================================================

def enhance_report_meta_with_summary(
    report: Any,
    summary_entry: dict[str, Any] | None,
    normalize_comp_fn: Any = None,
    infer_l2_fn: Any = None,
) -> tuple[Any, dict[str, str]]:
    """
    结合摘要条目增强 ReportMeta。
    保持原有非空元数据的优先级，针对缺失或模糊字段进行高精度补全。
    返回 (enhanced_report, reasons)
    """
    reasons: dict[str, str] = {}
    if not summary_entry:
        return report, reasons

    summary_text = summary_entry.get("summary", "")
    if not summary_text:
        return report, reasons

    bullets = parse_summary_bullets(summary_text)
    raw_comp = bullets.get("目标公司", "")
    raw_sec = bullets.get("行业/板块", "")
    raw_rating = bullets.get("评级", "")
    core_thesis = extract_core_thesis(summary_text)

    # 1. 公司名与股票代码增强
    comp_parsed, code_parsed, is_ind_or_multi = parse_target_company(raw_comp)
    if not report.company_name and comp_parsed:
        norm_name = normalize_comp_fn(comp_parsed, code_parsed or report.stock_code) if normalize_comp_fn else comp_parsed
        if norm_name:
            report.company_name = norm_name
            reasons["company_name"] = f"summary_target_company:{norm_name}"
            if code_parsed and not report.stock_code:
                report.stock_code = code_parsed
                reasons["stock_code"] = f"summary_target_code:{code_parsed}"

    # 2. 投资评级增强
    if not report.rating and raw_rating:
        r_val, r_act = normalize_summary_rating(raw_rating)
        if r_val:
            report.rating = r_val
            reasons["rating"] = f"summary_rating:{r_val}"
        if r_act and not report.rating_action:
            report.rating_action = r_act
            reasons["rating_action"] = f"summary_rating_action:{r_act}"

    # 3. 报告属性判定校准 (is_industry_report)
    if is_ind_or_multi and not report.company_name:
        if not report.is_industry_report:
            report.is_industry_report = True
            reasons["is_industry_report"] = "summary_indicates_industry_or_multi"
    elif report.company_name:
        if report.is_industry_report:
            report.is_industry_report = False
            reasons["is_industry_report"] = "company_identified_as_equity"

    # 4. 行业分类增强 (industry_l1, industry_l2)
    # 情况 A: 原分类为“其他”
    if report.industry_l1 == "其他":
        resolved_l1 = ""
        resolved_l2 = ""
        reason_l1 = ""

        # A.1: 优先检查补全后的公司名或股票代码是否在映射库中
        comp_key = report.company_name
        if comp_key and comp_key in KNOWN_COMPANIES:
            resolved_l1 = KNOWN_COMPANIES[comp_key]
            resolved_l2 = infer_l2_fn(raw_sec or report.topic, comp_key, resolved_l1) if infer_l2_fn else ""
            reason_l1 = f"known_company_from_summary:{comp_key}"
        elif report.stock_code:
            code_key = report.stock_code.split(".")[0].upper()
            if code_key in TICKER_INDUSTRY:
                resolved_l1 = TICKER_INDUSTRY[code_key]
                resolved_l2 = infer_l2_fn(raw_sec or report.topic, code_key, resolved_l1) if infer_l2_fn else ""
                reason_l1 = f"known_ticker_from_summary:{code_key}"

        # A.2: 从摘要提取的“行业/板块”文本匹配
        if not resolved_l1 and raw_sec:
            s_l1, s_l2, s_score = match_sector_to_taxonomy(raw_sec)
            if s_l1 and s_score > 0:
                resolved_l1 = s_l1
                resolved_l2 = s_l2
                reason_l1 = f"summary_sector_keyword:{raw_sec[:30]}"

        # A.3: 结合行业板块 + 核心观点综合匹配
        if not resolved_l1:
            combined_context = f"{raw_sec} {report.topic} {core_thesis[:300]}".strip()
            c_l1, c_l2, c_score = match_sector_to_taxonomy(combined_context)
            if c_l1 and c_score > 0:
                resolved_l1 = c_l1
                resolved_l2 = c_l2
                reason_l1 = f"summary_core_keyword:{c_l1}"

        if resolved_l1:
            report.industry_l1 = resolved_l1
            report.industry_l2 = resolved_l2 or report.industry_l2
            reasons["industry_l1"] = reason_l1

    # 情况 B: 原分类已有一级行业，但二级子行业为空
    elif not report.industry_l2 and (raw_sec or core_thesis):
        if raw_sec:
            _, s_l2, _ = match_sector_to_taxonomy(raw_sec)
            if s_l2:
                report.industry_l2 = s_l2
                reasons["industry_l2"] = f"summary_sector_l2:{s_l2}"

        if not report.industry_l2 and infer_l2_fn:
            inferred_l2 = infer_l2_fn(f"{raw_sec} {core_thesis[:200]}", report.company_name or report.stock_code, report.industry_l1)
            if inferred_l2:
                report.industry_l2 = inferred_l2
                reasons["industry_l2"] = f"summary_inferred_l2:{inferred_l2}"

    return report, reasons
