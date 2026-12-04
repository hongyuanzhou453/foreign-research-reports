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


def _norm_study_stem(filename: str) -> str:
    return re.sub(r"-[0-9a-f]{8,12}\.pdf$", ".pdf", filename or "", flags=re.I)


def _clean_study_topic(topic: str) -> str:
    t = (topic or "").strip()
    t = re.sub(r"[-_]?(?:20\d{2}|2\d)\d{4}(?:-[0-9a-f]{8,12})?$", "", t, flags=re.I)
    t = re.sub(r"[-_]?20\d{2}(?:0000|0[1-9]|1[0-2])$", "", t)
    return t.strip(" -_：:") or topic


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

    tier1_brokers = {"高盛", "摩根士丹利", "摩根大通", "瑞银", "花旗", "伯恩斯坦", "汇丰", "野村", "美银", "巴克莱"}

    mega_caps = {
        "NVDA", "AAPL", "MSFT", "GOOGL", "AMZN", "META", "TSLA", "TSM", "BABA", "Tencent", "ASML",
        "英伟达", "苹果", "微软", "谷歌", "亚马逊", "特斯拉", "台积电", "腾讯", "阿里巴巴", "拼多多", "网易", "阿斯麦",
    }

    seen_files: set[str] = set()

    for r in reports:
        fn = r.get("filename", "")
        norm_fn = _norm_study_stem(fn)
        if not fn or norm_fn in seen_files:
            continue

        broker = r.get("broker", "")
        l1 = r.get("industry_l1", "")
        topic = _clean_study_topic(r.get("topic", ""))
        comp = r.get("company_name", "")
        code = r.get("stock_code", "")

        is_tier1 = broker in tier1_brokers
        if not is_tier1 and broker not in ("TD Cowen", "Jefferies", "Cantor Fitzgerald", "杰富瑞"):
            continue

        item = dict(r)
        item["topic"] = topic

        # 1. 宏观与策略
        if len(categories["macro"]) < limit_per_cat:
            if l1 in ("宏观与策略", "宏观策略") or any(w in topic for w in ("Macro", "Strategy", "Outlook", "Top of Mind", "Global", "Rates", "Inflation", "宏观", "策略", "美联储", "利率")):
                categories["macro"].append(item)
                seen_files.add(norm_fn)
                continue

        # 2. 跨国巨头深度覆盖
        if len(categories["mega_cap"]) < limit_per_cat:
            if any(m.lower() in (comp + " " + code + " " + topic).lower() for m in mega_caps):
                categories["mega_cap"].append(item)
                seen_files.add(norm_fn)
                continue

        # 3. 前沿科技与半导体
        if len(categories["tech"]) < limit_per_cat:
            if l1 in ("人工智能与数字经济", "科技与互联网", "半导体") or any(w in topic for w in ("AI", "Semiconductor", "GPU", "Cloud", "Software", "算力", "芯片", "大模型", "半导体")):
                categories["tech"].append(item)
                seen_files.add(norm_fn)
                continue

        # 4. 消费与全球化出海
        if len(categories["consumer_global"]) < limit_per_cat:
            if l1 in ("消费", "汽车与出行", "医疗健康", "消费与零售", "医药生物") or any(w in topic for w in ("Export", "Global", "Consumer", "EV", "出海", "全球")):
                categories["consumer_global"].append(item)
                seen_files.add(norm_fn)
                continue

    return categories


def _pick_best_broker_pair(by_broker: dict[str, dict[str, Any]], tier1_brokers: list[str]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """优先挑选存在评级分歧（如买入 vs 卖出/中性）的两家顶级投行研报配对。"""
    if len(by_broker) < 2:
        return None
    sorted_brokers = sorted(
        by_broker.keys(),
        key=lambda brk: (
            0 if any(tb in brk for tb in tier1_brokers) else 1,
            0 if by_broker[brk].get("rating") else 1,
        ),
    )
    first_b = sorted_brokers[0]
    r_a = by_broker[first_b]
    rate_a = r_a.get("rating", "")

    # 优先寻找评级不同的另一家投行以凸显观点碰撞
    for cand_b in sorted_brokers[1:]:
        r_cand = by_broker[cand_b]
        rate_b = r_cand.get("rating", "")
        if rate_a and rate_b and rate_a != rate_b:
            return r_a, r_cand

    return r_a, by_broker[sorted_brokers[1]]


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
            entity_key = r.get("company_name") or r.get("stock_code") or r.get("industry_l2") or r.get("industry_l1") or "精选专题"
            matched_by_entity.setdefault(entity_key, []).append(r)

    pairs: list[dict[str, Any]] = []

    # 2. 遍历每个实体分组，寻找两家不同投行的研报配对
    for entity, rep_list in sorted(matched_by_entity.items(), key=lambda x: -len(x[1])):
        if len(pairs) >= limit:
            break

        by_broker: dict[str, dict[str, Any]] = {}
        for r in rep_list:
            b = r.get("broker", "其他机构")
            if not b or b == "未知券商":
                continue
            if b not in by_broker:
                by_broker[b] = r
            else:
                prev = by_broker[b]
                if not prev.get("rating") and r.get("rating"):
                    by_broker[b] = r

        picked = _pick_best_broker_pair(by_broker, tier1_brokers)
        if picked:
            r_a, r_b = picked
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
                    "topic": _clean_study_topic(r_a.get("topic", "")),
                    "date": r_a.get("date"),
                    "company_name": r_a.get("company_name"),
                    "rating": r_a.get("rating"),
                },
                "report_b": {
                    "filename": r_b.get("filename"),
                    "broker": r_b.get("broker"),
                    "topic": _clean_study_topic(r_b.get("topic", "")),
                    "date": r_b.get("date"),
                    "company_name": r_b.get("company_name"),
                    "rating": r_b.get("rating"),
                },
            })

    return pairs


