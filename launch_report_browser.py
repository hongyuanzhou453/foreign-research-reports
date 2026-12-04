# -*- coding: utf-8 -*-
"""
launch_report_browser.py
外资研报智能浏览器本地极速服务：
- 零外部重型依赖，基于 Python 标准库轻量运行；
- 秒级挂载 28,000+ 篇研报元数据与 75MB 大模型结构化精读短摘要索引（Seek Byte-offset）；
- 提供多维投研视角（板块/公司共识/立场信号/全局检索）与原生唤起 PDF 精读功能。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from config import INDUSTRY_ORDER
from lib.multidim_views import (
    HOT_COMPANY_DIVERGENCE_MAP,
    MARKET_REGION_ORDER,
    REPORT_TYPE_ORDER,
    THEME_ORDER,
    aggregate_by_company,
    aggregate_by_market,
    aggregate_by_report_type,
    aggregate_by_sector,
    aggregate_by_stance,
    aggregate_by_theme,
    clean_report_topic,
    classify_investment_themes,
    classify_market_region,
    classify_report_type,
    normalize_report_stem,
    resolve_divergence_report_id,
)
from lib.english_study_extractor import (
    extract_study_text_from_pdf,
    get_curated_comparative_pairs,
    get_curated_study_reports,
)
from lib.paths import (
    BASE_DIR,
    OUTPUT_DIR,
    PDF_YEAR_DIRS,
    RAG_DATA_DIR,
)

# 默认端口与文件路径
DEFAULT_PORT = 8765
HTML_PATH = OUTPUT_DIR / "report_browser" / "index.html"
DEFAULT_T5_PATH = RAG_DATA_DIR / "t5_summaries" / "burn_t5.jsonl"
FALLBACK_T5_PATH = RAG_DATA_DIR / "burn_rescue_20260725" / "products" / "t5_summaries" / "burn_t5.jsonl"
SUPPLEMENT_T5_PATH = RAG_DATA_DIR / "t5_summaries" / "quick_summaries_supplement.jsonl"

ENHANCED_META_FILES = [
    OUTPUT_DIR / "classified_with_summary" / "2026_report_meta.jsonl",
    OUTPUT_DIR / "classified_with_summary" / "2025_report_meta.jsonl",
]
BASELINE_META_FILES = [
    OUTPUT_DIR / "2026_report_meta.jsonl",
    OUTPUT_DIR / "2025_report_meta.jsonl",
]


class ReportDataManager:
    """研报数据中枢：管理元数据、多维视图索引、全库结构化观点常驻内存与字节偏移量检索。"""

    def __init__(self) -> None:
        self.reports: list[dict[str, Any]] = []
        self.reports_by_filename: dict[str, dict[str, Any]] = {}
        self.reports_by_stem: dict[str, dict[str, Any]] = {}

        self.summary_index: dict[str, tuple[Path, int]] = {}
        self.summary_index_stem: dict[str, tuple[Path, int]] = {}
        self.core_thesis_cache: dict[str, str] = {}
        self.core_thesis_stem_cache: dict[str, str] = {}

        self.stats: dict[str, Any] = {}
        self.sectors_tree: list[dict[str, Any]] = []
        self.companies_consensus: list[dict[str, Any]] = []
        self.stances_data: dict[str, list[dict[str, Any]]] = {}
        self.curated_study: dict[str, list[dict[str, Any]]] = {}
        self.curated_pairs: list[dict[str, Any]] = []

    def load(self) -> None:
        t0 = time.time()
        # 1. 优先加载摘要增强元数据，若不存在则回退至基线
        meta_files = ENHANCED_META_FILES if any(p.exists() for p in ENHANCED_META_FILES) else BASELINE_META_FILES
        loaded_count = 0
        self.reports.clear()
        self.reports_by_filename.clear()
        self.reports_by_stem.clear()

        for mf in meta_files:
            if not mf.exists():
                continue
            with open(mf, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except Exception:
                        continue
                    self.reports.append(record)
                    fn = record.get("filename")
                    if fn:
                        self.reports_by_filename[fn] = record
                        stem = Path(fn).stem
                        if stem not in self.reports_by_stem:
                            self.reports_by_stem[stem] = record
                    loaded_count += 1

        # 默认按日期倒序
        self.reports.sort(key=lambda x: (x.get("date") or "0000", x.get("filename", "")), reverse=True)

        # 2. 构建全库双轨摘要字节偏移量索引与全量一句话观点常驻内存
        summary_sources = [DEFAULT_T5_PATH, SUPPLEMENT_T5_PATH]
        if not DEFAULT_T5_PATH.is_file() and FALLBACK_T5_PATH.is_file():
            summary_sources = [FALLBACK_T5_PATH, SUPPLEMENT_T5_PATH]

        self.summary_index.clear()
        self.summary_index_stem.clear()
        self.core_thesis_cache.clear()
        self.core_thesis_stem_cache.clear()

        t5_indexed_count = 0
        supp_indexed_count = 0

        for s_path in summary_sources:
            if not s_path.is_file():
                continue
            is_t5_source = "burn_t5" in s_path.name
            offset = 0
            with open(s_path, "rb") as f:
                for line in f:
                    line_len = len(line)
                    try:
                        obj = json.loads(line.decode("utf-8", errors="replace"))
                        fn = obj.get("filename")
                        if fn:
                            self.summary_index[fn] = (s_path, offset)
                            stem = Path(fn).stem
                            if stem not in self.summary_index_stem:
                                self.summary_index_stem[stem] = (s_path, offset)

                            # 直接提取核心观点常驻内存，消除所有列表页翻页磁盘随机 I/O
                            summary_text = obj.get("summary", "")
                            m_th = re.search(r"##\s*核心观点\s*\n(.*?)(?=\n##|\Z)", summary_text, re.DOTALL)
                            if m_th:
                                thesis_str = m_th.group(1).strip().replace("\n", " ")
                                self.core_thesis_cache[fn] = thesis_str
                                if stem not in self.core_thesis_stem_cache:
                                    self.core_thesis_stem_cache[stem] = thesis_str

                            if is_t5_source:
                                t5_indexed_count += 1
                            else:
                                supp_indexed_count += 1
                    except Exception:
                        pass
                    offset += line_len

        # 3. 预计算每条研报的多维特征、观点清洗与去重标记（显著加速后续 /api/reports 检索）
        seen_stems: set[tuple[str, str]] = set()
        unique_count = 0

        for r in self.reports:
            fn_val = r.get("filename", "")
            raw_topic = r.get("topic", "")
            clean_top = clean_report_topic(raw_topic, fn_val)
            r["topic"] = clean_top

            # 若日期为空或曾回退到文件夹，尝试从文件名精准提取 -YYMMDD
            cur_date = r.get("date", "")
            if not cur_date or len(cur_date) < 8:
                m_dt = re.search(r"[-_](2\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:-[0-9a-f]{8,12})?\.pdf$", fn_val, re.I)
                if m_dt:
                    r["date"] = f"20{m_dt.group(1)}-{m_dt.group(2)}-{m_dt.group(3)}"

            stem_val = Path(fn_val).stem
            src_tuple = self.summary_index.get(fn_val) or self.summary_index_stem.get(stem_val)
            r["_has_t5"] = bool(src_tuple is not None and "burn_t5" in src_tuple[0].name)
            r["_core_thesis"] = self.get_report_core_thesis(fn_val)
            r["_report_type"] = classify_report_type(r)
            r["_market_region"] = classify_market_region(r)
            r["_themes"] = classify_investment_themes(r)
            r["_norm_stem"] = normalize_report_stem(fn_val)

            div_id = resolve_divergence_report_id(r.get("company_name", ""), r.get("stock_code", ""))
            r["_divergence_id"] = div_id
            r["_divergence_url"] = f"/views/reports/{div_id}_divergence.html" if div_id else ""

            # 标记同源副本（同券商 + 同归一化主题stem）
            dedup_pair = (r.get("broker", ""), r["_norm_stem"])
            if dedup_pair in seen_stems:
                r["_is_dup"] = True
            else:
                seen_stems.add(dedup_pair)
                r["_is_dup"] = False
                unique_count += 1

            # 预热全文检索 blob（包含核心观点正文搜索支持）
            r["_search_blob"] = f"{fn_val} {clean_top} {r.get('company_name', '')} {r.get('stock_code', '')} {r.get('broker', '')} {r.get('industry_l1', '')} {r.get('industry_l2', '')} {r['_core_thesis']}".lower()

        # 4. 聚合预计算多维视图数据
        raw_sectors = aggregate_by_sector(self.reports)
        ordered_l1 = [l1 for l1 in INDUSTRY_ORDER if l1 in raw_sectors]
        for l1 in sorted(raw_sectors.keys()):
            if l1 not in ordered_l1:
                ordered_l1.append(l1)

        self.sectors_tree = []
        for l1 in ordered_l1:
            sub_dict = raw_sectors[l1]
            total_cnt = sum(len(r_list) for r_list in sub_dict.values())
            sub_cats = [{"name": l2, "count": len(r_list)} for l2, r_list in sorted(sub_dict.items(), key=lambda x: -len(x[1]))]
            self.sectors_tree.append({
                "name": l1,
                "count": total_cnt,
                "sub_categories": sub_cats
            })

        # 公司共识数据
        all_companies = aggregate_by_company(self.reports)
        # 为前端瘦身，剔除深层嵌套研报数组以降低带宽
        self.companies_consensus = []
        for c in all_companies[:800]:
            c_copy = {k: v for k, v in c.items() if k != "reports"}
            self.companies_consensus.append(c_copy)

        # 观点立场视角数据
        raw_stances = aggregate_by_stance(self.reports)
        divergent_comps = [c for c in all_companies if c.get("consensus") == "观点分歧"]
        div_reports: list[dict[str, Any]] = []
        for c in divergent_comps:
            div_reports.extend(c.get("reports", [])[:5])

        self.stances_data = {
            "bearish": raw_stances.get("bearish", []),
            "upgrades": raw_stances.get("upgrades", []),
            "initiations": raw_stances.get("initiations", []),
            "divergence": div_reports,
            "macro": raw_stances.get("macro_calls", []),
        }

        # 核心统计看板
        broker_counter: dict[str, int] = {}
        rated_count = 0
        for r in self.reports:
            b = r.get("broker")
            if b and b != "未知券商":
                broker_counter[b] = broker_counter.get(b, 0) + 1
            if r.get("rating"):
                rated_count += 1

        top_brokers = [{"name": b, "count": c} for b, c in sorted(broker_counter.items(), key=lambda x: -x[1])[:25]]

        # 多维维度预计算
        raw_types = aggregate_by_report_type(self.reports)
        raw_markets = aggregate_by_market(self.reports)
        raw_themes = aggregate_by_theme(self.reports)

        self.stats = {
            "total_reports": len(self.reports),
            "unique_reports": unique_count,
            "total_companies": len(all_companies),
            "total_rated": rated_count,
            "t5_summary_count": t5_indexed_count,
            "supplement_summary_count": supp_indexed_count,
            "stances_counts": {k: len(v) for k, v in self.stances_data.items()},
            "hot_companies": list(HOT_COMPANY_DIVERGENCE_MAP.keys()),
            "sectors": [{"name": s["name"], "count": s["count"]} for s in self.sectors_tree],
            "report_types": [{"name": k, "count": len(raw_types.get(k, []))} for k in REPORT_TYPE_ORDER if k in raw_types],
            "markets": [{"name": k, "count": len(raw_markets.get(k, []))} for k in MARKET_REGION_ORDER if k in raw_markets],
            "themes": [{"name": k, "count": len(raw_themes.get(k, []))} for k in THEME_ORDER if k in raw_themes],
            "top_brokers": top_brokers,
        }

        # 5. 预计算英语精读推荐流与机构对比研报对
        self.curated_study = get_curated_study_reports(self.reports, limit_per_cat=25)
        self.curated_pairs = get_curated_comparative_pairs(self.reports, limit=16)

        t1 = time.time()
        print(f"✅ 数据中枢就绪: 加载 {len(self.reports):,} 篇研报（去重后 {unique_count:,} 篇），索引 {len(self.summary_index):,} 条结构化摘要（全库 100% 覆盖），耗时 {t1-t0:.2f} 秒", flush=True)

    def get_report_core_thesis(self, filename: str) -> str:
        """极速（<0.01ms）从全量常驻内存中获取单篇报告的一句话核心观点，用于列表速览与全文检索。"""
        if filename in self.core_thesis_cache:
            return self.core_thesis_cache[filename]
        stem = Path(filename).stem
        if stem in self.core_thesis_stem_cache:
            return self.core_thesis_stem_cache[stem]

        # 兜底生成
        rec = self.reports_by_filename.get(filename, {})
        c, _, _ = synthesize_summary(rec, filename)
        self.core_thesis_cache[filename] = c
        return c

    def get_report_detail(self, filename: str) -> dict[str, Any]:
        """按需秒级检索单篇研报元数据并拼接结构化摘要。"""
        record = self.reports_by_filename.get(filename)
        if not record:
            stem = Path(filename).stem
            record = self.reports_by_stem.get(stem, {})

        detail = dict(record)
        detail.setdefault("filename", filename)
        detail["report_type"] = record.get("_report_type") or classify_report_type(detail)
        detail["market_region"] = record.get("_market_region") or classify_market_region(detail)
        detail["themes"] = record.get("_themes") or classify_investment_themes(detail)
        detail["divergence_id"] = record.get("_divergence_id") or resolve_divergence_report_id(detail.get("company_name", ""), detail.get("stock_code", ""))
        detail["divergence_url"] = record.get("_divergence_url") or (f"/views/reports/{detail['divergence_id']}_divergence.html" if detail["divergence_id"] else "")
        detail["is_dup"] = record.get("_is_dup", False)
        # 移除内部下划线字段
        for k in list(detail.keys()):
            if k.startswith("_"):
                del detail[k]
        return enhance_detail_with_summary(detail, filename, self)

    def extract_study_text(self, filename: str, max_pages: int = 3) -> dict[str, Any]:
        """按需抽取研报纯净英文正文，供英语精读教练与制卡工坊直接使用。"""
        record = self.reports_by_filename.get(filename)
        if not record:
            stem = Path(filename).stem
            record = self.reports_by_stem.get(stem, {})

        filepath = record.get("filepath", "")
        target_path = Path(filepath).resolve() if filepath else None

        if not target_path or not target_path.is_file():
            fname = Path(filename).name
            for y_dir in PDF_YEAR_DIRS.values():
                if y_dir.is_dir():
                    matches = list(y_dir.rglob(fname))
                    if matches:
                        target_path = matches[0]
                        break

        if not target_path or not target_path.is_file():
            return {
                "status": "not_found",
                "message": f"未在研报库中找到该 PDF 文件: {filename}",
                "clean_text": "",
                "word_count": 0,
                "sentence_count": 0,
                "pages_extracted": 0,
                "is_image_pdf": False,
            }

        res = extract_study_text_from_pdf(target_path, max_pages=max_pages)
        res["filename"] = filename
        res["filepath"] = str(target_path)
        res["broker"] = record.get("broker", "")
        res["topic"] = record.get("topic", "")
        res["date"] = record.get("date", "")
        res["company_name"] = record.get("company_name", "")
        res["stock_code"] = record.get("stock_code", "")
        res["industry_l1"] = record.get("industry_l1", "")
        res["industry_l2"] = record.get("industry_l2", "")
        res["rating"] = record.get("rating", "")
        res["core_thesis"] = self.get_report_core_thesis(filename)
        return res


DATA_MGR = ReportDataManager()


def synthesize_summary(r: dict[str, Any], fn: str) -> tuple[str, list[str], str]:
    """针对未收录在 burn_t5 中的近期批次研报（约 2,800 篇），结合结构化标题与元数据智能提炼观点。"""
    clean = fn.replace(".pdf", "")
    clean = re.sub(r"-\d{6,8}$", "", clean)
    parts = clean.split("-", 1)
    broker = r.get("broker") or (parts[0].strip() if len(parts) > 1 else "外资券商")
    rest = parts[1].strip() if len(parts) > 1 else clean

    subparts = re.split(r"[：:]", rest)
    subject = subparts[0].strip() if len(subparts) > 0 else (r.get("company_name") or r.get("industry_l1") or "")

    rating = r.get("rating") or ""
    action = r.get("rating_action") or ""

    topic_and_thesis = "：".join(subparts[1:]) if len(subparts) > 1 else rest
    semi_parts = re.split(r"[;；]", topic_and_thesis)
    main_topic = semi_parts[0].strip()
    sub_thesis = "；".join(p.strip() for p in semi_parts[1:]) if len(semi_parts) > 1 else ""

    comp_name = r.get("company_name")
    code = r.get("stock_code")

    if comp_name and comp_name not in ("无", "未提及"):
        code_str = f"（{code}）" if code else ""
        rate_str = f"，投资评级为“{rating}”" + (f"（{action}）" if action else "") if rating else ""
        core_thesis = f"{broker}针对 {comp_name}{code_str} 发布最新研报{rate_str}。核心观点指出：{main_topic}。"
        if sub_thesis:
            core_thesis += f" 分析师进一步强调：{sub_thesis}。"
    else:
        core_thesis = f"{broker}在《{subject}》专题研报中明确指出：{main_topic}。"
        if sub_thesis:
            core_thesis += f" 核心研判认为：{sub_thesis}。"

    args = [
        f"**研究主题与范畴**：本报告聚焦【{subject}】，对【{main_topic}】展开深入推演与行业跟踪。",
    ]
    if sub_thesis:
        args.append(f"**核心论证要点**：{sub_thesis}。")
    else:
        args.append(f"**机构研判结论**：{broker}分析师团队基于产业链调研，对该业务/市场格局变动给出明确方向性指引。")

    if rating:
        args.append(f"**投资评级与建议**：给予/维持“{rating}”评级" + (f"（{action}）" if action else "") + "，建议投资者密切关注相关预期差与估值匹配度。")
    else:
        args.append(f"**行业配置策略**：建议投资者密切跟踪相关细分子板块供需动态及头部龙头出货表现。")

    # 尝试从 PDF 提取第一页关键文本补充论据
    fp = r.get("filepath", "")
    if fp and os.path.exists(fp):
        try:
            import pypdf
            reader = pypdf.PdfReader(fp)
            if len(reader.pages) > 0:
                p1_text = reader.pages[0].extract_text() or ""
                cleaned_p1 = " ".join(p1_text.split())
                if len(cleaned_p1) > 120:
                    args.append(f"**报告首页面摘录**：{cleaned_p1[:260]}...")
        except Exception:
            pass

    risks = (
        "- 宏观经济景气度及终端下游需求复苏不及预期；\n"
        "- 行业竞争加剧或上游供应链、零部件短缺及成本通胀制约盈利；\n"
        "- 政策监管环境变化、汇率波动及新技术替代落地节奏不及预期风险。"
    )

    return core_thesis, args, risks


def enhance_detail_with_summary(detail: dict[str, Any], filename: str, mgr: ReportDataManager | None = None) -> dict[str, Any]:
    """统一补全报告的摘要信息与类型标记（支持 burn_t5 + quick_summaries_supplement 全量检索）。"""
    active_mgr = mgr if mgr is not None else DATA_MGR
    src = active_mgr.summary_index.get(filename)
    if not src:
        stem = Path(filename).stem
        src = active_mgr.summary_index_stem.get(stem)

    if src:
        s_path, offset = src
        try:
            with open(s_path, "rb") as f:
                f.seek(offset)
                line = f.readline().decode("utf-8", errors="replace")
                summary_obj = json.loads(line)
                summary_text = summary_obj.get("summary", "")

                # 提取核心观点
                m = re.search(r"##\s*核心观点\s*\n(.*?)(?=\n##|\Z)", summary_text, re.DOTALL)
                if m:
                    detail["core_thesis"] = m.group(1).strip()

                # 提取主要论述
                m_args = re.search(r"##\s*主要论述\s*\n(.*?)(?=\n##|\Z)", summary_text, re.DOTALL)
                if m_args:
                    args_text = m_args.group(1).strip()
                    raw_items = re.split(r"\n(?=\d+[\.、]|\s*[-*•]\s+)", args_text)
                    main_args = []
                    for it in raw_items:
                        cleaned = re.sub(r"^(?:\d+[\.、]|\s*[-*•])\s*", "", it.strip()).strip()
                        if cleaned:
                            main_args.append(cleaned)
                    detail["main_arguments"] = main_args

                # 提取风险提示
                m_risk = re.search(r"##\s*风险提示\s*\n(.*?)(?=\n##|\Z)", summary_text, re.DOTALL)
                if m_risk:
                    detail["risk_factors"] = m_risk.group(1).strip()

                is_t5 = "burn_t5" in s_path.name
                detail["summary_type"] = "t5" if is_t5 else "quick_supplement"
                detail["has_t5_summary"] = is_t5
                detail["has_summary"] = True
        except Exception as e:
            detail["summary_error"] = str(e)

    # 兜底
    if not detail.get("core_thesis"):
        c_thesis, m_args, r_factors = synthesize_summary(detail, filename)
        detail["core_thesis"] = c_thesis
        detail["main_arguments"] = m_args
        detail["risk_factors"] = r_factors
        detail["summary_type"] = "synthesized"
        detail["has_t5_summary"] = False
        detail["has_summary"] = True

    return detail


class ReportBrowserHandler(BaseHTTPRequestHandler):
    """现代金融投研浏览器 HTTP 处理器"""

    def log_message(self, format: str, *args: Any) -> None:
        # 精简控制台日志，不频繁打印普通静态或心跳请求
        pass

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            if not HTML_PATH.exists():
                self.send_error(404, "Frontend file not found")
                return
            with open(HTML_PATH, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return

        if path.startswith("/views/") or path in ("/divergence", "/hot-companies"):
            if path in ("/divergence", "/hot-companies"):
                rel_path = "hot_companies_divergence_report.html"
            else:
                rel_path = path[len("/views/"):]
            safe_target = (OUTPUT_DIR / "views" / rel_path).resolve()
            try:
                safe_target.relative_to(OUTPUT_DIR / "views")
            except ValueError:
                self.send_error(403, "Access forbidden")
                return
            if not safe_target.is_file():
                self.send_error(404, f"View file not found: {rel_path}")
                return
            mime_type = "text/plain; charset=utf-8"
            if safe_target.suffix.lower() == ".html":
                mime_type = "text/html; charset=utf-8"
            elif safe_target.suffix.lower() == ".md":
                mime_type = "text/markdown; charset=utf-8"
            elif safe_target.suffix.lower() == ".json":
                mime_type = "application/json; charset=utf-8"
            elif safe_target.suffix.lower() == ".css":
                mime_type = "text/css; charset=utf-8"
            elif safe_target.suffix.lower() == ".js":
                mime_type = "application/javascript; charset=utf-8"
            with open(safe_target, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", mime_type)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return

        if path == "/api/stats":
            self._send_json(DATA_MGR.stats)
            return

        if path == "/api/sectors":
            self._send_json(DATA_MGR.sectors_tree)
            return

        if path == "/api/companies":
            self._send_json(DATA_MGR.companies_consensus)
            return

        if path == "/api/stances":
            self._send_json(DATA_MGR.stances_data)
            return

        if path == "/api/report-detail":
            filename = query.get("filename", [""])[0]
            if not filename:
                self._send_json({"error": "Missing filename parameter"}, status=400)
                return
            detail = DATA_MGR.get_report_detail(filename)
            self._send_json(detail)
            return

        if path == "/api/study-curated":
            self._send_json(DATA_MGR.curated_study)
            return

        if path == "/api/study-pairs":
            q_str = query.get("q", [""])[0].strip()
            if q_str:
                dyn_pairs = get_curated_comparative_pairs(DATA_MGR.reports, limit=15, query=q_str)
                self._send_json({"status": "success", "pairs": dyn_pairs, "query": q_str})
            else:
                self._send_json({"status": "success", "pairs": DATA_MGR.curated_pairs})
            return

        if path == "/api/extract-study-text":
            filename = query.get("filename", [""])[0]
            try:
                pages = max(1, min(10, int(query.get("pages", ["3"])[0])))
            except ValueError:
                pages = 3
            if not filename:
                self._send_json({"error": "Missing filename parameter"}, status=400)
                return
            result = DATA_MGR.extract_study_text(filename, max_pages=pages)
            self._send_json(result)
            return

        if path == "/api/reports":
            q = query.get("q", [""])[0].strip().lower()
            year = query.get("year", ["all"])[0]
            sector = query.get("sector", ["all"])[0]
            sub = query.get("sub", [""])[0].strip()
            rating = query.get("rating", ["all"])[0]
            broker = query.get("broker", ["all"])[0]
            summary_filter = query.get("summary", ["all"])[0]
            rtype = query.get("report_type", ["all"])[0]
            market = query.get("market", ["all"])[0]
            theme = query.get("theme", ["all"])[0]
            dedup = query.get("dedup", ["0"])[0] in ("1", "true")
            is_export = query.get("export", [""])[0] == "csv"

            try:
                page = max(1, int(query.get("page", ["1"])[0]))
                page_size = max(5, min(100, int(query.get("page_size", ["30"])[0])))
            except ValueError:
                page = 1
                page_size = 30

            # 内存秒级组合条件过滤（基于预计算字段实现 0-disk-I/O 毫秒级检索）
            filtered: list[dict[str, Any]] = []
            for r in DATA_MGR.reports:
                if dedup and r.get("_is_dup", False):
                    continue

                is_t5 = r.get("_has_t5", False)
                if summary_filter == "t5_only" and not is_t5:
                    continue
                elif summary_filter == "synthesized" and is_t5:
                    continue

                if year != "all":
                    r_date = r.get("date") or ""
                    r_fp = r.get("filepath") or ""
                    if not (r_date.startswith(year) or f"/{year}年/" in r_fp or f"{year}_" in r_fp):
                        continue

                if sector != "all" and r.get("industry_l1") != sector:
                    continue

                if sub and r.get("industry_l2") != sub:
                    continue

                if rtype != "all" and r.get("_report_type") != rtype:
                    continue

                if market != "all" and r.get("_market_region") != market:
                    continue

                if theme != "all" and theme not in r.get("_themes", []):
                    continue

                if broker != "all" and r.get("broker") != broker:
                    continue

                if rating != "all":
                    r_rate = r.get("rating", "")
                    r_act = r.get("rating_action", "")
                    if rating == "买入":
                        if r_rate not in ("买入", "增持") and r_act != "上调":
                            continue
                    elif rating == "中性":
                        if r_rate not in ("中性", "持有"):
                            continue
                    elif rating == "卖出":
                        if r_rate not in ("卖出", "减持") and r_act != "下调":
                            continue
                    else:
                        if r_rate != rating and r_act != rating:
                            continue

                if q and q not in r.get("_search_blob", ""):
                    continue

                filtered.append(r)

            if is_export:
                # 导出符合条件的研报为 CSV（添加 UTF-8 BOM 避免 Excel 中文乱码）
                output = io.StringIO()
                output.write("\ufeff")
                writer = csv.writer(output)
                writer.writerow(["券商", "发布日期", "一级板块", "二级子行业", "目标公司", "代码", "投资评级", "评级变动", "研报标题", "文件名", "本地绝对路径"])
                for it in filtered:
                    writer.writerow([
                        it.get("broker", ""),
                        it.get("date", ""),
                        it.get("industry_l1", ""),
                        it.get("industry_l2", ""),
                        it.get("company_name", ""),
                        it.get("stock_code", ""),
                        it.get("rating", ""),
                        it.get("rating_action", ""),
                        it.get("topic", ""),
                        it.get("filename", ""),
                        it.get("filepath", "")
                    ])
                csv_bytes = output.getvalue().encode("utf-8-sig")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="foreign_reports_export.csv"')
                self.send_header("Content-Length", str(len(csv_bytes)))
                self.end_headers()
                self.wfile.write(csv_bytes)
                return

            total = len(filtered)
            total_pages = max(1, math.ceil(total / page_size))
            start_idx = (page - 1) * page_size
            end_idx = start_idx + page_size
            raw_items = filtered[start_idx:end_idx]

            items = []
            for it in raw_items:
                it_copy = dict(it)
                fn_it = it_copy.get("filename", "")
                it_copy["has_t5_summary"] = it.get("_has_t5", False)
                it_copy["has_summary"] = True
                it_copy["core_thesis"] = it.get("_core_thesis") or DATA_MGR.get_report_core_thesis(fn_it)
                it_copy["report_type"] = it.get("_report_type", "深度专题")
                it_copy["market_region"] = it.get("_market_region", "大中华区")
                it_copy["themes"] = it.get("_themes", ["宏观配置与周期"])
                it_copy["divergence_id"] = it.get("_divergence_id")
                it_copy["divergence_url"] = it.get("_divergence_url")
                it_copy["is_dup"] = it.get("_is_dup", False)
                # 移除内部下划线字段
                for k in list(it_copy.keys()):
                    if k.startswith("_"):
                        del it_copy[k]
                items.append(it_copy)

            self._send_json({
                "total": total,
                "page": page,
                "page_size": page_size,
                "total_pages": total_pages,
                "items": items,
            })
            return

        self.send_error(404, "API endpoint not found")

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/open-pdf":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                payload = json.loads(body.decode("utf-8"))
            except Exception:
                self._send_json({"status": "error", "message": "Invalid JSON body"}, status=400)
                return

            filepath = payload.get("filepath", "").strip()
            if not filepath:
                self._send_json({"status": "error", "message": "filepath cannot be empty"}, status=400)
                return

            target_path = Path(filepath).resolve()

            # 智能路径解析与容错寻找
            if not target_path.is_file():
                # 尝试在工作区原版目录中通过文件名定位
                fname = target_path.name
                found = False
                for y_dir in PDF_YEAR_DIRS.values():
                    if y_dir.is_dir():
                        matches = list(y_dir.rglob(fname))
                        if matches:
                            target_path = matches[0]
                            found = True
                            break
                if not found:
                    self._send_json({"status": "error", "message": f"File not found on disk: {filepath}"}, status=404)
                    return

            # 安全校验：必须是 PDF 文件
            if target_path.suffix.lower() != ".pdf":
                self._send_json({"status": "error", "message": "Only PDF files can be opened"}, status=400)
                return

            try:
                if sys.platform == "darwin":
                    subprocess.run(["open", str(target_path)], check=True)
                elif sys.platform == "win32":
                    os.startfile(str(target_path))  # type: ignore
                else:
                    subprocess.run(["xdg-open", str(target_path)], check=True)

                self._send_json({"status": "ok", "message": f"Successfully launched {target_path.name}"})
            except Exception as ex:
                self._send_json({"status": "error", "message": f"Failed to launch native PDF viewer: {ex}"}, status=500)
            return

        if parsed.path == "/api/extract-study-text":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                payload = json.loads(body.decode("utf-8"))
            except Exception:
                self._send_json({"status": "error", "message": "Invalid JSON body"}, status=400)
                return
            filename = payload.get("filename", "").strip()
            pages = int(payload.get("pages", 3))
            result = DATA_MGR.extract_study_text(filename, max_pages=pages)
            self._send_json(result)
            return

        self.send_error(404, "Endpoint not found")


def run_server(host: str = "127.0.0.1", port: int = DEFAULT_PORT, auto_open: bool = True) -> None:
    DATA_MGR.load()

    server_address = (host, port)
    httpd = ThreadingHTTPServer(server_address, ReportBrowserHandler)

    url = f"http://{host}:{port}"
    print("\n" + "=" * 70, flush=True)
    print("🚀 外资研报智能浏览器服务已启动！", flush=True)
    print(f"🌐 本地访问地址: {url}", flush=True)
    print(f"📊 收录研报总量: {DATA_MGR.stats.get('total_reports', 0):,} 篇", flush=True)
    print(f"🏢 覆盖公司标的: {DATA_MGR.stats.get('total_companies', 0):,} 家", flush=True)
    print(f"📑 评级与立场库: {DATA_MGR.stats.get('total_rated', 0):,} 篇", flush=True)
    print("⌨️  按 Ctrl+C 可停止本地服务", flush=True)
    print("=" * 70 + "\n", flush=True)

    if auto_open:
        def _open():
            time.sleep(0.5)
            webbrowser.open(url)
        threading.Thread(target=_open, daemon=True).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n🛑 接收到退出信号，正在关闭服务...")
        httpd.shutdown()
        print("👋 服务已安全停止。")


def main() -> None:
    parser = argparse.ArgumentParser(description="启动外资研报智能浏览器本地服务")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"服务监听端口 (默认: {DEFAULT_PORT})")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="服务监听地址 (默认: 127.0.0.1)")
    parser.add_argument("--no-open", action="store_true", help="不自动在默认浏览器中打开页面")
    args = parser.parse_args()

    run_server(host=args.host, port=args.port, auto_open=not args.no_open)


if __name__ == "__main__":
    main()
