#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""外资研报库 · 增量入库工具 intake_batch.py（2026-11-03，Claude 编写）

把新放进 2025年/、2026年/ 的 PDF 补进研报库的各层派生数据。每一步都可以单独重跑，
分片之间互不写同一个文件，所以可以开几个会话同时跑。

  relocate   把放错层级的日期文件夹（如 2026年/10.15）并回 2026年/10月/（要确认码）
  plan       找出新研报（磁盘上有、元数据里没有），写清单并切成 N 片
  run        按片逐篇体检（sha256、页数、文字层、可读性）并生成速览摘要；可断点续跑
  spot       每片抽 5 篇渲染首页图，供人看图核对；spot-fill 记录看图结果
  check      机械核对一片的产出（逐行字段、抽样复算 sha256 与页数、看图记录是否填全）
  classify   跑 classify_reports.py 到暂存目录，与正式元数据逐行比对
  apply      比对通过后，备份并写入正式元数据（output/ 与 output/classified_with_summary/）
  links      重建「整理后/」符号链接（先 dry-run 再执行）并核对每篇新研报都有链接
  merge      把新速览摘要追加进 quick_summaries_supplement.jsonl，写本批目录与重复报告
  views      重建多维视图与热点公司视图
  smoke      用研报浏览器的数据中枢在进程内加载全库，核对新研报都查得到、都有摘要
  finalize   出入库报告；--append-handoff 追加一段到 HANDOFF.md
  status     看各步进度
  guard      核对受保护文件（reports.db 三件套、burn_t5.jsonl 等）没有被改动

退出码：0 通过；1 核对不通过；2 前置条件不满足或用法错误；3 受保护文件被改动；4 缺依赖。

测试时可用环境变量把写入位置引开：INTAKE_LIB_ROOT、INTAKE_OUT、INTAKE_OFFICIAL_OUTPUT、
INTAKE_SUPPLEMENT、INTAKE_CATALOGUE、INTAKE_HANDOFF。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
import warnings
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

TOOL = "intake_batch/1.1"
LIB_ROOT = Path(os.environ.get("INTAKE_LIB_ROOT") or Path(__file__).resolve().parent.parent)
OUT_ROOT = Path(os.environ.get("INTAKE_OUT") or (LIB_ROOT / "output" / "intake"))
OFFICIAL_OUTPUT = Path(os.environ.get("INTAKE_OFFICIAL_OUTPUT") or (LIB_ROOT / "output"))
SUPPLEMENT = Path(os.environ.get("INTAKE_SUPPLEMENT")
                  or (LIB_ROOT / "rag_data" / "t5_summaries" / "quick_summaries_supplement.jsonl"))
BURN_T5 = LIB_ROOT / "rag_data" / "t5_summaries" / "burn_t5.jsonl"
CATALOGUE_DIR = Path(os.environ.get("INTAKE_CATALOGUE") or (LIB_ROOT / "整理后"))
HANDOFF = Path(os.environ.get("INTAKE_HANDOFF") or (LIB_ROOT / "HANDOFF.md"))
YEARS = ("2025", "2026")

PROTECTED = [
    "rag_data/reports.db",
    "rag_data/reports.db-wal",
    "rag_data/reports.db-shm",
    "rag_data/t5_summaries/burn_t5.jsonl",
]
PARTIAL_EXT = (".qkdownloading", ".crdownload", ".part", ".download", ".partial", ".tmp")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp")
IGNORED_NAMES = {".DS_Store", "desktop.ini", "Thumbs.db"}
DAY_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})$")
YEAR_RE = re.compile(r"^(20\d\d)年$")
HASH_SUFFIX_RE = re.compile(r"-[0-9a-f]{8,16}$", re.I)
HASH_NOISE_RE = re.compile(r"-\d{6}-[0-9a-f]{8,16}")
EN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]+")
CJK_RE = re.compile(r"[一-鿿]")
TIERS = ("text", "thin", "image", "error")
META_KEYS = ("filepath", "filename", "broker", "broker_raw", "date", "topic", "company_name",
             "stock_code", "industry_l1", "industry_l2", "is_industry_report", "rating", "rating_action")
# 重跑分类时旧记录允许变化的字段：这些是 9-22 之后分类规则的已知修正（尾部哈希、宏观周报关键词、券商别名）
ALLOWED_OLD_FIELDS = {"date", "topic", "industry_l1", "industry_l2", "is_industry_report"}
SPOT_FIRST_PAGE = ("report_page", "blank_or_broken", "not_a_report")
SPOT_TITLE_MATCH = ("yes", "no", "unsure")
EXIT_OK, EXIT_FAIL, EXIT_PRECOND, EXIT_GUARD, EXIT_ENV = 0, 1, 2, 3, 4
PER_FILE_TIMEOUT = 90


class _Timeout(BaseException):
    """单篇超时。继承 BaseException，避免被 pypdf 内部的 except Exception 吞掉。"""


# ----------------------------------------------------------------------------- 小工具

