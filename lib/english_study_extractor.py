# -*- coding: utf-8 -*-
"""
lib/english_study_extractor.py
外资研报专属英语精读语料抽取与清洗器：
- 面向英语精读与投行商业英语学习；
- 智能过滤免责声明、合规披露、分析师名单及联系方式；
- 自动重构段落流、去除换行断句与连字符截断；
- 提取前 1~4 页（Executive Summary / Investment Thesis / Key Takeaways 核心论证区）。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

# 常见合规与版权噪音正则
DISCLAIMER_PATTERNS = [
    re.compile(r"see\s+(?:the\s+)?end\s+of\s+(?:the\s+)?report\s+for\s+analyst\s+certification", re.I),
    re.compile(r"important\s+disclosures\s+can\s+be\s+found", re.I),
    re.compile(r"please\s+see\s+the\s+disclosure\s+section", re.I),
    re.compile(r"member\s+finra\s*/\s*sipc", re.I),
    re.compile(r"regulated\s+by\s+the\s+financial\s+conduct\s+authority", re.I),
    re.compile(r"all\s+rights\s+reserved", re.I),
    re.compile(r"confidential\s+and\s+proprietary", re.I),
    re.compile(r"not\s+for\s+(?:redistribution|distribution|resale)", re.I),
    re.compile(r"equity\s+research\s+disclosures", re.I),
    re.compile(r"distributed\s+by", re.I),
]

# 分析师联系信息特征
ANALYST_CONTACT_PATTERNS = [
    re.compile(r"[\w\.-]+@[\w\.-]+\.(?:com|ca|org|uk|hk|cn|net)\b", re.I),
    re.compile(r"\b(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b"),
    re.compile(r"\b(?:CFA|CPA|CMT|FRM)\b"),
    re.compile(r"\b(?:Analyst|Strategist|Associate|Vice\s+President|Managing\s+Director)\b", re.I),
]

# 图片 PDF 乱码行特征 (Aspose DRM)
GARBLED_PATTERN = re.compile(r"^[A-Za-z0-9]{35,}$")


def clean_research_line(line: str) -> str | None:
    """清理单行文本，若是噪声则返回 None。"""
    l = line.strip()
    if not l:
        return None

    # 1. 过滤乱码行
    if GARBLED_PATTERN.match(l):
        return None

    # 2. 过滤纯页码或页眉编号 (e.g. "Page 1 of 15", "1", "24")
    if re.match(r"^(?:page\s*)?\d+(?:\s*(?:of|/)\s*\d+)?$", l, re.I):
        return None

    # 3. 过滤法律与免责申明行
    for pat in DISCLAIMER_PATTERNS:
        if pat.search(l):
            return None

    # 4. 过滤纯分析师联系方式或机构合规抬头行
    if any(pat.search(l) for pat in ANALYST_CONTACT_PATTERNS):
        # 如果整行很短且包含邮箱/电话/CFA，通常是签名块
        if len(l) < 90 or ("@" in l and ("416" in l or "212" in l or "44" in l or "852" in l)):
            return None

    return l


def dehyphenate_and_reconstruct_paragraphs(lines: list[str]) -> str:
    """
    将行列表重构成流畅的自然段落。
    - 处理行尾连字符换行 (e.g. "macro-" + "economic" -> "macroeconomic")
    - 消除句子内多余换行，拼接为连续行
    - 遇到明确段落分隔、项目符号或标题时保留段落换行
    """
    paragraphs: list[str] = []
    current_para: list[str] = []

    for line in lines:
        line_clean = line.strip()
        if not line_clean:
            if current_para:
                paragraphs.append(" ".join(current_para))
                current_para = []
            continue

        # 判断是否为新的项目符号或独立小标题 (•, -, 1., 2., Reason for change, Impact:)
        is_bullet = bool(re.match(r"^(?:[•\-\*]|(?:\d+[\.\)])|[A-Z][A-Za-z\s]{2,25}:)\s*", line_clean))

        if is_bullet and current_para:
            paragraphs.append(" ".join(current_para))
            current_para = []

        if current_para:
            prev = current_para[-1]
            # 行尾连字符衔接
            if prev.endswith("-") and len(prev) > 1 and prev[-2].isalpha():
                current_para[-1] = prev[:-1] + line_clean
                continue

        current_para.append(line_clean)

    if current_para:
        paragraphs.append(" ".join(current_para))

    # 去重多余空行，段落间双换行
    normalized = "\n\n".join(p for p in paragraphs if p.strip())
    # 清理非标准引号和多余空格
    normalized = re.sub(r"[ \t]+", " ", normalized)
    return normalized.strip()


def extract_study_text_from_pdf(pdf_path: str | Path, max_pages: int = 4) -> dict[str, Any]:
    """
    从目标 PDF 抽取前 max_pages 页的纯净英文正文。
    """
    p = Path(pdf_path).resolve()
    if not p.is_file():
        return {
            "status": "error",
            "message": f"PDF 文件不存在: {p}",
            "clean_text": "",
            "word_count": 0,
            "sentence_count": 0,
            "pages_extracted": 0,
            "is_image_pdf": False,
        }

    raw_text_pages: list[str] = []
    is_image = False

    # 1. 尝试使用 pypdf
    try:
        import pypdf
        reader = pypdf.PdfReader(str(p))
        total_p = len(reader.pages)
        pages_to_read = min(total_p, max_pages)

        for i in range(pages_to_read):
            try:
                t = reader.pages[i].extract_text() or ""
                raw_text_pages.append(t)
            except Exception:
                pass
    except Exception:
        pass

    # 2. 如果 pypdf 提取过短或失败，使用 pdfplumber 兜底
    full_raw = "\n".join(raw_text_pages)
    if len(full_raw.strip()) < 100:
        try:
            import pdfplumber
            with pdfplumber.open(str(p)) as pdf:
                total_p = len(pdf.pages)
                pages_to_read = min(total_p, max_pages)
                raw_text_pages = []
                for i in range(pages_to_read):
                    try:
                        t = pdf.pages[i].extract_text() or ""
                        raw_text_pages.append(t)
                    except Exception:
                        pass
        except Exception:
            pass

    full_raw = "\n".join(raw_text_pages)

    # 3. 检测是否为图片型/DRM乱码型 PDF
    if full_raw.strip().startswith("5Ey") or (len(full_raw) > 50 and sum(1 for c in full_raw if c.isalpha()) / max(1, len(full_raw)) > 0.85 and " " not in full_raw[:200]):
        is_image = True

    if is_image or not full_raw.strip():
        return {
            "status": "unreadable_image" if is_image else "empty",
            "message": "该研报为加密图片型扫描件，文本层不可读" if is_image else "未提取到正文文本",
            "clean_text": "",
            "word_count": 0,
            "sentence_count": 0,
            "pages_extracted": len(raw_text_pages),
            "is_image_pdf": is_image,
        }

    # 4. 执行行过滤与段落重构
    raw_lines = full_raw.splitlines()
    filtered_lines: list[str] = []
    for l in raw_lines:
        cleaned = clean_research_line(l)
        if cleaned:
            filtered_lines.append(cleaned)

    clean_text = dehyphenate_and_reconstruct_paragraphs(filtered_lines)

    # 统计词数与句数
    words = re.findall(r"\b[A-Za-z0-9\'-]+\b", clean_text)
    word_count = len(words)
    sentences = re.split(r"(?<=[.!?])\s+", clean_text)
    sentence_count = len([s for s in sentences if s.strip()])

    return {
        "status": "success",
        "clean_text": clean_text,
        "word_count": word_count,
        "sentence_count": sentence_count,
        "pages_extracted": len(raw_text_pages),
        "is_image_pdf": False,
    }


def get_curated_study_reports(reports: list[dict[str, Any]], limit_per_cat: int = 15) -> dict[str, list[dict[str, Any]]]:
    """
    从研报库全量元数据中，自动提炼最适合英语精读的高价值分类推荐流：
    1. macro: 宏观大势与全球策略 (JPM/GS/MS Macro) - 认识论审慎语气最丰富、句法最严密
    2. tech: 前沿科技与AI芯片 (Tech & Semiconductor Deep Dives) - 专精前沿产业与商业模式
    3. mega_cap: 跨国龙头深度研究 (Apple, Nvidia, Microsoft, TSMC, etc.) - 完整商业论据链
    4. consumer_global: 消费与出海全球化 (Consumer & Global Trade)
    """
    categories: dict[str, list[dict[str, Any]]] = {
        "macro": [],
        "tech": [],
        "mega_cap": [],
        "consumer_global": [],
    }

    tier1_brokers = {"高盛", "摩根士丹利", "摩根大通", "瑞银", "花旗", "伯恩斯坦", "汇丰", "野村"}

    mega_caps = {
        "NVDA", "AAPL", "MSFT", "GOOGL", "AMZN", "META", "TSLA", "TSM", "BABA", "Tencent",
        "英伟达", "苹果", "微软", "谷歌", "亚马逊", "特斯拉", "台积电", "腾讯", "阿里巴巴", "拼多多", "网易",
    }

    seen_files = set()

    for r in reports:
        fn = r.get("filename", "")
        if fn in seen_files:
            continue

        broker = r.get("broker", "")
        l1 = r.get("industry_l1", "")
        topic = r.get("topic", "")
        comp = r.get("company_name", "")
        code = r.get("stock_code", "")

        is_tier1 = broker in tier1_brokers
        if not is_tier1 and broker not in ("TD Cowen", "Jefferies", "Cantor Fitzgerald"):
            continue

        # 1. 宏观策略
        if len(categories["macro"]) < limit_per_cat:
            if l1 == "宏观策略" or any(w in topic for w in ("Macro", "Strategy", "Outlook", "Top of Mind", "Global", "Rates", "Inflation", "宏观")):
                categories["macro"].append(r)
                seen_files.add(fn)
                continue

        # 2. 跨国巨头深度覆盖
        if len(categories["mega_cap"]) < limit_per_cat:
            if any(m.lower() in (comp + " " + code + " " + topic).lower() for m in mega_caps):
                categories["mega_cap"].append(r)
                seen_files.add(fn)
                continue

        # 3. 前沿科技与半导体
        if len(categories["tech"]) < limit_per_cat:
            if l1 in ("半导体", "科技与互联网") or any(w in topic for w in ("AI", "Semiconductor", "GPU", "Cloud", "Software", "算力", "芯片")):
                categories["tech"].append(r)
                seen_files.add(fn)
                continue

        # 4. 消费与全球化出海
        if len(categories["consumer_global"]) < limit_per_cat:
            if l1 in ("消费与零售", "汽车与出行", "医药生物") or any(w in topic for w in ("Export", "Global", "Consumer", "EV", "出海", "全球")):
                categories["consumer_global"].append(r)
                seen_files.add(fn)
                continue

    return categories


def find_comparative_pairs_for_query(reports: list[dict[str, Any]], query_str: str, limit: int = 12) -> list[dict[str, Any]]:
    """
    根据用户输入的关键词（公司名、股票代码、行业或主题），从研报库中动态挖掘两家不同投行的对比研报对。
    """
    q = (query_str or "").strip().lower()
    if not q:
        return get_curated_comparative_pairs(reports, limit=limit)

    tier1_brokers = ["高盛", "摩根士丹利", "摩根大通", "瑞银", "花旗", "伯恩斯坦", "汇丰", "野村", "中金公司", "中信证券", "杰富瑞", "富瑞", "美银", "巴克莱"]

    # 1. 收集与该 query 匹配的研报
    matched_by_entity: dict[str, list[dict[str, Any]]] = {}
    for r in reports:
        comp = (r.get("company_name", "") or "").lower()
        code = (r.get("stock_code", "") or "").lower()
        topic = (r.get("topic", "") or "").lower()
        l1 = (r.get("industry_l1", "") or "").lower()
        l2 = (r.get("industry_l2", "") or "").lower()

        if q in comp or q in code or q in topic or q in l1 or q in l2:
            entity_key = r.get("company_name") or r.get("stock_code") or r.get("topic") or "精选专题"
            matched_by_entity.setdefault(entity_key, []).append(r)

    pairs: list[dict[str, Any]] = []

    # 2. 遍历每个实体分组，寻找两家不同投行的研报配对
    for entity, rep_list in matched_by_entity.items():
        if len(pairs) >= limit:
            break

        # 优先按第一梯队投行去重
        by_broker: dict[str, dict[str, Any]] = {}
        for r in rep_list:
            b = r.get("broker", "其他机构")
            if b not in by_broker:
                by_broker[b] = r
            else:
                # 优先保留有明确评级或日期的报告
                prev = by_broker[b]
                if not prev.get("rating") and r.get("rating"):
                    by_broker[b] = r

        # 排序：优先选择第一梯队投行
        sorted_brokers = sorted(
            by_broker.keys(),
            key=lambda brk: 0 if any(tb in brk for tb in tier1_brokers) else 1
        )

        if len(sorted_brokers) >= 2:
            r_a = by_broker[sorted_brokers[0]]
            r_b = by_broker[sorted_brokers[1]]

            # 智能推断分歧主题
            theme_txt = f"{entity} 机构预期差与投资逻辑分歧"
            if r_a.get("rating") and r_b.get("rating") and r_a.get("rating") != r_b.get("rating"):
                theme_txt = f"{entity} 评级分歧（{r_a.get('rating')} vs {r_b.get('rating')}）与估值博弈"

            pairs.append({
                "pair_id": f"dyn_{len(pairs)+1}_{re.sub(r'[^a-zA-Z0-9]', '', entity)[:10]}",
                "target": entity,
                "theme": theme_txt,
                "report_a": {
                    "filename": r_a.get("filename"),
                    "broker": r_a.get("broker"),
                    "topic": r_a.get("topic"),
                    "date": r_a.get("date"),
                    "company_name": r_a.get("company_name"),
                    "rating": r_a.get("rating"),
                },
                "report_b": {
                    "filename": r_b.get("filename"),
                    "broker": r_b.get("broker"),
                    "topic": r_b.get("topic"),
                    "date": r_b.get("date"),
                    "company_name": r_b.get("company_name"),
                    "rating": r_b.get("rating"),
                },
            })

    return pairs


def get_curated_comparative_pairs(reports: list[dict[str, Any]], limit: int = 12, query: str | None = None) -> list[dict[str, Any]]:
    """
    从研报库中提取针对同一核心标的（如英伟达、苹果、微软、特斯拉、美联储等）的两家不同顶级投行研报对，
    专供多篇宏观对比精读模式（Comparative Reading）使用。若指定 query，则动态挖掘。
    """
    if query and query.strip():
        return find_comparative_pairs_for_query(reports, query_str=query.strip(), limit=limit)

    target_configs = [
        {"name": "英伟达 (NVIDIA)", "keys": ["英伟达", "NVDA", "Nvidia"], "theme": "AI 算力与终端生态预期差"},
        {"name": "苹果 (Apple)", "keys": ["苹果", "AAPL", "Apple"], "theme": "端侧智能与生态变现预期差"},
        {"name": "微软 (Microsoft)", "keys": ["微软", "MSFT", "Microsoft"], "theme": "云资本开支与算力产能瓶颈"},
        {"name": "特斯拉 (Tesla)", "keys": ["特斯拉", "TSLA", "Tesla"], "theme": "交付预期与自动驾驶商业化"},
        {"name": "台积电 (TSMC)", "keys": ["台积电", "TSM", "TSMC"], "theme": "先进制程稼动率与产能扩张"},
        {"name": "谷歌 (Alphabet/Google)", "keys": ["谷歌", "GOOGL", "GOOG", "Alphabet"], "theme": "搜索护城河与大模型变现"},
        {"name": "亚马逊 (Amazon)", "keys": ["亚马逊", "AMZN", "Amazon"], "theme": "AWS 增速与零售利润率复苏"},
        {"name": "美联储与宏观降息", "keys": ["美联储", "降息", "Fed", "Rates", "FOMC", "Inflation"], "theme": "宏观利率路径与中性利率分歧"},
        {"name": "腾讯控股 (Tencent)", "keys": ["腾讯", "00700", "Tencent"], "theme": "游戏复苏与海外出海动能"},
        {"name": "阿里巴巴 (Alibaba)", "keys": ["阿里巴巴", "BABA", "Alibaba"], "theme": "淘天市场份额与云业务重估"},
    ]

    tier1_brokers = ["高盛", "摩根士丹利", "摩根大通", "瑞银", "花旗", "伯恩斯坦", "汇丰", "野村"]

    pairs: list[dict[str, Any]] = []

    for cfg in target_configs:
        if len(pairs) >= limit:
            break

        keys = [k.lower() for k in cfg["keys"]]
        matched = []
        for r in reports:
            comp = (r.get("company_name", "") or "").lower()
            code = (r.get("stock_code", "") or "").lower()
            topic = (r.get("topic", "") or "").lower()
            b = r.get("broker", "")
            if b in tier1_brokers and any(k in comp or k in code or k in topic for k in keys):
                matched.append(r)

        by_broker: dict[str, dict[str, Any]] = {}
        for m in matched:
            b = m.get("broker", "")
            if b not in by_broker:
                by_broker[b] = m

        if len(by_broker) >= 2:
            brokers = list(by_broker.keys())
            r_a = by_broker[brokers[0]]
            r_b = by_broker[brokers[1]]
            pairs.append({
                "pair_id": f"pair_{len(pairs)+1}",
                "target": cfg["name"],
                "theme": cfg["theme"],
                "report_a": {
                    "filename": r_a.get("filename"),
                    "broker": r_a.get("broker"),
                    "topic": r_a.get("topic"),
                    "date": r_a.get("date"),
                    "company_name": r_a.get("company_name"),
                    "rating": r_a.get("rating"),
                },
                "report_b": {
                    "filename": r_b.get("filename"),
                    "broker": r_b.get("broker"),
                    "topic": r_b.get("topic"),
                    "date": r_b.get("date"),
                    "company_name": r_b.get("company_name"),
                    "rating": r_b.get("rating"),
                },
            })

    return pairs
