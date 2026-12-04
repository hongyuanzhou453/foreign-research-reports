#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ext_kit — 新研报抽取（评级与目标价 + 短摘要）的出题、核对、汇总工具（G-023）

只读 v2（immutable=1）。所有产出写在 rag_data/extract_202611/ 下的新文件里。
口径与 7 月的抽取相同：摘要读正文头 10,000 + 尾 2,000 字符，格式是四段式；评级字段与 T3 相同，证据必须是原文逐字。

  plan                 排计划（哪些研报、分成多少批、几片）
  next --shard K       给出第 K 片的下一批：生成阅读材料和空答卷，打印路径
  check --batch BXXXX  核对一批答卷；全部合格才记为完成
  status               进度
  merge                全部做完后汇总成与 7 月相同格式的成果文件
"""
import argparse
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import v2db  # noqa: E402

TOOL = "ext_kit/1.0"
LIB = Path(os.environ.get("EXT_LIB_ROOT") or HERE.parent)
EXT = Path(os.environ.get("EXT_DIR") or (LIB / "rag_data" / "extract_202611"))
V2DIR = Path(os.environ.get("V2DB_DIR") or (LIB / "rag_data" / "v2"))
TEST = os.environ.get("EXT_TEST", "") == "1"
FIRST_NEW_ID = int(os.environ.get("EXT_FIRST_NEW_ID", "26070")) if TEST else 26070
HEAD, TAIL, MIN_TEXT = 10000, 2000, 200
BATCH_SIZE = int(os.environ.get("EXT_BATCH_SIZE", "8")) if TEST else 8   # 只有联调时可以改
ACTIONS = ("upgrade", "downgrade", "maintain", "initiate", "unknown")
HEADERS = ("## 核心观点", "## 关键信息", "## 主要论述", "## 风险提示")
FIELDS = ("目标公司", "行业/板块", "评级", "目标价")
RATING_KEYS = ("ticker", "rating_current", "rating_prior", "rating_action", "target_price", "bull_target", "bear_target",
               "horizon_months", "analysts", "key_thesis", "evidence_quotes")
EXPECT = {"total": 7906, "n_rating": 3536}   # 11-13 用已发布的 v2 算出；正式运行时对不上就不开始
RE_REPORT = re.compile(r"^===== 研报 (\d+) =====\s*$")
RE_SECTION = re.compile(r"^----- (摘要|评级|存疑) -----\s*$")
WS = re.compile(r"[\s　]+")
CJK = re.compile(r"[㐀-鿿]")
NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")

SKELETON_SUMMARY = "## 核心观点\n\n## 关键信息\n- **目标公司**: \n- **行业/板块**: \n- **评级**: \n- **目标价**: \n\n## 主要论述\n\n## 风险提示\n"
SKELETON_RATING = json.dumps({"ticker": None, "rating_current": None, "rating_prior": None, "rating_action": "unknown",
                              "target_price": {"value": None, "currency": None, "prior_value": None}, "bull_target": None,
                              "bear_target": None, "horizon_months": None, "analysts": [], "key_thesis": "", "evidence_quotes": []},
                             ensure_ascii=False, indent=2)


def say(msg: str) -> None:
    try:
        print(msg, flush=True)
    except BrokenPipeError:
        pass


def die(msg: str, code: int = 1) -> None:
    print(f"\n✖ {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def rel(p: Path) -> str:
    try:
        return str(p.relative_to(LIB))
    except ValueError:
        return str(p)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_jsonl(path: Path) -> list:
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                out.append(json.loads(line))
    return out


def build_slice(full_text: str) -> str:
    """与 7 月 t5_summarize.py 的切片相同：头 10,000 + 尾 2,000，中间截断处有标注。"""
    if len(full_text) <= HEAD + TAIL:
        return full_text
    return full_text[:HEAD] + "\n\n[... 中间部分已截断 ...]\n\n" + full_text[-TAIL:]


def load_plan() -> tuple:
    if not (EXT / "plan.json").exists():
        die("还没有计划；先运行 plan")
    plan = json.loads((EXT / "plan.json").read_text(encoding="utf-8"))
    man = json.loads((V2DIR / "MANIFEST.json").read_text(encoding="utf-8"))
    if man["published_at"] != plan["v2_published_at"]:
        die("v2 在排计划之后重新发布过，研报编号或正文可能变了。停下，把这句话交给 Claude。", 2)
    return plan, read_jsonl(EXT / "plan.jsonl")


def cmd_plan(args) -> None:
    if (EXT / "plan.json").exists():
        p = json.loads((EXT / "plan.json").read_text(encoding="utf-8"))
        say(f"✓ 计划已存在（{p['total']:,} 篇、{p['batches']} 批、{p['shards']} 片，{p['created_at']}）。不重排。下一步：next --shard 1（各片分别开会话）")
        return
    shards = int(args.shards)
    db = v2db.V2(V2DIR)
    cols = ("id", "uid", "rel", "filename", "broker", "date", "stock_code", "company_name", "lang", "text_chars")
    items, short = [], 0
    for r in db.meta.execute(f"SELECT {', '.join(cols)} FROM reports WHERE id >= ? AND text_id = id ORDER BY id", (FIRST_NEW_ID,)):
        d = dict(zip(cols, r))
        if (d["text_chars"] or 0) < MIN_TEXT:
            short += 1
            continue
        d["tasks"] = ["summary"] + (["rating"] if (d["stock_code"] or "").strip() else [])
        items.append(d)
    items.sort(key=lambda d: (d["date"] or "", d["id"]), reverse=True)   # 日期新的先做
    for i, d in enumerate(items):
        b = i // BATCH_SIZE
        d["batch"], d["shard"] = f"B{b + 1:04d}", b % shards + 1
    n_rating = sum(1 for d in items if "rating" in d["tasks"])
    if not TEST and {"total": len(items), "n_rating": n_rating} != EXPECT:
        die(f"算出 {len(items)} 篇（评级 {n_rating} 篇），与出卡时的 {EXPECT} 不一致。停下，把这句话交给 Claude。", 2)
    n_batches = (len(items) + BATCH_SIZE - 1) // BATCH_SIZE
    per = Counter(d["shard"] for d in items if d["batch"] != "")
    per_b = Counter()
    for b in range(n_batches):
        per_b[b % shards + 1] += 1
    write_text(EXT / "plan.jsonl", "".join(json.dumps(d, ensure_ascii=False) + "\n" for d in items))
    plan = {"tool": TOOL, "created_at": now_iso(), "v2_published_at": db.manifest["published_at"], "total": len(items), "n_rating": n_rating,
            "skipped_short": short, "batches": n_batches, "batch_size": BATCH_SIZE, "shards": shards,
            "batches_per_shard": {str(k): per_b[k] for k in sorted(per_b)}, "reports_per_shard": {str(k): per[k] for k in sorted(per)},
            "head_chars": HEAD, "tail_chars": TAIL}
    write_text(EXT / "plan.json", json.dumps(plan, ensure_ascii=False, indent=1))
    say(f"✓ 计划：{len(items):,} 篇（都做摘要，其中 {n_rating:,} 篇另做评级与目标价；正文不足 {MIN_TEXT} 字符的 {short} 篇不做），"
        f"每批 {BATCH_SIZE} 篇共 {n_batches} 批，分 {shards} 片：" + "、".join(f"第 {k} 片 {per_b[k]} 批" for k in sorted(per_b))
        + "。日期新的排在前面。下一步：各片分别开会话，运行 next --shard K")


def batch_items(items: list, batch: str) -> list:
    part = [d for d in items if d["batch"] == batch]
    if not part:
        die(f"没有这个批次：{batch}")
    return part


def pack_and_skeleton(db, part: list, batch: str) -> tuple:
    pack, ans = EXT / "packs" / f"{batch}.md", EXT / "answers" / f"{batch}.txt"
    if not pack.exists():
        out = [f"# 批次 {batch}（{len(part)} 篇）的阅读材料 · 含研报原文，只在本机读，不要外传、不要贴进回报\n"]
        for d in part:
            sl = build_slice(db.text(d["id"]))
            out.append(f"\n===== 研报 {d['id']} =====\n券商: {d['broker'] or '未知'}\n日期: {d['date'] or '未知'}\n文件名: {d['filename']}\n"
                       f"公司: {d['company_name'] or '（无）'}\n股票代码: {d['stock_code'] or '（无）'}\n"
                       f"要做: {'摘要 + 评级' if 'rating' in d['tasks'] else '摘要（这篇不做评级）'}\n"
                       f"----- 正文片段开始（{len(sl):,} 字符，可能截断）-----\n{sl}\n----- 正文片段结束 -----\n")
        write_text(pack, "".join(out))
    if not ans.exists():
        out = [f"# 批次 {batch} 的答卷。只填“摘要”“评级”“存疑”三段里的内容；带 ===== 和 ----- 的行不要改、不要删。\n"]
        for d in part:
            out.append(f"\n===== 研报 {d['id']} =====\n----- 摘要 -----\n{SKELETON_SUMMARY}")
            if "rating" in d["tasks"]:
                out.append(f"----- 评级 -----\n{SKELETON_RATING}\n")
            out.append("----- 存疑 -----\n\n")
        write_text(ans, "".join(out))
    return pack, ans


def cmd_next(args) -> None:
    plan, items = load_plan()
    k = int(args.shard)
    batches = sorted({d["batch"] for d in items if d["shard"] == k})
    if not batches:
        die(f"没有第 {k} 片。共 {plan['shards']} 片。")
    done = [b for b in batches if (EXT / "checked" / f"{b}.jsonl").exists()]
    todo = [b for b in batches if b not in done]
    if not todo:
        say(f"✓ 第 {k} 片的 {len(batches)} 批全部完成。下一步：按卡回报。")
        return
    b = todo[0]
    part = batch_items(items, b)
    pack, ans = pack_and_skeleton(v2db.V2(V2DIR), part, b)
    say(f"第 {k} 片：已完成 {len(done)}/{len(batches)} 批。现在做 {b}（{len(part)} 篇，其中 {sum(1 for d in part if 'rating' in d['tasks'])} 篇要做评级）\n"
        f"  读：{rel(pack)}\n  填：{rel(ans)}\n  填完运行：ext_kit.py check --batch {b}")


def parse_answers(path: Path) -> dict:
    out, rid, sec = {}, None, None
    for line in path.read_text(encoding="utf-8").split("\n"):
        m = RE_REPORT.match(line)
        if m:
            rid, sec = int(m.group(1)), None
            if rid in out:
                die(f"答卷里研报 {rid} 出现了两次。")
            out[rid] = {}
            continue
        m = RE_SECTION.match(line)
        if m and rid is not None:
            sec = m.group(1)
            out[rid][sec] = []
            continue
        if rid is not None and sec is not None:
            out[rid][sec].append(line)
    return {r: {k: "\n".join(v).strip() for k, v in secs.items()} for r, secs in out.items()}


PUNCT = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "‑": "-", "\u00a0": " "})


def norm(s: str) -> str:
    """比对用：折叠空白（PDF 的换行、制表符 vs 模型写的空格），弯引号、长短横线统一成直的。"""
    return WS.sub(" ", s.translate(PUNCT)).strip()


def num_in_text(v, text_nc: str) -> bool:
    """数字 v 是否出现在原文片段里（原文已去掉千分位逗号）。12 能配上 12、12.0、12.00，但配不上 12.5 或 312。"""
    f = float(v)
    s = str(int(f)) if f == int(f) else repr(round(f, 6)).rstrip("0").rstrip(".")
    pat = r"(?<![\d.])" + re.escape(s) + (r"(?:\.0+)?" if "." not in s else r"0*") + r"(?![\d])(?!\.\d)"
    return re.search(pat, text_nc) is not None


def check_summary(s: str, sl_nc: str) -> tuple:
    errs = []
    for h in HEADERS:
        if h not in s:
            errs.append(f"摘要缺少“{h}”这一段的标题")
    if errs:
        return errs, {}
    pos = [s.index(h) for h in HEADERS]
    if pos != sorted(pos):
        errs.append("摘要四段的顺序不对")
    seg = {h: s[pos[i] + len(h):(pos[i + 1] if i + 1 < len(HEADERS) else len(s))].strip() for i, h in enumerate(HEADERS)}
    if len(seg[HEADERS[0]]) < 20:
        errs.append("“核心观点”没写或太短")
    for fld in FIELDS:
        m = re.search(r"\*\*" + re.escape(fld) + r"\*\*\s*[:：]\s*(.*)", seg[HEADERS[1]])
        if not m or not m.group(1).strip():
            errs.append(f"“关键信息”里“{fld}”没填（没有就写“未提及”）")
    points = [ln for ln in seg[HEADERS[2]].split("\n") if ln.strip()]
    if len(points) < 3:
        errs.append("“主要论述”不足 3 条（每条一行）")
    if not seg[HEADERS[3]]:
        errs.append("“风险提示”是空的（原文没提就写“原文片段未提及”）")
    if "（1-3句话" in s or "（列出3-5个" in s:
        errs.append("摘要里还留着格式说明的原话")
    if not 150 <= len(s) <= 2200:
        errs.append(f"摘要长度 {len(s)} 字符，应在 150–2200 之间（一般 600–1000；原文很短的可以短）")
    letters = [c for c in s if c.isalpha()]
    if letters and sum(1 for c in letters if CJK.match(c)) / len(letters) < 0.3:
        errs.append("摘要要用中文写")
    nums = [x.replace(",", "") for x in NUM.findall(s)]
    nums = [x for x in nums if len(x.replace(".", "")) >= 2]
    miss = [x for x in nums if x not in sl_nc]
    if len(nums) >= 4 and len(miss) > len(nums) / 2:
        errs.append(f"摘要里的数字多数在原文片段里找不到（{len(miss)}/{len(nums)}，例：{'、'.join(miss[:4])}）。数字照原文写，不要换算、不要编")
    in_slice = sum(1 for x in NUM.findall(sl_nc) if len(x.replace(".", "")) >= 2)
    if in_slice >= 10 and len(nums) - len(miss) < 2:
        errs.append("摘要里至少要保留原文片段里的 2 个关键数字（照原文的写法）")
    return errs, {"n_numbers": len(nums), "n_numbers_missing": len(miss), "core": norm(seg[HEADERS[0]])}


def check_rating(raw: str, sl: str, sl_norm: str, sl_nc: str, stock_code: str) -> tuple:
    errs = []
    try:
        obj = json.loads(raw)
    except ValueError as e:
        return [f"评级这一段不是合法的 JSON（{str(e)[:60]}）"], None, {}
    if not isinstance(obj, dict) or set(obj) != set(RATING_KEYS):
        return ["评级这一段的字段被改过：要保留原来的 11 个字段，不增不减"], None, {}
    tp = obj["target_price"]
    if not isinstance(tp, dict) or set(tp) != {"value", "currency", "prior_value"}:
        return ["target_price 要保留 value、currency、prior_value 三个字段"], None, {}
    if obj["rating_action"] not in ACTIONS:
        errs.append(f"rating_action 只能是 {' / '.join(ACTIONS)}")

    def isnum(x):
        return isinstance(x, (int, float)) and not isinstance(x, bool)
    for name, v in (("target_price.value", tp["value"]), ("target_price.prior_value", tp["prior_value"]),
                    ("bull_target", obj["bull_target"]), ("bear_target", obj["bear_target"])):
        if v is None:
            continue
        if not isnum(v):
            errs.append(f"{name} 要写成数字（不带引号、不带货币符号），没有就写 null")
        elif not num_in_text(v, sl_nc):
            errs.append(f"{name} = {v} 在原文片段里找不到这个数")
    if tp["currency"] is not None and not (isinstance(tp["currency"], str) and re.fullmatch(r"[A-Z]{3}", tp["currency"])):
        errs.append("currency 要写三个大写字母（如 USD、HKD、CNY、JPY、EUR），没有就写 null")
    if obj["horizon_months"] is not None and not (isinstance(obj["horizon_months"], int) and not isinstance(obj["horizon_months"], bool)):
        errs.append("horizon_months 要写整数月数，没有就写 null")
    for name in ("ticker", "rating_current", "rating_prior"):
        if obj[name] is not None and not (isinstance(obj[name], str) and obj[name].strip()):
            errs.append(f"{name} 要么是文字，要么是 null")
    for name in ("rating_current", "rating_prior"):
        if isinstance(obj[name], str) and obj[name].strip() and norm(obj[name]).lower() not in sl_norm.lower():
            errs.append(f"{name} “{obj[name]}” 不是原文片段里的用词（要照原文写）")
    if not (isinstance(obj["analysts"], list) and all(isinstance(a, str) for a in obj["analysts"])):
        errs.append("analysts 要写成名字的列表，没有就写 []")
    if not (isinstance(obj["key_thesis"], str) and 1 <= len(obj["key_thesis"].strip()) <= 200):
        errs.append("key_thesis 要写，且不超过 200 字")
    q = obj["evidence_quotes"]
    has = obj["rating_current"] is not None or tp["value"] is not None
    modes = []
    if not (isinstance(q, list) and all(isinstance(x, str) and x.strip() for x in q)) or len(q) > 6:
        errs.append("evidence_quotes 要写成原文句子的列表（最多 6 条）")
    else:
        if has and not q:
            errs.append("写了评级或目标价，就要在 evidence_quotes 里给出原文证据")
        for i, x in enumerate(q, 1):
            mode = "exact" if x in sl else ("normalized" if norm(x) and norm(x) in sl_norm else "none")
            modes.append(mode)
            if mode == "none":
                errs.append(f"evidence_quotes 第 {i} 条在原文片段里逐字找不到（要原样复制，不改写、不加省略号）")
    if errs:
        return errs, None, {}
    a = re.sub(r"[^A-Za-z0-9]", "", (obj["ticker"] or "").upper())
    a = re.sub(r"^0+(\d)", r"\1", a)
    full = re.sub(r"^0+(\d)", r"\1", re.sub(r"[^A-Za-z0-9]", "", (stock_code or "").upper()))
    base = re.sub(r"^0+(\d)", r"\1", re.sub(r"[^A-Za-z0-9]", "", (stock_code or "").split(".")[0].upper()))
    tm = bool(a) and bool(base) and (a in (full, base) or a.startswith(base) or base.startswith(a))
    val = {"json_ok": True, "evidence_ok": bool(q) and all(m != "none" for m in modes), "ticker_match": tm,
           "evidence_match_mode": ("none" if not modes else ("exact" if all(m == "exact" for m in modes) else "normalized")),
           "evidence_quote_modes": modes, "has_rating": obj["rating_current"] is not None, "has_target": tp["value"] is not None}
    return [], obj, val


def cmd_check(args) -> None:
    plan, items = load_plan()
    b = args.batch
    part = batch_items(items, b)
    ans = EXT / "answers" / f"{b}.txt"
    if not ans.exists():
        die(f"还没有答卷 {rel(ans)}；先运行 next --shard {part[0]['shard']}")
    got = parse_answers(ans)
    want = {d["id"] for d in part}
    if set(got) != want:
        die(f"答卷里的研报编号与这一批不一致：多了 {sorted(set(got) - want)}，少了 {sorted(want - set(got))}。带 ===== 的行不要改。")
    db = v2db.V2(V2DIR)
    recs, problems, n_unsure, cores, n_cannot = [], [], 0, {}, 0
    for d in part:
        sl = build_slice(db.text(d["id"]))
        sl_norm, sl_nc = norm(sl), sl.replace(",", "").replace("，", "")
        a = got[d["id"]]
        errs = []
        base = {"report_id": d["id"], "filename": d["filename"], "filepath": d["rel"], "broker": d["broker"], "date": d["date"],
                "stock_code": d["stock_code"], "company_name": d["company_name"], "model": args.by, "batch": b, "slice_chars": len(sl),
                "unsure": a.get("存疑", "")}
        n_unsure += bool(a.get("存疑", ""))
        if a.get("存疑", "").startswith("无法摘要"):   # 片段里没有可读的正文：放行，记下来，由 Claude 复核
            n_cannot += 1
            recs.append({"kind": "t5", "schema_version": "t5-v0.1g", **base, "text_length": d["text_chars"], "summary": a.get("摘要", ""),
                         "validation": {"summary_ok": False, "has_core_section": HEADERS[0] in a.get("摘要", ""), "finish_stop": True,
                                        "n_chars": len(a.get("摘要", "")), "skipped_short": False, "n_numbers": 0, "n_numbers_missing": 0,
                                        "cannot_summarize": True}})
        else:
            e, v = check_summary(a.get("摘要", ""), sl_nc)
            core = v.pop("core", "")
            if core and core in cores:
                e = e + [f"“核心观点”与研报 {cores[core]} 的一字不差；每篇要按自己的正文写"]
            elif core:
                cores[core] = d["id"]
            errs += e
            if not e:
                recs.append({"kind": "t5", "schema_version": "t5-v0.1g", **base, "text_length": d["text_chars"], "summary": a["摘要"],
                             "validation": {"summary_ok": True, "has_core_section": True, "finish_stop": True, "n_chars": len(a["摘要"]),
                                            "skipped_short": False, **v}})
        if "rating" in d["tasks"]:
            if "评级" not in a:
                errs.append("缺少“评级”这一段")
            else:
                e, obj, v = check_rating(a["评级"], sl, sl_norm, sl_nc, d["stock_code"])
                errs += e
                if not e:
                    recs.append({"kind": "t3", "schema_version": "t3-v0.2g", **base, "extraction": obj, "validation": v})
        for e in errs:
            problems.append(f"研报 {d['id']}：{e}")
    if n_cannot > 2:
        problems.append(f"这一批有 {n_cannot} 篇标了“无法摘要”，一批最多 2 篇。回去再读一遍正文片段：开头是表格、中间有正文段落的，照常写摘要")
    if problems:
        for p in problems:
            print(f"  ✖ {p}", file=sys.stderr)
        die(f"{b} 有 {len(problems)} 处不合格。照上面的提示改答卷里对应的地方，再运行一次 check --batch {b}。", 2)
    write_text(EXT / "checked" / f"{b}.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))
    t3 = [r for r in recs if r["kind"] == "t3"]
    say(f"✓ {b} 通过：摘要 {sum(1 for r in recs if r['kind'] == 't5')} 篇；评级 {len(t3)} 篇（有评级 {sum(1 for r in t3 if r['validation']['has_rating'])}、"
        f"有目标价 {sum(1 for r in t3 if r['validation']['has_target'])}）；存疑 {n_unsure} 篇。下一步：next --shard {part[0]['shard']}")


def progress(plan: dict, items: list) -> dict:
    out = {}
    for k in range(1, plan["shards"] + 1):
        bs = sorted({d["batch"] for d in items if d["shard"] == k})
        out[k] = (sum(1 for b in bs if (EXT / "checked" / f"{b}.jsonl").exists()), len(bs))
    return out


def cmd_status(args) -> None:
    say(f"{TOOL} · {EXT}")
    if not (EXT / "plan.json").exists():
        say("  还没有计划。下一步：plan")
        return
    plan, items = load_plan()
    pr = progress(plan, items)
    for k, (a, n) in pr.items():
        say(f"  第 {k} 片：{a}/{n} 批")
    done, total = sum(a for a, _ in pr.values()), sum(n for _, n in pr.values())
    say(f"  合计 {done}/{total} 批" + ("；全部完成。下一步：merge" if done == total else ""))


def cmd_merge(args) -> None:
    plan, items = load_plan()
    pr = progress(plan, items)
    done, total = sum(a for a, _ in pr.values()), sum(n for _, n in pr.values())
    if done < total and not args.partial:
        die(f"还有 {total - done} 批没做完（" + "、".join(f"第 {k} 片 {a}/{n}" for k, (a, n) in pr.items()) + "）。做完再汇总。")
    t3, t5 = [], []
    for p in sorted((EXT / "checked").glob("B*.jsonl")):
        for r in read_jsonl(p):
            (t3 if r.pop("kind") == "t3" else t5).append(r)
    ids5, ids3 = [r["report_id"] for r in t5], [r["report_id"] for r in t3]
    if len(set(ids5)) != len(ids5) or len(set(ids3)) != len(ids3):
        die("汇总时发现同一篇研报有两条记录。停下，把这句话交给 Claude。", 2)
    sfx = "_partial" if done < total else ""
    write_text(EXT / "products" / f"t3_new{sfx}.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in t3))
    write_text(EXT / "products" / f"t5_new{sfx}.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in t5))
    act = Counter(r["extraction"]["rating_action"] for r in t3)
    v = lambda key: sum(1 for r in t3 if r["validation"][key])  # noqa: E731
    unsure = sorted({r["report_id"] for r in t3 + t5 if r.get("unsure")})
    write_text(EXT / f"unsure{sfx}.txt", "".join(f"{i}\n" for i in unsure))
    n5 = sorted(r["validation"]["n_chars"] for r in t5) or [0]
    lines = ["# 新研报抽取 · 汇总", "", f"生成：{now_iso()} · {TOOL} · 只有数字，没有研报内容", "",
             f"- 批次：{done}/{total}", f"- 摘要：{len(t5):,} 篇（计划 {plan['total']:,}）；长度中位数 {n5[len(n5) // 2]} 字符",
             f"- 评级：{len(t3):,} 篇（计划 {plan['n_rating']:,}）；有评级 {v('has_rating'):,}、有目标价 {v('has_target'):,}、"
             f"证据逐字命中 {v('evidence_ok'):,}、代码与目录一致 {v('ticker_match'):,}",
             "- 评级动作：" + "、".join(f"{k} {n:,}" for k, n in act.most_common()),
             f"- 摘要里数字在原文片段里找不到的比例：{sum(r['validation']['n_numbers_missing'] for r in t5)} / {sum(r['validation']['n_numbers'] for r in t5)}",
             f"- 标了“存疑”的研报：{len(unsure)} 篇（编号在 unsure{sfx}.txt），其中“无法摘要” {sum(1 for r in t5 if r['validation'].get('cannot_summarize'))} 篇"]
    write_text(EXT / f"ext_report{sfx}.md", "\n".join(lines) + "\n")
    say(f"✓ 汇总完成：摘要 {len(t5):,} 篇、评级 {len(t3):,} 篇、存疑 {len(unsure)} 篇。产出：{rel(EXT / 'products')}/、"
        f"{rel(EXT / ('ext_report' + sfx + '.md'))}")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="ext_kit", description="新研报抽取：出题、核对、汇总（G-023）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--shards", default=4)
    p.set_defaults(fn=cmd_plan)
    p = sub.add_parser("next")
    p.add_argument("--shard", required=True)
    p.set_defaults(fn=cmd_next)
    p = sub.add_parser("check")
    p.add_argument("--batch", required=True)
    p.add_argument("--by", default="gemini", help="做这一批的模型名，记进成果里")
    p.set_defaults(fn=cmd_check)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    p = sub.add_parser("merge")
    p.add_argument("--partial", action="store_true", help="没做完也先汇总已完成的部分（文件名带 _partial）")
    p.set_defaults(fn=cmd_merge)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