def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def die(msg: str, code: int = EXIT_PRECOND) -> None:
    print(f"\n✖ {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def natural_key(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_jsonl(path: Path) -> list:
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def eof_ok(path: Path) -> bool:
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            f.seek(max(0, size - 2048))
            return b"%%EOF" in f.read()
    except OSError:
        return False


def to_rel(fp: str) -> str:
    """元数据里存的是本机绝对路径；统一换成相对研报库根目录的路径（从「20xx年/」起）。"""
    root = str(LIB_ROOT).rstrip("/") + "/"
    if fp.startswith(root):
        return fp[len(root):]
    m = re.search(r"(?:^|/)((?:20\d\d)年/.*)$", fp)
    return m.group(1) if m else fp


def folder_date(rel: str) -> str:
    parts = rel.split("/")
    y = YEAR_RE.match(parts[0]) if parts else None
    if not y or len(parts) < 2:
        return ""
    d = DAY_RE.match(parts[-2])
    if not d:
        return ""
    try:
        return date(int(y.group(1)), int(d.group(1)), int(d.group(2))).isoformat()
    except ValueError:
        return ""


def misplaced_folder(rel: str):
    parts = rel.split("/")
    if len(parts) >= 3 and YEAR_RE.match(parts[0]) and DAY_RE.match(parts[1]):
        return "/".join(parts[:2])
    return None


def strip_fp(meta: dict) -> dict:
    return {k: v for k, v in meta.items() if k != "filepath"}


def run_logged(cmd: list, log_path: Path, timeout: int = 3600) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    res = subprocess.run(cmd, cwd=str(LIB_ROOT), capture_output=True, text=True, timeout=timeout)
    with open(log_path, "w", encoding="utf-8") as f:
        f.write(f"$ {' '.join(cmd)}\n# at {now_iso()}  exit={res.returncode}  {time.time() - t0:.1f}s\n\n")
        f.write(res.stdout or "")
        if res.stderr:
            f.write("\n--- stderr ---\n" + res.stderr)
    tail = (res.stdout or "").strip().splitlines()[-3:]
    print(f"  · {Path(cmd[1]).name} {' '.join(cmd[2:])} → exit {res.returncode}（日志 {log_path.name}）")
    for line in tail:
        print(f"      {line}")
    return res.returncode


# ----------------------------------------------------------------------------- 批次与守护

def current_batch(args) -> str:
    if getattr(args, "batch", None):
        return args.batch
    p = OUT_ROOT / "CURRENT"
    if p.exists():
        return p.read_text(encoding="utf-8").strip()
    die("还没有批次：先运行 plan")
    return ""


def batch_dir(batch: str) -> Path:
    return OUT_ROOT / batch


def read_manifest(bdir: Path) -> list:
    p = bdir / "manifest.jsonl"
    if not p.exists():
        die(f"没有清单 {p}；先运行 plan")
    return read_jsonl(p)


def stat_sig(rel: str) -> dict:
    p = LIB_ROOT / rel
    try:
        st = p.stat()
        return {"exists": True, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    except FileNotFoundError:
        return {"exists": False}


def guard_targets(years_in_batch) -> list:
    targets = list(PROTECTED)
    for y in YEARS:
        if y not in years_in_batch:
            targets += [f"output/{y}_report_meta.jsonl",
                        f"output/classified_with_summary/{y}_report_meta.jsonl"]
    return targets


def guard_record(bdir: Path, years) -> dict:
    path = bdir / "guard_baseline.json"
    if path.exists():
        return read_json(path)
    base = {"recorded_at": now_iso(), "files": {rel: stat_sig(rel) for rel in guard_targets(years)}}
    write_json(path, base)
    return base


def guard_check(bdir: Path, where: str = "") -> None:
    path = bdir / "guard_baseline.json"
    if not path.exists():
        return
    base = read_json(path)
    bad = []
    for rel, sig in base["files"].items():
        cur = stat_sig(rel)
        if cur != sig:
            bad.append((rel, sig, cur))
    if bad:
        for rel, a, b in bad:
            print(f"  ✖ {rel}: 基线 {a} → 现在 {b}", file=sys.stderr)
        die(f"受保护文件被改动（{where}）。立即停止，不要再运行任何命令，把这段输出原样交给 Claude。", EXIT_GUARD)


def need_pypdf():
    try:
        import pypdf  # noqa: F401
    except Exception:
        die(f"当前解释器 {sys.executable} 没有 pypdf。请用 /opt/anaconda3/bin/python3 运行本工具；"
            "不要自行安装依赖，停下来告诉用户。", EXIT_ENV)
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    warnings.filterwarnings("ignore")
    import pypdf
    return pypdf


def import_lib_modules():
    if str(LIB_ROOT) not in sys.path:
        sys.path.insert(0, str(LIB_ROOT))
    import classify_reports as cr  # noqa: E402
    import build_quick_summaries_supplement as bqs  # noqa: E402
    return cr, bqs


# ----------------------------------------------------------------------------- 扫描

def scan_year(y: str):
    root = LIB_ROOT / f"{y}年"
    pdfs, others = [], []
    if not root.is_dir():
        return pdfs, others
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if not d.startswith(".")]
        for fn in fns:
            if fn.startswith("._"):
                continue
            rel = os.path.relpath(os.path.join(dp, fn), LIB_ROOT).replace(os.sep, "/")
            if fn.lower().endswith(".pdf"):
                pdfs.append(rel)
            else:
                others.append(rel)
    return pdfs, others


def load_meta_rels(y: str, base: Path = None) -> dict:
    p = (base or OFFICIAL_OUTPUT) / f"{y}_report_meta.jsonl"
    rows = {}
    if not p.exists():
        return rows
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                r = json.loads(line)
                rows[to_rel(r.get("filepath", ""))] = r
    return rows


def size_of(rel: str) -> int:
    try:
        return (LIB_ROOT / rel).stat().st_size
    except OSError:
        return -1


# ----------------------------------------------------------------------------- relocate

def plan_relocation() -> list:
    actions = []
    for y in YEARS:
        yroot = LIB_ROOT / f"{y}年"
        if not yroot.is_dir():
            continue
        for name in sorted(os.listdir(yroot), key=natural_key):
            if name.startswith("."):
                continue
            m = DAY_RE.match(name)
            src = yroot / name
            if not m or not src.is_dir():
                continue
            mdir = yroot / f"{int(m.group(1))}月"
            dst = mdir / name
            entries = sorted([e for e in os.listdir(src) if not e.startswith("._")], key=natural_key)
            pdfs = [e for e in entries if e.lower().endswith(".pdf")]
            if all(e in IGNORED_NAMES for e in entries):
                continue  # 归位后只剩 desktop.ini 之类的空壳文件夹，不再列出
            rel_src = f"{y}年/{name}"
            rel_dst = f"{y}年/{mdir.name}/{name}"
            if not dst.exists():
                actions.append({"kind": "move_dir", "src": rel_src, "dst": rel_dst, "pdfs": len(pdfs),
                                "entries": entries, "mkdir_month": not mdir.exists()})
            else:
                conflicts = [e for e in entries if (dst / e).exists() and e not in IGNORED_NAMES]
                keep = [e for e in entries if (dst / e).exists() and e in IGNORED_NAMES]
                actions.append({"kind": "merge", "src": rel_src, "dst": rel_dst, "pdfs": len(pdfs),
                                "entries": entries, "conflicts": conflicts, "keep_in_src": keep})
    return actions


def relocation_token(actions: list) -> str:
    canon = json.dumps([[a["kind"], a["src"], a["dst"], a["entries"]] for a in actions],
                       ensure_ascii=False, sort_keys=True)
    return "RELOC-" + hashlib.sha256(canon.encode("utf-8")).hexdigest()[:8].upper()


def cmd_relocate(args) -> None:
    actions = plan_relocation()
    if not actions:
        print("✓ 没有放错层级的日期文件夹，无需归位。")
        return
    token = relocation_token(actions)
    n_pdf = sum(a["pdfs"] for a in actions)
    conflicts = [a for a in actions if a.get("conflicts")]
    print(f"发现 {len(actions)} 个放错层级的日期文件夹，共 {n_pdf:,} 个 PDF：")
    for a in actions:
        extra = ""
        if a["kind"] == "merge":
            extra = f"（目标已存在，逐个文件并入；同名冲突 {len(a['conflicts'])}）"
            if a["keep_in_src"]:
                extra += f"；{', '.join(a['keep_in_src'])} 两边都有，留在原处"
        elif a["mkdir_month"]:
            extra = "（先新建月份文件夹）"
        print(f"  {a['kind']:8s} {a['src']:16s} → {a['dst']:20s} PDF {a['pdfs']:4d}{extra}")
    if conflicts:
        die(f"{len(conflicts)} 个文件夹有同名文件冲突，不能归位。把上面的清单交给用户决定。", EXIT_FAIL)
    if not args.apply:
        print(f"\n这是预演，没有移动任何文件。确认码：{token}")
        print("用户确认后执行：relocate --apply --confirm " + token)
        return
    if args.confirm != token:
        die(f"确认码不符（给的 {args.confirm}，当前清单 {token}）。清单可能变了：重新预演并请用户确认。")
    cur = OUT_ROOT / "CURRENT"
    if cur.exists():
        bdir = batch_dir(cur.read_text(encoding="utf-8").strip())
        if (bdir / "manifest.jsonl").exists() and not args.force:
            die("已有批次清单，归位会让清单里的路径失效。确认要归位，加 --force，之后必须 plan --force 重排。")

    before = {}
    for a in actions:
        for e in a["entries"]:
            if e.lower().endswith(".pdf"):
                before[f"{a['src']}/{e}"] = (f"{a['dst']}/{e}", size_of(f"{a['src']}/{e}"))
    totals_before = {y: len(scan_year(y)[0]) for y in YEARS}
    log = {"at": now_iso(), "token": token, "actions": [], "leftovers": {}}
    for a in actions:
        src, dst = LIB_ROOT / a["src"], LIB_ROOT / a["dst"]
        if a["kind"] == "move_dir":
            dst.parent.mkdir(exist_ok=True)
            os.rename(src, dst)
        else:
            for e in a["entries"]:
                if e in a["keep_in_src"]:
                    continue
                os.rename(src / e, dst / e)
            for e in sorted(os.listdir(src)):
                if e.startswith("._") and not (dst / e).exists():
                    try:
                        os.rename(src / e, dst / e)
                    except OSError:
                        pass
            left = sorted(os.listdir(src))
            if left:
                log["leftovers"][a["src"]] = left
            else:
                os.rmdir(src)
        log["actions"].append({k: a[k] for k in ("kind", "src", "dst", "pdfs")})
    missing = [old for old, (new, size) in before.items() if size_of(new) != size]
    totals_after = {y: len(scan_year(y)[0]) for y in YEARS}
    log.update(moved_pdfs=len(before), missing_after=missing, totals_before=totals_before, totals_after=totals_after)
    write_json(OUT_ROOT / f"relocation_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json", log)
    if missing or totals_before != totals_after:
        die(f"归位后核对不通过：{len(missing)} 个 PDF 不在新位置或大小不符；总数 {totals_before} → {totals_after}。"
            "停下来交给 Claude。", EXIT_FAIL)
    print(f"\n✓ 已归位 {len(actions)} 个文件夹、{len(before):,} 个 PDF；逐个核对新位置与大小一致；"
          f"PDF 总数不变 {totals_after}。")
    for k, v in log["leftovers"].items():
        print(f"  · {k} 里还剩 {', '.join(v)}（不影响入库；文件夹保留）")


# ----------------------------------------------------------------------------- plan

def cmd_plan(args) -> None:
    batch = args.batch or datetime.now().strftime("%Y-%m-%d")
    bdir = batch_dir(batch)
    if (bdir / "manifest.jsonl").exists() and not args.force:
        die(f"批次 {batch} 已有清单。确需重排加 --force（已跑的分片作废）。")
    new_rows, gone, anomalies = [], [], defaultdict(list)
    counts, years_with_new = {}, set()
    misplaced = Counter()
    old_names = Counter()
    for y in YEARS:
        pdfs, others = scan_year(y)
        meta = load_meta_rels(y)
        old_names.update(os.path.basename(k) for k in meta)
        disk = set(pdfs)
        new = sorted(disk - set(meta), key=natural_key)
        gone += sorted(set(meta) - disk)
        counts[y] = {"pdf_on_disk": len(pdfs), "meta_rows": len(meta), "new": len(new)}
        new_dirs = {os.path.dirname(p) for p in new}
        new_stems = {os.path.basename(p)[:-4] for p in new}
        for o in others:
            name = os.path.basename(o)
            low = name.lower()
            if name in IGNORED_NAMES:
                continue
            if low.endswith(PARTIAL_EXT):
                anomalies["partial_download"].append({"rel": o, "size": size_of(o)})
            elif os.path.dirname(o) in new_dirs:
                if low.endswith(IMAGE_EXT):
                    stem = re.sub(r"_\d{2}$", "", os.path.splitext(name)[0])
                    anomalies["image_file"].append({"rel": o, "pdf_exists": stem in new_stems})
                else:
                    anomalies["other_file"].append({"rel": o})
        for rel in new:
            mf = misplaced_folder(rel)
            if mf:
                misplaced[mf] += 1
            size = size_of(rel)
            new_rows.append({"rel": rel, "year": y, "size": size, "folder_date": folder_date(rel)})
            if size == 0:
                anomalies["zero_byte_pdf"].append({"rel": rel})
            elif 0 < size < 10_000:
                anomalies["tiny_pdf"].append({"rel": rel, "size": size})
            if not folder_date(rel):
                anomalies["no_folder_date"].append({"rel": rel})
        if new:
            years_with_new.add(y)
    name_count = Counter(os.path.basename(r["rel"]) for r in new_rows)
    for r in new_rows:
        fn = os.path.basename(r["rel"])
        if name_count[fn] > 1:
            anomalies["dup_name_in_batch"].append({"rel": r["rel"]})
        if old_names.get(fn):
            anomalies["name_in_library"].append({"rel": r["rel"]})

    if misplaced and not args.allow_misplaced:
        write_json(bdir / "plan_blocked.json", {"at": now_iso(), "misplaced": dict(misplaced)})
        die(f"{len(misplaced)} 个日期文件夹放错层级（共 {sum(misplaced.values())} 个 PDF），例如 "
            f"{', '.join(sorted(misplaced, key=natural_key)[:3])}。先运行 relocate（需用户确认）；"
            "用户不同意归位时，改用 plan --allow-misplaced。")

    n = max(1, int(args.shards))
    new_rows.sort(key=lambda r: (r["folder_date"] or "9999-99-99", natural_key(r["rel"])))
    per = len(new_rows) / n if new_rows else 1
    for i, r in enumerate(new_rows):
        r["seq"] = i + 1
        r["shard"] = min(n, int(i // per) + 1)
    shards = []
    for k in range(1, n + 1):
        rs = [r for r in new_rows if r["shard"] == k]
        dates = [r["folder_date"] for r in rs if r["folder_date"]]
        shards.append({"shard": k, "count": len(rs), "bytes": sum(max(0, r["size"]) for r in rs),
                       "from": min(dates) if dates else "", "to": max(dates) if dates else ""})

    bdir.mkdir(parents=True, exist_ok=True)
    tmp = bdir / "manifest.jsonl.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in new_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, bdir / "manifest.jsonl")
    plan = {
        "batch": batch, "at": now_iso(), "tool": TOOL, "lib_root": str(LIB_ROOT),
        "counts": counts, "new_total": len(new_rows), "years_with_new": sorted(years_with_new),
        "shards": shards, "misplaced_folders": dict(misplaced), "gone_from_disk": gone,
        "anomalies": {k: v for k, v in anomalies.items()},
        "by_folder": dict(sorted(Counter(os.path.dirname(r["rel"]) for r in new_rows).items(),
                                 key=lambda kv: natural_key(kv[0]))),
    }
    write_json(bdir / "plan.json", plan)
    write_text(bdir / "plan.md", render_plan_md(plan))
    guard_record(bdir, sorted(years_with_new))
    write_text(OUT_ROOT / "CURRENT", batch + "\n")
    print(render_plan_md(plan))
    print(f"✓ 清单 {bdir / 'manifest.jsonl'}；受保护文件基线已记录。")


def render_plan_md(plan: dict) -> str:
    L = [f"# 入库清单 · 批次 {plan['batch']}", "", f"生成：{plan['at']}（{plan['tool']}）", ""]
    for y, c in plan["counts"].items():
        L.append(f"- {y} 年：磁盘 PDF {c['pdf_on_disk']:,}，元数据 {c['meta_rows']:,}，新增 **{c['new']:,}**")
    L.append(f"- 本批新增合计 **{plan['new_total']:,}**；元数据里有、磁盘上没有：{len(plan['gone_from_disk'])}")
    L += ["", "## 分片", "", "| 片 | 篇数 | 大小 | 文件夹日期 |", "|---:|---:|---:|---|"]
    for s in plan["shards"]:
        L.append(f"| {s['shard']} | {s['count']:,} | {s['bytes'] / 1e9:.2f} GB | {s['from']} – {s['to']} |")
    L += ["", "## 需要注意", ""]
    labels = {
        "partial_download": "未下载完的文件（不是 PDF，不会入库；需要用户重新下载）",
        "image_file": "新文件夹里的图片文件（不入库）",
        "other_file": "新文件夹里的其他文件（不入库）",
        "zero_byte_pdf": "0 字节 PDF",
        "tiny_pdf": "小于 10 KB 的 PDF",
        "no_folder_date": "不在「M.D」日期文件夹里的新 PDF",
        "dup_name_in_batch": "本批内同名文件（merge 时按 sha256 判断是否完全相同）",
        "name_in_library": "与库内已有文件同名",
    }
    any_issue = False
    for key, label in labels.items():
        items = plan["anomalies"].get(key) or []
        if not items:
            continue
        any_issue = True
        L.append(f"- {label}：{len(items)}")
        for it in items[:8]:
            L.append(f"  - `{it['rel']}`" + (f"（{it['size']:,} 字节）" if "size" in it else ""))
        if len(items) > 8:
            L.append(f"  - ……另 {len(items) - 8} 个，见 plan.json")
    if plan["misplaced_folders"]:
        any_issue = True
        L.append(f"- 放错层级的日期文件夹（按用户决定未归位）：{len(plan['misplaced_folders'])}")
    if not any_issue:
        L.append("- 无")
    return "\n".join(L) + "\n"


# ----------------------------------------------------------------------------- run（按片）

def _alarm(seconds: int):
    def handler(signum, frame):
        raise _Timeout()
    old = signal.signal(signal.SIGALRM, handler)
    signal.alarm(seconds)
    return old


def _alarm_off(old) -> None:
    signal.alarm(0)
    signal.signal(signal.SIGALRM, old)


def probe_pdf(pypdf, abs_path: Path) -> dict:
    info = {"pdf_ok": False, "pdf_error": "", "encrypted": False, "pages": 0, "text_chars_p1_3": 0,
            "en_words_p1": 0, "en_words_p1_3": 0, "cjk_chars_p1_3": 0}
    old = _alarm(PER_FILE_TIMEOUT)
    try:
        reader = pypdf.PdfReader(str(abs_path), strict=False)
        if reader.is_encrypted:
            info["encrypted"] = True
            try:
                reader.decrypt("")
            except Exception:
                pass
        n = len(reader.pages)
        info["pages"] = n
        texts = []
        for i in range(min(3, n)):
            try:
                texts.append(reader.pages[i].extract_text() or "")
            except Exception:
                texts.append("")
        p1 = texts[0] if texts else ""
        allt = "\n".join(texts)
        info["text_chars_p1_3"] = len(re.sub(r"\s+", "", allt))
        info["en_words_p1"] = len(EN_WORD_RE.findall(p1))
        info["en_words_p1_3"] = len(EN_WORD_RE.findall(allt))
        info["cjk_chars_p1_3"] = len(CJK_RE.findall(allt))
        info["pdf_ok"] = n > 0
        if n == 0:
            info["pdf_error"] = "no_pages"
    except _Timeout:
        info["pdf_error"] = "timeout"
    except Exception as e:  # noqa: BLE001
        info["pdf_error"] = f"{type(e).__name__}: {str(e)[:120]}"
    finally:
        _alarm_off(old)
    return info


def tier_of(info: dict) -> str:
    if not info.get("pdf_ok"):
        return "error"
    en, cjk = info["en_words_p1_3"], info["cjk_chars_p1_3"]
    if en < 20 and cjk < 50:
        return "image"
    if en < 150 and cjk < 300:
        return "thin"
    return "text"


def lang_of(info: dict) -> str:
    en, cjk = info.get("en_words_p1_3", 0), info.get("cjk_chars_p1_3", 0)
    if en < 20 and cjk < 50:
        return "none"
    if cjk < 50:
        return "en"
    if en < 20:
        return "zh"
    return "mixed"


def _build_summary(bqs, meta: dict) -> dict:
    fn = meta.get("filename", "")
    stem = fn[:-4] if fn.lower().endswith(".pdf") else fn
    if HASH_SUFFIX_RE.search(stem):
        m2 = dict(meta)
        m2["filename"] = HASH_SUFFIX_RE.sub("", stem) + ".pdf"
        s = bqs.build_single_summary(m2)
        s["filename"] = fn
        return s
    return bqs.build_single_summary(dict(meta))


def quick_summary(bqs, meta: dict) -> dict:
    """沿用 build_quick_summaries_supplement.build_single_summary（与库里 8,489 条速览同一模板）。
    多做两件事：文件名带尾部哈希时先去掉再拼文本，避免「-261001-ae37d29f10b5」混进摘要；
    读 PDF 前 3 页超时或出错时，退回只用标题与元数据（标记 summary_fallback）。"""
    old = _alarm(PER_FILE_TIMEOUT)
    try:
        return _build_summary(bqs, meta)
    except (_Timeout, Exception):  # noqa: BLE001
        pass
    finally:
        _alarm_off(old)
    original = bqs.extract_pdf_context
    bqs.extract_pdf_context = lambda fp: ([], "")
    try:
        s = _build_summary(bqs, meta)
        s["summary_fallback"] = "title_only"
        return s
    finally:
        bqs.extract_pdf_context = original


def process_one(r: dict, shard: int, pypdf, cr, bqs) -> dict:
    from dataclasses import asdict
    rel = r["rel"]
    abs_path = LIB_ROOT / rel
    row = {"rel": rel, "filename": os.path.basename(rel), "shard": shard, "seq": r.get("seq"),
           "folder_date": r.get("folder_date", ""), "manifest_size": r.get("size")}
    if not abs_path.exists():
        row.update(missing=True, pdf_ok=False, pdf_error="missing", tier="error", lang="none",
                   tool=TOOL, at=now_iso())
        return row
    row["size"] = abs_path.stat().st_size
    row["sha256"] = sha256_file(abs_path)
    row["report_id"] = row["sha256"][:16]
    row["eof_ok"] = eof_ok(abs_path)
    info = probe_pdf(pypdf, abs_path)
    row.update(info)
    row["tier"] = tier_of(info)
    row["lang"] = lang_of(info)
    meta = asdict(cr.parse_filename(str(abs_path)))
    row["meta"] = meta
    try:
        row["quick_summary"] = quick_summary(bqs, meta)
    except Exception as e:  # noqa: BLE001
        row["quick_summary"] = None
        row["summary_error"] = f"{type(e).__name__}: {str(e)[:120]}"
    row["tool"] = TOOL
    row["at"] = now_iso()
    return row


def load_shard_rows(path: Path, repair: bool) -> tuple:
    """返回 (rel→row, 坏行数)。repair=True 时把末尾写坏的行去掉（断电/中断后续跑用）。"""
    rows, bad, good_lines = {}, 0, []
    if not path.exists():
        return rows, 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except Exception:
                bad += 1
                continue
            good_lines.append(s)
            rows.setdefault(obj["rel"], obj)
    if bad and repair:
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for s in good_lines:
                f.write(s + "\n")
        os.replace(tmp, path)
    return rows, bad


def cmd_run(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    manifest = read_manifest(bdir)
    k = int(args.shard)
    rows = [r for r in manifest if r["shard"] == k]
    if not rows:
        die(f"第 {k} 片没有条目（本批共 {max(r['shard'] for r in manifest)} 片）")
    guard_check(bdir, f"run 第 {k} 片开始")
    pypdf = need_pypdf()
    cr, bqs = import_lib_modules()
    out = bdir / "shards" / f"shard_{k}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    done, bad = load_shard_rows(out, repair=True)
    if bad:
        print(f"  · 去掉了 {bad} 行中断时写坏的记录，续跑")
    todo = [r for r in rows if r["rel"] not in done]
    if args.limit:
        todo = todo[: int(args.limit)]
    print(f"第 {k} 片：共 {len(rows):,} 篇，已完成 {len(done):,}，本次处理 {len(todo):,}")
    t0 = time.time()
    tiers = Counter()
    errors = 0
    with open(out, "a", encoding="utf-8") as fh:
        for i, r in enumerate(todo, 1):
            row = process_one(r, k, pypdf, cr, bqs)
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
            tiers[row["tier"]] += 1
            if row["tier"] == "error" or row.get("summary_error"):
                errors += 1
            if i % 25 == 0 or i == len(todo):
                el = time.time() - t0
                eta = el / i * (len(todo) - i)
                print(f"  [{k}] {len(done) + i:,}/{len(rows):,}  text {tiers['text']} · thin {tiers['thin']} · "
                      f"image {tiers['image']} · error {tiers['error']}  用时 {el / 60:.1f} 分，约剩 {eta / 60:.1f} 分",
                      flush=True)
            if i % 200 == 0:
                guard_check(bdir, f"run 第 {k} 片进行中")
    guard_check(bdir, f"run 第 {k} 片结束")
    done2, _ = load_shard_rows(out, repair=False)
    complete = all(r["rel"] in done2 for r in rows)
    summary = {"shard": k, "at": now_iso(), "total": len(rows), "done": len(done2), "complete": complete,
               "tiers": dict(Counter(v["tier"] for v in done2.values())),
               "errors": [v["rel"] for v in done2.values() if v["tier"] == "error" or v.get("summary_error")]}
    if complete:
        write_json(bdir / "shards" / f"shard_{k}.done.json", summary)
        print(f"✓ 第 {k} 片跑完：{summary['tiers']}；问题文件 {len(summary['errors'])}。下一步：spot --shard {k}")
    else:
        print(f"· 第 {k} 片还差 {len(rows) - len(done2)} 篇；再运行同一条 run 命令续跑。")


# ----------------------------------------------------------------------------- spot（看图抽查）

def find_pdftoppm():
    for c in (shutil.which("pdftoppm"), "/opt/homebrew/bin/pdftoppm", "/usr/local/bin/pdftoppm",
              "/opt/anaconda3/bin/pdftoppm"):
        if c and os.path.exists(c):
            return c
    return None


def cmd_spot(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    k = int(args.shard)
    rows, _ = load_shard_rows(bdir / "shards" / f"shard_{k}.jsonl", repair=False)
    if not (bdir / "shards" / f"shard_{k}.done.json").exists():
        die(f"第 {k} 片还没跑完，先 run --shard {k}")
    spot_json = bdir / "spot" / f"shard_{k}.json"
    if spot_json.exists() and not args.force:
        print(f"· 已有抽查清单 {spot_json}（加 --force 重抽；会清空已填的看图结果）")
        return
    rng = random.Random(f"{batch}-{k}")
    by_tier = defaultdict(list)
    for v in sorted(rows.values(), key=lambda v: v["rel"]):
        by_tier[v["tier"]].append(v)
    picks = []
    for tier, want in (("image", 2), ("text", 2), ("thin", 1), ("error", 1)):
        pool = by_tier.get(tier, [])
        picks += rng.sample(pool, min(want, len(pool)))
    rest = [v for v in rows.values() if v not in picks]
    while len(picks) < int(args.n) and rest:
        picks.append(rest.pop(rng.randrange(len(rest))))
    picks = picks[: max(int(args.n), 1)]
    renderer = find_pdftoppm()
    spot_json.parent.mkdir(parents=True, exist_ok=True)
    entries = []
    for idx, v in enumerate(picks, 1):
        png = bdir / "spot" / f"s{k}_{idx:02d}"
        status = "no_renderer"
        if renderer:
            try:
                subprocess.run([renderer, "-f", "1", "-l", "1", "-r", "80", "-png", "-singlefile",
                                str(LIB_ROOT / v["rel"]), str(png)], timeout=90, capture_output=True)
                status = "ok" if Path(str(png) + ".png").exists() else "render_failed"
            except Exception:  # noqa: BLE001
                status = "render_failed"
        entries.append({"idx": idx, "rel": v["rel"], "tier": v["tier"], "pages": v.get("pages"),
                        "png": str(png) + ".png", "render": status,
                        "fill": {"first_page": "", "title_match": "", "note": ""}})
    write_json(spot_json, {"shard": k, "at": now_iso(), "renderer": renderer or "", "entries": entries})
    print(f"抽查清单 {spot_json}：")
    for e in entries:
        print(f"  #{e['idx']} [{e['tier']}] {e['png'] if e['render'] == 'ok' else '（' + e['render'] + '）'}")
        print(f"      文件名：{os.path.basename(e['rel'])}")
    print("逐张打开 PNG 看首页，再用 spot-fill 记录（取值见任务卡）。")


def cmd_spot_fill(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    k = int(args.shard)
    p = bdir / "spot" / f"shard_{k}.json"
    if not p.exists():
        die(f"没有抽查清单，先 spot --shard {k}")
    if args.first_page not in SPOT_FIRST_PAGE:
        die(f"--first-page 只能是 {SPOT_FIRST_PAGE}")
    if args.title_match not in SPOT_TITLE_MATCH:
        die(f"--title-match 只能是 {SPOT_TITLE_MATCH}")
    if len(args.note or "") > 120:
        die("--note 不超过 120 字")
    data = read_json(p)
    hit = [e for e in data["entries"] if e["idx"] == int(args.idx)]
    if not hit:
        die(f"第 {k} 片没有 #{args.idx}")
    hit[0]["fill"] = {"first_page": args.first_page, "title_match": args.title_match,
                      "note": args.note or "", "at": now_iso()}
    write_json(p, data)
    print(f"✓ 第 {k} 片 #{args.idx} 已记录：{hit[0]['fill']}")


# ----------------------------------------------------------------------------- check

def validate_row(v: dict, m: dict) -> list:
    errs = []
    rel = v.get("rel", "?")
    if v.get("missing"):
        return [f"{rel}: 文件不见了"]
    if v.get("size") != m.get("size"):
        errs.append(f"{rel}: 大小与清单不符（{m.get('size')} → {v.get('size')}）")
    sha = v.get("sha256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", sha or ""):
        errs.append(f"{rel}: sha256 格式不对")
    elif v.get("report_id") != sha[:16]:
        errs.append(f"{rel}: report_id 不是 sha256 前 16 位")
    if v.get("tier") not in TIERS:
        errs.append(f"{rel}: tier 取值不对")
    if v.get("tier") != "error" and not (isinstance(v.get("pages"), int) and v["pages"] >= 1):
        errs.append(f"{rel}: 页数不对")
    meta = v.get("meta") or {}
    if tuple(sorted(meta)) != tuple(sorted(META_KEYS)):
        errs.append(f"{rel}: meta 字段不全")
    elif meta.get("filename") != os.path.basename(rel):
        errs.append(f"{rel}: meta.filename 与文件名不符")
    qs = v.get("quick_summary")
    if not qs:
        errs.append(f"{rel}: 没有速览摘要（{v.get('summary_error', '')}）")
    else:
        if qs.get("schema_version") != "quick-v1.0" or qs.get("filename") != os.path.basename(rel):
            errs.append(f"{rel}: 速览摘要格式不对")
        if "## 核心观点" not in (qs.get("summary") or ""):
            errs.append(f"{rel}: 速览摘要缺「核心观点」")
        if HASH_NOISE_RE.search(qs.get("summary") or ""):
            errs.append(f"{rel}: 速览摘要里混进了尾部哈希")
    return errs


def check_shard(bdir: Path, k: int, manifest: list, pypdf, sample_n: int = 3) -> dict:
    mrows = {r["rel"]: r for r in manifest if r["shard"] == k}
    path = bdir / "shards" / f"shard_{k}.jsonl"
    errors, warnings_ = [], []
    seen = Counter()
    rows = {}
    if not path.exists():
        errors.append("还没有产出文件")
    else:
        with open(path, encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except Exception:
                    errors.append(f"第 {n} 行不是合法 JSON")
                    continue
                seen[obj.get("rel")] += 1
                rows[obj.get("rel")] = obj
    dup = [r for r, c in seen.items() if c > 1]
    if dup:
        errors.append(f"{len(dup)} 篇重复写入，例如 {dup[0]}")
    missing = [r for r in mrows if r not in rows]
    if missing:
        errors.append(f"还差 {len(missing)} 篇没跑（例如 {missing[0]}）")
    extra = [r for r in rows if r not in mrows]
    if extra:
        errors.append(f"{len(extra)} 篇不在本片清单里（例如 {extra[0]}）")
    for rel, v in rows.items():
        if rel in mrows:
            errors += validate_row(v, mrows[rel])
    problem = [rel for rel, v in rows.items() if v.get("tier") == "error"]
    if problem:
        warnings_.append(f"{len(problem)} 篇 PDF 打不开或没有页（列在 check 结果里，入库照常，留给用户看）")
    no_eof = [rel for rel, v in rows.items() if v.get("eof_ok") is False]
    if no_eof:
        warnings_.append(f"{len(no_eof)} 篇文件末尾没有 %%EOF（可能没下载完整）")
    # 抽样复算：防止编造或抄错
    rng = random.Random(f"check-{k}-{len(rows)}")
    ok_rows = [v for v in rows.values() if v.get("sha256") and v.get("tier") != "error"]
    for v in rng.sample(ok_rows, min(sample_n, len(ok_rows))):
        p = LIB_ROOT / v["rel"]
        if sha256_file(p) != v["sha256"]:
            errors.append(f"抽样复算 sha256 不符：{v['rel']}")
        info = probe_pdf(pypdf, p)
        # 页数必须一致；词数允许 max(3, 1%) 的差：不同版本的 pypdf 对同一页的分词会差一两个词
        recorded = v.get("en_words_p1_3") or 0
        if info["pages"] != v.get("pages") or abs(info["en_words_p1_3"] - recorded) > max(3, recorded // 100):
            errors.append(f"抽样复算页数/词数不符：{v['rel']}（记录 {v.get('pages')} 页 {recorded} 词，"
                          f"复算 {info['pages']} 页 {info['en_words_p1_3']} 词）")
    # 看图抽查
    spot = bdir / "spot" / f"shard_{k}.json"
    if not spot.exists():
        errors.append(f"还没做看图抽查（spot --shard {k}）")
    else:
        data = read_json(spot)
        for e in data["entries"]:
            if e.get("render") != "ok":
                warnings_.append(f"#{e['idx']} 首页图没渲染出来（{e.get('render')}），跳过看图")
                continue
            f = e.get("fill") or {}
            if f.get("first_page") not in SPOT_FIRST_PAGE or f.get("title_match") not in SPOT_TITLE_MATCH:
                errors.append(f"看图 #{e['idx']} 还没填（spot-fill --shard {k} --idx {e['idx']} ...）")
            elif f["first_page"] != "report_page" or f["title_match"] == "no":
                warnings_.append(f"看图 #{e['idx']} 有问题：{f}（{os.path.basename(e['rel'])}）")
    res = {"shard": k, "at": now_iso(), "ok": not errors, "rows": len(rows), "expected": len(mrows),
           "tiers": dict(Counter(v.get("tier") for v in rows.values())),
           "problem_files": problem, "no_eof": no_eof, "errors": errors[:200], "warnings": warnings_}
    write_json(bdir / "shards" / f"check_shard_{k}.json", res)
    return res


def cmd_check(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    manifest = read_manifest(bdir)
    pypdf = need_pypdf()
    shards = [int(args.shard)] if args.shard else sorted({r["shard"] for r in manifest})
    all_ok = True
    for k in shards:
        res = check_shard(bdir, k, manifest, pypdf)
        mark = "✓" if res["ok"] else "✖"
        print(f"{mark} 第 {k} 片：{res['rows']:,}/{res['expected']:,} 篇，{res['tiers']}")
        for e in res["errors"][:15]:
            print(f"    错误：{e}")
        for w in res["warnings"]:
            print(f"    提醒：{w}")
        all_ok &= res["ok"]
    guard_check(bdir, "check")
    sys.exit(EXIT_OK if all_ok else EXIT_FAIL)


# ----------------------------------------------------------------------------- classify / apply

def years_of(manifest: list) -> list:
    return sorted({r["year"] for r in manifest})


def shard_meta(bdir: Path) -> dict:
    out = {}
    for p in sorted((bdir / "shards").glob("shard_*.jsonl")):
        rows, _ = load_shard_rows(p, repair=False)
        for rel, v in rows.items():
            if v.get("meta"):
                out[rel] = v["meta"]
    return out


def diff_year(y: str, official: dict, staging: dict, manifest_rels: set, smeta: dict) -> dict:
    errors, warnings_ = [], []
    missing_old = [k for k in official if k not in staging]
    if missing_old:
        errors.append(f"{len(missing_old)} 条旧记录在新结果里消失（例如 {missing_old[0]}）")
    changed_fields = Counter()
    changed_rows = 0
    hash_rows = 0
    unexpected = []
    samples = []
    for k, o in official.items():
        s = staging.get(k)
        if s is None:
            continue
        diffs = [f for f in META_KEYS if f != "filepath" and o.get(f) != s.get(f)]
        if not diffs:
            continue
        changed_rows += 1
        is_hash = bool(HASH_SUFFIX_RE.search(Path(k).stem))
        hash_rows += is_hash
        for f in diffs:
            changed_fields[f] += 1
        # 「未知券商」被新别名认出来时，标题里的机构前缀随之去掉，这种标题变化也算规则内
        broker_fixed = o.get("broker") == "未知券商" and s.get("broker") not in ("", "未知券商")
        bad = []
        for f in diffs:
            if f in ALLOWED_OLD_FIELDS:
                if f == "topic" and not is_hash and not broker_fixed:
                    bad.append(f)
                elif f == "date" and not is_hash:
                    bad.append(f)
            elif f in ("broker", "broker_raw") and broker_fixed:
                continue
            else:
                bad.append(f)
        detail = {"rel": k, "changes": {f: [o.get(f), s.get(f)] for f in diffs}}
        if bad:
            unexpected.append(detail)
        elif len(samples) < 12:
            samples.append(detail)
    if unexpected:
        errors.append(f"{len(unexpected)} 条旧记录出现规则外的变化（公司、代码、评级，或非哈希文件的日期/标题等）")
    staged_new = set(staging) - set(official)
    if staged_new != manifest_rels:
        errors.append(f"新记录与清单不一致：多 {len(staged_new - manifest_rels)}、少 {len(manifest_rels - staged_new)}")
    new_rows = [staging[k] for k in sorted(staged_new & manifest_rels, key=natural_key)]
    empty_date = [to_rel(r["filepath"]) for r in new_rows if not r.get("date")]
    unknown_broker = [to_rel(r["filepath"]) for r in new_rows if r.get("broker") in ("", "未知券商")]
    if empty_date:
        warnings_.append(f"{len(empty_date)} 篇新研报没有日期")
    if unknown_broker:
        warnings_.append(f"{len(unknown_broker)} 篇新研报认不出机构")
    shard_mismatch = [k for k in staged_new & manifest_rels if k in smeta and strip_fp(smeta[k]) != strip_fp(staging[k])]
    if shard_mismatch:
        warnings_.append(f"{len(shard_mismatch)} 篇新研报的正式分类与分片里的不同（merge 时用正式分类重做速览摘要）")
    by_month = Counter((r.get("date") or "")[:7] for r in new_rows)
    return {
        "year": y, "official_rows": len(official), "staging_rows": len(staging), "new_rows": len(new_rows),
        "old_changed_rows": changed_rows, "old_changed_hash_suffix": hash_rows,
        "old_changed_fields": dict(changed_fields), "old_change_samples": samples,
        "unexpected_old_changes": unexpected[:200], "unexpected_count": len(unexpected),
        "new_empty_date": empty_date, "new_unknown_broker": unknown_broker,
        "new_industry_other": sum(1 for r in new_rows if r.get("industry_l1") == "其他"),
        "new_with_company": sum(1 for r in new_rows if r.get("company_name")),
        "new_with_rating": sum(1 for r in new_rows if r.get("rating")),
        "new_by_month": dict(sorted(by_month.items())),
        "new_by_broker": dict(Counter(r.get("broker") for r in new_rows).most_common()),
        "shard_mismatch": sorted(shard_mismatch, key=natural_key)[:50],
        "errors": errors, "warnings": warnings_,
    }


def cmd_classify(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    manifest = read_manifest(bdir)
    guard_check(bdir, "classify 开始")
    stage = bdir / "classify_staging"
    stage.mkdir(parents=True, exist_ok=True)
    years = years_of(manifest)
    if not args.skip_run:
        for y in years:
            rc = run_logged([sys.executable, str(LIB_ROOT / "classify_reports.py"), "--year", y,
                             "--output", str(stage)], bdir / "logs" / f"classify_{y}.log", timeout=1800)
            if rc != 0:
                die(f"classify_reports.py --year {y} 失败（见 logs/classify_{y}.log）", EXIT_FAIL)
    smeta = shard_meta(bdir)
    result = {"batch": batch, "at": now_iso(), "years": {}, "staging_sha256": {}}
    ok = True
    for y in years:
        official = load_meta_rels(y)
        staging = load_meta_rels(y, base=stage)
        rels = {r["rel"] for r in manifest if r["year"] == y}
        d = diff_year(y, official, staging, rels, smeta)
        result["years"][y] = d
        ok &= not d["errors"]
        for name in (f"{y}_report_meta.jsonl", f"{y}_report_index.md"):
            result["staging_sha256"][name] = sha256_file(stage / name)
    result["pass"] = ok
    write_json(bdir / "classify_diff.json", result)
    write_text(bdir / "classify_diff.md", render_classify_md(result))
    print(render_classify_md(result))
    guard_check(bdir, "classify 结束")
    if not ok:
        die("比对不通过，不能 apply。把 classify_diff.md 交给 Claude。", EXIT_FAIL)
    print("✓ 比对通过。下一步：apply")


def render_classify_md(res: dict) -> str:
    L = [f"# 分类比对 · 批次 {res['batch']}", "", f"{res['at']} · 结论：**{'通过' if res['pass'] else '不通过'}**", ""]
    for y, d in res["years"].items():
        L += [f"## {y} 年", "",
              f"- 正式 {d['official_rows']:,} 行 → 新结果 {d['staging_rows']:,} 行；新增 {d['new_rows']:,}",
              f"- 旧记录有变化 {d['old_changed_rows']:,} 行（其中尾部哈希文件名 {d['old_changed_hash_suffix']:,}）；"
              f"字段 {d['old_changed_fields']}",
              f"- 规则外的旧记录变化：{d['unexpected_count']}",
              f"- 新研报：有公司 {d['new_with_company']:,}，有评级 {d['new_with_rating']:,}，行业「其他」{d['new_industry_other']:,}，"
              f"无日期 {len(d['new_empty_date'])}，认不出机构 {len(d['new_unknown_broker'])}",
              f"- 按月：{d['new_by_month']}",
              f"- 按机构：{d['new_by_broker']}", ""]
        for e in d["errors"]:
            L.append(f"- ✖ {e}")
        for w in d["warnings"]:
            L.append(f"- 提醒：{w}")
        if d["old_change_samples"]:
            L += ["", "旧记录变化样例（规则内）：", ""]
            for s in d["old_change_samples"][:6]:
                L.append(f"- `{Path(s['rel']).name[:60]}` {s['changes']}")
        if d["unexpected_old_changes"]:
            L += ["", "规则外变化（前 10 条）：", ""]
            for s in d["unexpected_old_changes"][:10]:
                L.append(f"- `{s['rel']}` {s['changes']}")
        L.append("")
    return "\n".join(L)


def cmd_apply(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    manifest = read_manifest(bdir)
    dpath = bdir / "classify_diff.json"
    if not dpath.exists():
        die("还没有比对结果，先 classify")
    d = read_json(dpath)
    if not d.get("pass"):
        die("比对不通过，不能 apply")
    stage = bdir / "classify_staging"
    for name, sha in d["staging_sha256"].items():
        if sha256_file(stage / name) != sha:
            die(f"暂存文件 {name} 在比对之后被改过；重新 classify")
    guard_check(bdir, "apply 开始")
    written = []
    for y in years_of(manifest):
        pairs = [(stage / f"{y}_report_meta.jsonl", OFFICIAL_OUTPUT / f"{y}_report_meta.jsonl"),
                 (stage / f"{y}_report_index.md", OFFICIAL_OUTPUT / f"{y}_report_index.md"),
                 (stage / f"{y}_report_meta.jsonl", OFFICIAL_OUTPUT / "classified_with_summary" / f"{y}_report_meta.jsonl"),
                 (stage / f"{y}_report_index.md", OFFICIAL_OUTPUT / "classified_with_summary" / f"{y}_report_index.md")]
        for src, dst in pairs:
            if dst.exists():
                bk = bdir / "backup" / dst.relative_to(OFFICIAL_OUTPUT)
                if not bk.exists():
                    bk.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dst, bk)
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".intake_tmp")
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
            if sha256_file(dst) != sha256_file(src):
                die(f"写入后核对不符：{dst}", EXIT_FAIL)
            written.append(str(dst.relative_to(OFFICIAL_OUTPUT)))
    write_json(bdir / "apply.json", {"at": now_iso(), "written": written, "backup": str(bdir / "backup")})
    guard_check(bdir, "apply 结束")
    print(f"✓ 已写入正式元数据 {len(written)} 个文件（原文件备份在 {bdir / 'backup'}）：")
    for w in written:
        print(f"    output/{w}")


# ----------------------------------------------------------------------------- links

def links_check(bdir: Path, manifest: list) -> dict:
    official = {y: load_meta_rels(y) for y in years_of(manifest)}
    want = {}
    for r in manifest:
        o = official[r["year"]].get(r["rel"])
        if o:
            want[o["filepath"]] = r["rel"]
    hits_main = Counter()
    hits_multi = Counter()
    broken_new = []
    total_links = 0
    for root, bucket in ((CATALOGUE_DIR, hits_main),):
        for y in years_of(manifest):
            base = root / f"{y}年"
            if not base.is_dir():
                continue
            for dp, dns, fns in os.walk(base):
                for fn in fns:
                    p = os.path.join(dp, fn)
                    if not os.path.islink(p):
                        continue
                    total_links += 1
                    t = os.readlink(p)
                    if t in want:
                        bucket[t] += 1
                        if not os.path.exists(t):
                            broken_new.append(p)
    multi = CATALOGUE_DIR / "多维分类"
    if multi.is_dir():
        for dp, dns, fns in os.walk(multi):
            for fn in fns:
                p = os.path.join(dp, fn)
                if os.path.islink(p):
                    t = os.readlink(p)
                    if t in want:
                        hits_multi[t] += 1
    no_link = sorted((want[t] for t in want if hits_main[t] == 0), key=natural_key)
    return {"at": now_iso(), "new_files": len(want), "links_scanned": total_links,
            "new_with_link": sum(1 for t in want if hits_main[t] > 0),
            "new_without_link": no_link[:200], "new_without_link_count": len(no_link),
            "new_with_multidim_link": sum(1 for t in want if hits_multi[t] > 0),
            "broken_links_to_new": broken_new[:50],
            "ok": not no_link and not broken_new}


def cmd_links(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    manifest = read_manifest(bdir)
    if not (bdir / "apply.json").exists():
        die("正式元数据还没更新：先完成 classify 和 apply（任务卡 B）")
    guard_check(bdir, "links 开始")
    if not args.check_only:
        for y in years_of(manifest):
            steps = [
                ([sys.executable, "organize_files.py", "--year", y, "--dry-run"], f"organize_{y}_dryrun.log"),
                ([sys.executable, "organize_files.py", "--year", y], f"organize_{y}.log"),
                ([sys.executable, "organize_multidim_files.py", "--year", y], f"organize_multidim_{y}_dryrun.log"),
                ([sys.executable, "organize_multidim_files.py", "--year", y, "--apply"], f"organize_multidim_{y}.log"),
            ]
            for cmd, log in steps:
                if run_logged(cmd, bdir / "logs" / log) != 0:
                    die(f"{' '.join(cmd[1:])} 失败（见 logs/{log}）", EXIT_FAIL)
    res = links_check(bdir, manifest)
    write_json(bdir / "links_check.json", res)
    guard_check(bdir, "links 结束")
    print(f"{'✓' if res['ok'] else '✖'} 整理后/：新研报 {res['new_files']:,} 篇，有分类链接 {res['new_with_link']:,}，"
          f"没有链接 {res['new_without_link_count']}，多维分类链接 {res['new_with_multidim_link']:,}，"
          f"指向新研报的断链 {len(res['broken_links_to_new'])}")
    sys.exit(EXIT_OK if res["ok"] else EXIT_FAIL)


# ----------------------------------------------------------------------------- merge

def filenames_in(path: Path) -> set:
    names = set()
    if not path.exists():
        return names
    pat = re.compile(r'"filename":\s*"((?:[^"\\]|\\.)*)"')
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = pat.search(line)
            if m:
                try:
                    names.add(json.loads('"' + m.group(1) + '"'))
                except Exception:
                    names.add(m.group(1))
    return names


def norm_title(filename: str) -> str:
    s = filename[:-4] if filename.lower().endswith(".pdf") else filename
    s = re.sub(r"\s*\(\d+\)$", "", s)
    s = HASH_SUFFIX_RE.sub("", s)
    s = re.sub(r"【\d+页?】(_[A-Za-z0-9]{2,6})?$", "", s)
    return re.sub(r"\s+", "", s)


def cmd_merge(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    manifest = read_manifest(bdir)
    shards = sorted({r["shard"] for r in manifest})
    for k in shards:
        p = bdir / "shards" / f"check_shard_{k}.json"
        if not p.exists() or not read_json(p).get("ok"):
            die(f"第 {k} 片还没通过 check")
    if not (bdir / "apply.json").exists():
        die("正式元数据还没更新：先完成任务卡 B（classify、apply）")
    guard_check(bdir, "merge 开始")
    srows = {}
    for k in shards:
        rows, _ = load_shard_rows(bdir / "shards" / f"shard_{k}.jsonl", repair=False)
        srows.update(rows)
    official = {y: load_meta_rels(y) for y in years_of(manifest)}

    # 1) 速览摘要
    existing = filenames_in(SUPPLEMENT) | filenames_in(BURN_T5)
    to_add, seen, rebuilt, skipped = [], set(), 0, 0
    bqs = None
    for r in manifest:
        v = srows[r["rel"]]
        fn = v["filename"]
        if fn in existing or fn in seen:
            skipped += 1
            continue
        off = official[r["year"]].get(r["rel"])
        if off is None:
            die(f"正式元数据里找不到 {r['rel']}；任务卡 B 是否完成？", EXIT_FAIL)
        s = v.get("quick_summary")
        if s is None or strip_fp(v.get("meta") or {}) != strip_fp(off):
            if bqs is None:
                need_pypdf()
                _, bqs = import_lib_modules()
            s = quick_summary(bqs, off)
            rebuilt += 1
        to_add.append(s)
        seen.add(fn)
    before = sum(1 for _ in open(SUPPLEMENT, encoding="utf-8")) if SUPPLEMENT.exists() else 0
    if to_add:
        bk = bdir / "backup" / "quick_summaries_supplement.jsonl"
        if SUPPLEMENT.exists() and not bk.exists():
            bk.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(SUPPLEMENT, bk)
        with open(SUPPLEMENT, "a", encoding="utf-8") as fh:
            for s in to_add:
                fh.write(json.dumps(s, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    after = sum(1 for _ in open(SUPPLEMENT, encoding="utf-8")) if SUPPLEMENT.exists() else 0
    if after != before + len(to_add):
        die(f"速览摘要行数核对不符：{before} + {len(to_add)} ≠ {after}", EXIT_FAIL)
    now_names = filenames_in(SUPPLEMENT) | filenames_in(BURN_T5)
    lacking = [r["rel"] for r in manifest if os.path.basename(r["rel"]) not in now_names]
    if lacking:
        die(f"{len(lacking)} 篇新研报仍没有摘要（例如 {lacking[0]}）", EXIT_FAIL)

    # 2) 本批目录（catalog）
    by_sha = defaultdict(list)
    for r in manifest:
        sha = srows[r["rel"]].get("sha256")
        if sha:
            by_sha[sha].append(r["rel"])
    cat_rows = []
    for r in manifest:
        v = srows[r["rel"]]
        off = official[r["year"]][r["rel"]]
        group = sorted(by_sha.get(v.get("sha256"), []), key=natural_key) if v.get("sha256") else []
        cat_rows.append({
            "report_id": v.get("report_id", ""), "rel": r["rel"], "filename": v["filename"],
            "sha256": v.get("sha256", ""), "size": v.get("size"), "pages": v.get("pages"),
            "tier": v.get("tier"), "lang": v.get("lang"), "eof_ok": v.get("eof_ok"),
            "pdf_error": v.get("pdf_error", ""), "encrypted": v.get("encrypted", False),
            "en_words_p1_3": v.get("en_words_p1_3"), "cjk_chars_p1_3": v.get("cjk_chars_p1_3"),
            "folder_date": r.get("folder_date", ""), "date": off.get("date", ""), "broker": off.get("broker", ""),
            "company_name": off.get("company_name", ""), "stock_code": off.get("stock_code", ""),
            "industry_l1": off.get("industry_l1", ""), "rating": off.get("rating", ""),
            "dup_of": group[0] if len(group) > 1 and group[0] != r["rel"] else "",
            "batch": batch, "probe": "probe-v1",
        })
    write_text(bdir / "catalog_new.jsonl", "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cat_rows))
    with open(bdir / "catalog_new.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(cat_rows[0].keys()) if cat_rows else ["rel"])
        w.writeheader()
        for c in cat_rows:
            w.writerow(c)
    cum = OUT_ROOT / "intake_catalog.jsonl"
    have = {c["rel"] for c in read_jsonl(cum)} if cum.exists() else set()
    with open(cum, "a", encoding="utf-8") as f:
        for c in cat_rows:
            if c["rel"] not in have:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")

    # 3) 重复：批内完全相同、与库内完全相同、与库内同标题
    batch_rels = {r["rel"] for r in manifest}
    sizes = defaultdict(list)
    for y in YEARS:
        for rel in scan_year(y)[0]:
            if rel not in batch_rels:
                sizes[size_of(rel)].append(rel)
    old_titles = defaultdict(list)
    for y in YEARS:
        for rel in load_meta_rels(y):
            if rel not in batch_rels:
                old_titles[norm_title(os.path.basename(rel))].append(rel)
    dup_rows = []
    hash_cache = {}
    for c in cat_rows:
        if c["dup_of"]:
            dup_rows.append({"kind": "same_file_in_batch", "rel": c["rel"], "other": c["dup_of"]})
        for cand in sizes.get(c["size"], []):
            hc = hash_cache.get(cand) or sha256_file(LIB_ROOT / cand)
            hash_cache[cand] = hc
            if hc == c["sha256"]:
                dup_rows.append({"kind": "same_file_in_library", "rel": c["rel"], "other": cand})
        for cand in old_titles.get(norm_title(c["filename"]), [])[:3]:
            dup_rows.append({"kind": "same_title_in_library", "rel": c["rel"], "other": cand})
    with open(bdir / "duplicates.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["kind", "rel", "other"])
        w.writeheader()
        for d in dup_rows:
            w.writerow(d)
    by_day = defaultdict(Counter)
    for c in cat_rows:
        by_day[c["folder_date"] or "（无日期文件夹）"][c["tier"]] += 1
    with open(bdir / "readability_by_day.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["folder_date", "total"] + list(TIERS))
        for d in sorted(by_day):
            w.writerow([d, sum(by_day[d].values())] + [by_day[d][t] for t in TIERS])
    res = {"at": now_iso(), "summaries_added": len(to_add), "summaries_rebuilt": rebuilt,
           "summaries_skipped_existing": skipped, "supplement_lines": [before, after],
           "catalog_rows": len(cat_rows), "tiers": dict(Counter(c["tier"] for c in cat_rows)),
           "dups": dict(Counter(d["kind"] for d in dup_rows)), "done": True}
    write_json(bdir / "merge.json", res)
    guard_check(bdir, "merge 结束")
    print(f"✓ 速览摘要追加 {len(to_add):,} 条（其中按正式分类重做 {rebuilt}；已存在跳过 {skipped}）；"
          f"supplement {before:,} → {after:,} 行")
    print(f"✓ 本批目录 {len(cat_rows):,} 行：{res['tiers']}；重复 {res['dups']}")


# ----------------------------------------------------------------------------- views / smoke

def cmd_views(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    if not (bdir / "merge.json").exists():
        die("先 merge（视图要用新摘要）")
    guard_check(bdir, "views 开始")
    for script in ("build_multidim_classification.py", "build_hot_companies_views_digest.py",
                   "build_hot_companies_divergence_report.py"):
        if run_logged([sys.executable, script], bdir / "logs" / f"views_{Path(script).stem}.log") != 0:
            die(f"{script} 失败（见 logs/）", EXIT_FAIL)
    changed, shrunk = [], []
    try:
        res = subprocess.run(["git", "-C", str(LIB_ROOT), "status", "--short", "--", "output/views"],
                             capture_output=True, text=True, timeout=120)
        changed = [line for line in res.stdout.splitlines() if line.strip()]
        # 重建后比 git 里的版本小 5% 以上的文件：可能丢了手工补进去的内容
        # （2026-11-03 那批 multidim_overview.md 曾丢过 3 条导航，11-04 已补回生成器）
        for line in changed:
            rel = line[3:].strip()
            r2 = subprocess.run(["git", "-C", str(LIB_ROOT), "cat-file", "-s", f"HEAD:{rel}"],
                                capture_output=True, text=True, timeout=60)
            if r2.returncode == 0 and (LIB_ROOT / rel).exists():
                old, new = int(r2.stdout.strip() or 0), (LIB_ROOT / rel).stat().st_size
                if old and new < old * 0.95:
                    shrunk.append({"file": rel, "git_bytes": old, "now_bytes": new})
    except Exception:  # noqa: BLE001
        pass
    write_json(bdir / "views.json", {"at": now_iso(), "git_changed": changed, "shrunk": shrunk, "done": True})
    guard_check(bdir, "views 结束")
    print(f"✓ 视图已重建；output/views 下有改动的文件 {len(changed)} 个")
    for s in shrunk:
        print(f"    提醒：{s['file']} 比 git 里的版本小了 {100 - s['now_bytes'] * 100 // s['git_bytes']}%"
              f"（{s['git_bytes']:,} → {s['now_bytes']:,} 字节），请 Claude 看看是否丢了内容")


def cmd_smoke(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    manifest = read_manifest(bdir)
    if not (bdir / "merge.json").exists():
        die("先 merge")
    guard_check(bdir, "smoke 开始")
    if str(LIB_ROOT) not in sys.path:
        sys.path.insert(0, str(LIB_ROOT))
    import launch_report_browser as lrb  # noqa: E402
    # 与本工具读写的是同一组文件（正式运行时与浏览器默认路径相同；测试时指向暂存副本）
    lrb.ENHANCED_META_FILES = [OFFICIAL_OUTPUT / "classified_with_summary" / f"{y}_report_meta.jsonl" for y in ("2026", "2025")]
    lrb.BASELINE_META_FILES = [OFFICIAL_OUTPUT / f"{y}_report_meta.jsonl" for y in ("2026", "2025")]
    lrb.SUPPLEMENT_T5_PATH = SUPPLEMENT
    mgr = lrb.ReportDataManager()
    mgr.load()
    meta_dir = OFFICIAL_OUTPUT / "classified_with_summary"
    expect_total = 0
    for y in YEARS:
        p = meta_dir / f"{y}_report_meta.jsonl"
        if p.exists():
            expect_total += sum(1 for line in open(p, encoding="utf-8") if line.strip())
    names = [os.path.basename(r["rel"]) for r in manifest]
    not_found = [n for n in names if n not in mgr.reports_by_filename]
    no_summary = [n for n in names if n not in mgr.summary_index]
    stats = mgr.stats
    res = {"at": now_iso(), "total_reports": stats.get("total_reports"), "expected_total": expect_total,
           "unique_reports": stats.get("unique_reports"), "t5": stats.get("t5_summary_count"),
           "supplement": stats.get("supplement_summary_count"), "new_not_found": not_found[:50],
           "new_without_summary": no_summary[:50]}
    res["ok"] = (stats.get("total_reports") == expect_total) and not not_found and not no_summary
    write_json(bdir / "smoke.json", res)
    guard_check(bdir, "smoke 结束")
    print(f"{'✓' if res['ok'] else '✖'} 浏览器数据中枢：{res['total_reports']:,} 篇（应为 {expect_total:,}），"
          f"去重后 {res['unique_reports']:,}；精读摘要 {res['t5']:,}、速览摘要 {res['supplement']:,}；"
          f"新研报查不到 {len(not_found)}、没摘要 {len(no_summary)}")
    sys.exit(EXIT_OK if res["ok"] else EXIT_FAIL)


# ----------------------------------------------------------------------------- finalize / status / guard

def cmd_finalize(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    manifest = read_manifest(bdir)
    need = {"classify_diff.json": "classify", "apply.json": "apply", "merge.json": "merge",
            "views.json": "views", "smoke.json": "smoke"}
    if not args.skip_links:
        need["links_check.json"] = "links"
    for f, step in need.items():
        if not (bdir / f).exists():
            die(f"还缺 {step} 这一步")
    if not read_json(bdir / "smoke.json").get("ok"):
        die("smoke 没通过")
    if not args.skip_links and not read_json(bdir / "links_check.json").get("ok"):
        die("links 没通过")
    guard_check(bdir, "finalize")
    plan = read_json(bdir / "plan.json")
    diff = read_json(bdir / "classify_diff.json")
    merge = read_json(bdir / "merge.json")
    smoke = read_json(bdir / "smoke.json")
    links = read_json(bdir / "links_check.json") if (bdir / "links_check.json").exists() else None
    views = read_json(bdir / "views.json")
    reloc = sorted(OUT_ROOT.glob("relocation_*.json"))
    L = [f"# 研报库增量入库报告 · 批次 {batch}", "", f"生成：{now_iso()}（{TOOL}）", "",
         "## 结果", "",
         f"- 新增 PDF **{plan['new_total']:,}** 篇；浏览器数据中枢现有 {smoke['total_reports']:,} 篇（去重后 {smoke['unique_reports']:,}）",
         f"- 可读性（前 3 页文字层，probe-v1）：{merge['tiers']}",
         f"- 速览摘要追加 {merge['summaries_added']:,} 条；supplement {merge['supplement_lines'][0]:,} → {merge['supplement_lines'][1]:,} 行",
         f"- 重复：{merge['dups'] or '无'}（明细 duplicates.csv；没有删除任何文件）"]
    for y, d in diff["years"].items():
        L.append(f"- {y} 年元数据：{d['official_rows']:,} → {d['staging_rows']:,} 行；旧记录按现行规则更正 "
                 f"{d['old_changed_rows']:,} 行（{d['old_changed_fields']}）；新研报无日期 {len(d['new_empty_date'])}、"
                 f"认不出机构 {len(d['new_unknown_broker'])}、行业「其他」{d['new_industry_other']}")
        L.append(f"- {y} 年新研报按月：{d['new_by_month']}")
    if links:
        L.append(f"- 整理后/：新研报有分类链接 {links['new_with_link']:,}/{links['new_files']:,}，多维分类链接 "
                 f"{links['new_with_multidim_link']:,}")
    L.append(f"- 视图：output/views 下改动 {len(views['git_changed'])} 个文件")
    if reloc:
        L.append(f"- 文件夹归位：见 {', '.join(p.name for p in reloc)}")
    pd = plan["anomalies"].get("partial_download") or []
    if pd:
        L += ["", "## 需要用户处理", "", f"未下载完的文件 {len(pd)} 个（这几篇研报不在库里，需要重新下载；下完后再跑一次 plan 即可补入）：", ""]
        for it in pd:
            L.append(f"- `{it['rel']}`（{it['size']:,} 字节）")
    L += ["", "## 这次没有做的", "",
          "- `rag_data/reports.db` 全文库没有写入（FAT32 单文件上限，等迁库后补全文与检索）",
          "- 图片版 PDF 没有 OCR（tier=image 的篇目；用哪家识别、预算多少由用户定）",
          "- 没有生成大模型精读摘要（burn_t5）；新研报只有速览摘要（标题解析＋前 3 页摘录的模板，不是阅读摘要）",
          "- English 仓库的研报目录 v1.1 没有更新（需在 English 仓库里另跑）",
          "- 2025 年元数据没有按现行分类规则重跑",
          "", "## 核对", "",
          "- 受保护文件（reports.db 三件套、burn_t5.jsonl、本批不涉及年份的元数据）大小与修改时间全程未变",
          f"- 正式文件改写前的备份：`{bdir / 'backup'}`", ""]
    report = "\n".join(L)
    write_text(bdir / "intake_report.md", report)
    print(report)
    if args.append_handoff:
        marker = f"<!-- intake:{batch} -->"
        text = HANDOFF.read_text(encoding="utf-8") if HANDOFF.exists() else ""
        if marker in text:
            print(f"· HANDOFF.md 里已有本批记录（{marker}），未重复追加")
        else:
            d26 = next(iter(diff["years"].values()))
            block = (f"\n\n{marker}\n## 增量入库 · {batch}\n\n"
                     f"- 新增 {plan['new_total']:,} 篇（{', '.join(f'{k} {v:,}' for k, v in d26['new_by_month'].items())}）；"
                     f"浏览器现有 {smoke['total_reports']:,} 篇，速览摘要 {smoke['supplement']:,} 条。\n"
                     f"- 可读性：{merge['tiers']}。全文库 reports.db 未写入（待迁库）。\n"
                     f"- 详细报告：`output/intake/{batch}/intake_report.md`；工具与任务卡：`intake/`。\n")
            with open(HANDOFF, "a", encoding="utf-8") as f:
                f.write(block)
            print("✓ 已在 HANDOFF.md 末尾追加本批记录")
    write_json(bdir / "finalize.json", {"at": now_iso(), "done": True})


def cmd_status(args) -> None:
    cur = OUT_ROOT / "CURRENT"
    if not cur.exists() and not args.batch:
        print("还没有批次。第 0 波：relocate（预演）→ 用户确认 → relocate --apply → plan")
        return
    batch = current_batch(args)
    bdir = batch_dir(batch)
    if not (bdir / "manifest.jsonl").exists():
        print(f"批次 {batch} 还没有清单（先 plan）")
        return
    manifest = read_manifest(bdir)
    shards = sorted({r["shard"] for r in manifest})
    print(f"批次 {batch}：新研报 {len(manifest):,} 篇，{len(shards)} 片")
    all_checked = True
    for k in shards:
        total = sum(1 for r in manifest if r["shard"] == k)
        rows, _ = load_shard_rows(bdir / "shards" / f"shard_{k}.jsonl", repair=False)
        chk = bdir / "shards" / f"check_shard_{k}.json"
        state = "未开始" if not rows else ("已跑完" if len(rows) >= total else "进行中")
        if chk.exists():
            state += "，check " + ("通过" if read_json(chk).get("ok") else "未通过")
            all_checked &= bool(read_json(chk).get("ok"))
        else:
            all_checked = False
        print(f"  第 {k} 片  {len(rows):,}/{total:,}  {state}")

    def flag(name, ok_key=None):
        p = bdir / name
        if not p.exists():
            return "—"
        if ok_key:
            return "通过" if read_json(p).get(ok_key) else "未通过"
        return "完成"
    print(f"  分类比对 {flag('classify_diff.json', 'pass')} · 写入正式元数据 {flag('apply.json')} · "
          f"整理后链接 {flag('links_check.json', 'ok')}")
    print(f"  合并 {flag('merge.json', 'done')} · 视图 {flag('views.json', 'done')} · "
          f"浏览器核对 {flag('smoke.json', 'ok')} · 报告 {flag('finalize.json', 'done')}")
    applied = (bdir / "apply.json").exists()
    print("  可以开始：", end="")
    hints = []
    if applied and not (bdir / "links_check.json").exists():
        hints.append("E（整理后链接）")
    if applied and all_checked and not (bdir / "merge.json").exists():
        hints.append("D（合并与视图）")
    print("、".join(hints) if hints else "按任务卡顺序继续")


def cmd_guard(args) -> None:
    batch = current_batch(args)
    bdir = batch_dir(batch)
    guard_check(bdir, "guard")
    base = read_json(bdir / "guard_baseline.json")
    print(f"✓ 受保护文件 {len(base['files'])} 个，与基线（{base['recorded_at']}）一致")


# ----------------------------------------------------------------------------- main

def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="intake_batch.py", description="外资研报库 · 增量入库工具")
    ap.add_argument("--batch", help="批次名（默认取 output/intake/CURRENT）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("relocate", help="把放错层级的日期文件夹并回月份文件夹（默认预演）")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--confirm", default="")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_relocate)

    p = sub.add_parser("plan", help="找出新研报，写清单并分片")
    p.add_argument("--shards", type=int, default=4)
    p.add_argument("--allow-misplaced", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("run", help="逐篇体检＋速览摘要（按片）")
    p.add_argument("--shard", type=int, required=True)
    p.add_argument("--limit", type=int, default=0, help="只处理前 N 篇（测试用）")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("spot", help="抽 5 篇渲染首页图")
    p.add_argument("--shard", type=int, required=True)
    p.add_argument("--n", type=int, default=5)
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_spot)

    p = sub.add_parser("spot-fill", help="记录看图结果")
    p.add_argument("--shard", type=int, required=True)
    p.add_argument("--idx", type=int, required=True)
    p.add_argument("--first-page", required=True)
    p.add_argument("--title-match", required=True)
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_spot_fill)

    p = sub.add_parser("check", help="核对分片产出")
    p.add_argument("--shard", type=int, default=None)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("classify", help="分类到暂存目录并与正式元数据比对")
    p.add_argument("--skip-run", action="store_true", help="不重跑 classify_reports.py，只重新比对")
    p.set_defaults(func=cmd_classify)

    p = sub.add_parser("apply", help="比对通过后写入正式元数据")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("links", help="重建整理后/符号链接并核对")
    p.add_argument("--check-only", action="store_true")
    p.set_defaults(func=cmd_links)

    p = sub.add_parser("merge", help="追加速览摘要、写本批目录与重复报告")
    p.set_defaults(func=cmd_merge)

    p = sub.add_parser("views", help="重建多维视图与热点公司视图")
    p.set_defaults(func=cmd_views)

    p = sub.add_parser("smoke", help="用浏览器数据中枢核对")
    p.set_defaults(func=cmd_smoke)

    p = sub.add_parser("finalize", help="出入库报告")
    p.add_argument("--append-handoff", action="store_true")
    p.add_argument("--skip-links", action="store_true")
    p.set_defaults(func=cmd_finalize)

    p = sub.add_parser("status", help="看进度")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("guard", help="核对受保护文件")
    p.set_defaults(func=cmd_guard)

    args = ap.parse_args(argv)
    os.chdir(LIB_ROOT)
    args.func(args)


if __name__ == "__main__":
    main()