def get_curated_comparative_pairs(reports: list[dict[str, Any]], limit: int = 16, query: str | None = None) -> list[dict[str, Any]]:
    """
    从研报库中提取针对同一核心标的（如英伟达、苹果、微软、特斯拉、泡泡玛特、拼多多、美联储等）的两家不同顶级投行研报对，
    专供多篇宏观对比精读模式（Comparative Reading）使用。若指定 query，则动态挖掘。
    """
    if query and query.strip():
        return find_comparative_pairs_for_query(reports, query_str=query.strip(), limit=limit)

    target_configs = [
        {"name": "英伟达 (NVIDIA)", "keys": ["英伟达", "NVDA", "Nvidia"], "theme": "AI 算力资本开支可持续性与 Blackwell 放量节奏"},
        {"name": "泡泡玛特 (Pop Mart)", "keys": ["泡泡玛特", "9992", "Pop Mart"], "theme": "海外开店指数级爆发 vs 国内客单价与费用率抬升分歧"},
        {"name": "拼多多 (PDD Holdings)", "keys": ["拼多多", "PDD", "Temu"], "theme": "主动牺牲短期利润扶持生态 vs 跨境关税合规博弈"},
        {"name": "特斯拉 (Tesla)", "keys": ["特斯拉", "TSLA", "Tesla"], "theme": "物理世界 AI / Robotaxi 估值溢价 vs 汽车毛利率承压"},
        {"name": "苹果 (Apple)", "keys": ["苹果", "AAPL", "Apple"], "theme": "端侧 Apple Intelligence 换机弹性与服务变现预期差"},
        {"name": "台积电 (TSMC)", "keys": ["台积电", "TSM", "TSMC"], "theme": "CoWoS 先进封装扩产与 N2 制程定价权"},
        {"name": "微软 (Microsoft)", "keys": ["微软", "MSFT", "Microsoft"], "theme": "Azure 云资本开支 ROI 与 Copilot 商业化兑现"},
        {"name": "宁德时代 (CATL)", "keys": ["宁德时代", "300750", "CATL"], "theme": "全球储能大爆发与动力电池单位盈利底线博弈"},
        {"name": "阿斯麦 (ASML)", "keys": ["ASML", "阿斯麦"], "theme": "中国区设备拉货正常化 vs 2026 年 EUV 订单能见度"},
        {"name": "美团 (Meituan)", "keys": ["美团", "3690", "Meituan"], "theme": "到店竞争格局企稳修复与海外 Keeta 扩张投入"},
        {"name": "小米集团 (Xiaomi)", "keys": ["小米", "1810", "Xiaomi"], "theme": "智能电动车 SU7 毛利率爬坡与手机存储涨价对冲"},
        {"name": "理想汽车 (Li Auto)", "keys": ["理想汽车", "2015", "LI.US", "Li Auto"], "theme": "增程红利竞争加剧向纯电/端到端智驾转型阵痛"},
        {"name": "药明康德 (WuXi AppTec)", "keys": ["药明康德", "2359", "603259", "WuXi"], "theme": "全球多肽 GLP-1 产能高景气 vs 地缘法案扰动折价"},
        {"name": "华虹半导体 (Hua Hong)", "keys": ["华虹", "1347", "Hua Hong"], "theme": "特色工艺晶圆代工稼动率满载与 12 英寸折旧爬坡矛盾"},
        {"name": "谷歌 (Alphabet/Google)", "keys": ["谷歌", "GOOGL", "GOOG", "Alphabet"], "theme": "AI 搜索护城河防御与云利润率扩张"},
        {"name": "美联储与全球利率路径", "keys": ["美联储", "降息", "Fed", "Rates", "FOMC", "Inflation"], "theme": "美国通胀粘性、关税冲击与中性利率终点分歧"},
    ]

    tier1_brokers = ["高盛", "摩根士丹利", "摩根大通", "瑞银", "花旗", "伯恩斯坦", "汇丰", "野村", "美银", "巴克莱"]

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
            elif not by_broker[b].get("rating") and m.get("rating"):
                by_broker[b] = m

        picked = _pick_best_broker_pair(by_broker, tier1_brokers)
        if picked:
            r_a, r_b = picked
            pairs.append({
                "pair_id": f"pair_{len(pairs)+1}",
                "target": cfg["name"],
                "theme": cfg["theme"],
                "report_a": {
                    "filename": r_a.get("filename"),
                    "broker": r_a.get("broker"),
                    "topic": _clean_study_topic(r_a.get("topic", "")),
                    "date": r_a.get("date"),
                    "company_name": r_a.get("company_name"),
                    "rating": r_a.get("rating"),
                },
                "report_b": {
                    "filename": r_b.get("filename"),
                    "broker": r_b.get("broker"),
                    "topic": _clean_study_topic(r_b.get("topic", "")),
                    "date": r_b.get("date"),
                    "company_name": r_b.get("company_name"),
                    "rating": r_b.get("rating"),
                },
            })

    return pairs

