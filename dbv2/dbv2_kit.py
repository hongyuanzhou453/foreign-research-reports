#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dbv2_kit — 研报库 v2 升级工具（G-022）

A 卡 全库体检与补正文：scan-plan / scan / scan-check / scan-merge
B 卡 全文库合并与盘点：mig-preflight / mig-image / mig-copy / mig-merge / mig-ocr / mig-inventory / mig-detach
C 卡 建分片并发布：build-plan / build-text / build-meta / build-verify / build-publish
通用：status / guard

原则
- 原文 PDF、reports.db 三件套、各备份只读。每一步首尾核对受保护文件的大小与修改时间，变了就以退出码 3 停下。
- 所有产出写到 rag_data/v2_work/ 下的新文件。重复运行同一条命令会续跑或跳过，不会重复写。
- 不打印研报正文。

用法：/opt/anaconda3/bin/python3 -B dbv2/dbv2_kit.py <子命令> [参数]
"""
import argparse
import csv
import gzip
import hashlib
import json
import logging
import os
import plistlib
import random
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import warnings
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

TOOL = "dbv2_kit/1.2"
LIB_ROOT = Path(os.environ.get("DBV2_LIB_ROOT") or Path(__file__).resolve().parent.parent)
RAG = LIB_ROOT / "rag_data"
WORK = Path(os.environ.get("DBV2_WORK") or (RAG / "v2_work"))
SCAN = WORK / "scan"
MIG = WORK / "mig"
IMAGE = WORK / "dbwork.sparsebundle"
VOLNAME = os.environ.get("DBV2_VOLNAME", "rrdbwork")
IMAGE_SIZE = os.environ.get("DBV2_IMAGE_SIZE", "40g")
BIGFILE_MB = int(os.environ.get("DBV2_BIGFILE_MB", "4400"))
MIN_FREE_GB = float(os.environ.get("DBV2_MIN_FREE_GB", "25"))
TEST_MODE = os.environ.get("DBV2_TEST", "") == "1"
FAKE_MOUNT = os.environ.get("DBV2_FAKE_MOUNT", "") if TEST_MODE else ""  # 仅测试：用普通目录代替映像
YEARS = ("2025", "2026")
TRIO = ("reports.db", "reports.db-wal", "reports.db-shm")
BACKUP_DB = RAG / "reports_before_2026_20260716.db"
OCR_GZ = RAG / "reports_ocr_26019_20260724.db.gz"
INTAKE_CATALOG = LIB_ROOT / "output" / "intake" / "intake_catalog.jsonl"
PROTECTED = [
    "rag_data/reports.db", "rag_data/reports.db-wal", "rag_data/reports.db-shm",
    "rag_data/reports_before_2026_20260716.db", "rag_data/reports_ocr_26019_20260724.db.gz",
    "rag_data/t5_summaries/burn_t5.jsonl",
]
# 2026-11-10 核验过的冻结状态（正式运行时核对；测试模式不核对）
EXPECT_SIZES = {"rag_data/reports.db": 4294963200, "rag_data/reports.db-wal": 2113934952,
                "rag_data/reports.db-shm": 4128768, "rag_data/reports_ocr_26019_20260724.db.gz": 1505507982}
EXPECT_LIVE = {"reports": 26069, "chunks": 1086922, "pages": 1089023}
EXPECT_OCR_BYTES = 4864208896

EXIT_PRECOND, EXIT_CHECK, EXIT_GUARD, EXIT_ENV = 1, 2, 3, 4
TIERS = ("text", "thin", "image", "error")
EN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]+")
CJK_RE = re.compile(r"[一-鿿]")
REL_RE = re.compile(r"(20\d\d年/.*)$")
TIMEOUT_PROBE = 90
TIMEOUT_TEXT = 300
BLOCK = 8 << 20


class _Timeout(BaseException):
    """单篇超时。继承 BaseException，避免被 pypdf 内部的 except Exception 吞掉。"""


# ----------------------------------------------------------------------------- 小工具

def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def say(msg: str) -> None:
    try:
        print(msg, flush=True)
    except BrokenPipeError:  # 输出被 head/tail 截断时不要中断工作
        try:
            sys.stdout = open(os.devnull, "w")
        except OSError:
            pass


def die(msg: str, code: int = EXIT_PRECOND) -> None:
    print(f"\n✖ {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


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
    """元数据和数据库里存的是本机绝对路径；统一换成从「20xx年/」起的相对路径。"""
    m = REL_RE.search(fp or "")
    return m.group(1) if m else (fp or "")


def ro_uri(path: Path) -> str:
    return "file:" + quote(str(path)) + "?mode=ro&immutable=1"


def gb(n: float) -> str:
    return f"{n / 1e9:.2f} GB"


def natural_key(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def acquire_lock(path: Path, what: str) -> None:
    """同一件事只允许一个进程在跑。锁文件里记着进程号；进程不在了就接手。"""
    import atexit
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            pid = int(path.read_text().strip() or "0")
        except Exception:
            pid = 0
        alive = False
        if pid and pid != os.getpid():
            try:
                os.kill(pid, 0)
                alive = True
            except ProcessLookupError:
                alive = False
            except PermissionError:
                alive = True
        if alive:
            die(f"{what}已经有一个进程在跑（进程号 {pid}）。不要重复启动；等它跑完，或用 tail 看它的日志。")
    path.write_text(str(os.getpid()))

    def _release():
        try:
            if path.exists() and path.read_text().strip() == str(os.getpid()):
                path.unlink()
        except Exception:
            pass
    atexit.register(_release)


# ----------------------------------------------------------------------------- 受保护文件

def stat_sig(rel: str) -> dict:
    try:
        st = (LIB_ROOT / rel).stat()
        return {"exists": True, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    except FileNotFoundError:
        return {"exists": False}


def guard_record() -> dict:
    path = WORK / "guard_baseline.json"
    if path.exists():
        return read_json(path)
    base = {"recorded_at": now_iso(), "tool": TOOL, "files": {rel: stat_sig(rel) for rel in PROTECTED}}
    write_json(path, base)
    return base


def guard_check(where: str = "") -> None:
    path = WORK / "guard_baseline.json"
    if not path.exists():
        guard_record()
        return
    base = read_json(path)
    bad = [(rel, sig, stat_sig(rel)) for rel, sig in base["files"].items() if stat_sig(rel) != sig]
    if bad:
        for rel, a, b in bad:
            print(f"  ✖ {rel}: 基线 {a} → 现在 {b}", file=sys.stderr)
        die(f"受保护文件被改动（{where}）。立即停止，不要再运行任何命令，把这段输出原样交给 Claude。", EXIT_GUARD)


def expect_frozen_state() -> None:
    """正式运行时，核对三件套与 OCR 快照的大小仍是 2026-11-10 核验过的冻结状态。"""
    if TEST_MODE:
        return
    bad = []
    for rel, size in EXPECT_SIZES.items():
        cur = stat_sig(rel)
        if not cur.get("exists") or cur["size"] != size:
            bad.append(f"{rel}: 应为 {size:,} 字节，现在 {cur}")
    if bad:
        die("这些文件与 2026-11-10 的记录不一致，不能继续：\n  " + "\n  ".join(bad) + "\n停下，把这段输出交给 Claude。", EXIT_CHECK)


# ----------------------------------------------------------------------------- PDF 读取（与 rag_system/pdf_processor.py 同一套规则）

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


def _alarm(seconds: int):
    def handler(signum, frame):
        raise _Timeout()
    old = signal.signal(signal.SIGALRM, handler)
    signal.alarm(seconds)
    return old


def _alarm_off(old) -> None:
    signal.alarm(0)
    signal.signal(signal.SIGALRM, old)


_IMAGE_PRODUCERS = ("aspose", "foxit", "solid", "pdfcreator")
_GARBLED = re.compile(r"^[A-Za-z0-9]{40,}$")


def clean_text(text: str) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"^\s*\d+\s*$", "", text, flags=re.MULTILINE)
    text = text.replace("​", "").replace("﻿", "")
    return text.strip()


def filter_garbled(text: str) -> str:
    keep = []
    for line in text.split("\n"):
        line = line.strip()
        if not line or _GARBLED.match(line):
            continue
        if re.search(r"[一-鿿]", line) or re.search(r"[a-zA-Z]{3,}", line):
            keep.append(line)
    return "\n".join(keep)


def image_like(producer: str, first3_raw: list) -> bool:
    if any(p in producer for p in _IMAGE_PRODUCERS):
        return True
    readable = total = 0
    for t in first3_raw:
        total += len(t)
        readable += len(re.findall(r"[一-鿿]", t))
        readable += len(re.findall(r"[a-zA-Z]{3,}", t))
    return total > 50 and readable / total < 0.1


def assemble_full_text(pages: list, is_image: bool) -> str:
    """与旧流程一致：逐页清理后用换行连接；图片型再过滤乱码行。"""
    full = "\n".join(pages)
    return filter_garbled(full) if is_image else full


def _plumber_pages(abs_path: Path) -> list:
    try:
        import pdfplumber
    except Exception:
        return []
    out = []
    try:
        with pdfplumber.open(str(abs_path)) as pdf:
            for page in pdf.pages:
                try:
                    out.append(clean_text(page.extract_text() or ""))
                except Exception:
                    out.append("")
    except Exception:
        return []
    return out


def examine(pypdf, abs_path: Path, want_text: bool):
    """返回 (info, text)。info 是前 3 页的体检数字；text 只在 want_text 时给出（逐页清理后的文字）。"""
    info = {"pdf_ok": False, "pdf_error": "", "encrypted": False, "pages": 0, "text_chars_p1_3": 0,
            "en_words_p1": 0, "en_words_p1_3": 0, "cjk_chars_p1_3": 0}
    text = None
    text_state = "skipped" if not want_text else "error"
    old = _alarm(TIMEOUT_TEXT if want_text else TIMEOUT_PROBE)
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
        raw = []
        for i in range(min(3, n)):
            try:
                raw.append(reader.pages[i].extract_text() or "")
            except Exception:
                raw.append("")
        p1 = raw[0] if raw else ""
        allt = "\n".join(raw)
        info["text_chars_p1_3"] = len(re.sub(r"\s+", "", allt))
        info["en_words_p1"] = len(EN_WORD_RE.findall(p1))
        info["en_words_p1_3"] = len(EN_WORD_RE.findall(allt))
        info["cjk_chars_p1_3"] = len(CJK_RE.findall(allt))
        info["pdf_ok"] = n > 0
        if n == 0:
            info["pdf_error"] = "no_pages"
        if want_text and n > 0:
            first3 = list(raw)
            try:
                for i in range(3, n):
                    try:
                        raw.append(reader.pages[i].extract_text() or "")
                    except Exception:
                        raw.append("")
                producer = ""
                try:
                    producer = ((reader.metadata or {}).get("/Producer") or "").lower()
                except Exception:
                    producer = ""
                is_image = image_like(producer, first3)
                pages = [clean_text(t) for t in raw]
                extractor = "pypdf"
                if len(assemble_full_text(pages, is_image).strip()) < 50 and not is_image:
                    alt = _plumber_pages(abs_path)
                    if len("\n".join(alt).strip()) >= 50:
                        pages, extractor = alt, "pdfplumber"
                text = {"pages": pages, "is_image": bool(is_image), "extractor": extractor}
                text_state = "ok"
            except _Timeout:
                text_state = "timeout"
    except _Timeout:
        info["pdf_error"] = info["pdf_error"] or "timeout"
        if want_text:
            text_state = "timeout"
    except Exception as e:  # noqa: BLE001
        info["pdf_error"] = f"{type(e).__name__}: {str(e)[:120]}"
    finally:
        _alarm_off(old)
    return info, text, text_state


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


# ----------------------------------------------------------------------------- A 卡：scan

def load_meta_rows() -> list:
    rows = []
    for y in YEARS:
        p = LIB_ROOT / "output" / f"{y}_report_meta.jsonl"
        if not p.exists():
            die(f"找不到正式元数据 {p}")
        for r in read_jsonl(p):
            rows.append({"rel": to_rel(r["filepath"]), "year": y, "filename": r["filename"]})
    return rows


def db_rels() -> set:
    if not BACKUP_DB.exists():
        die(f"找不到 {BACKUP_DB}（用来判断哪些研报已有正文记录）。停下，告诉 Claude。")
    con = sqlite3.connect(ro_uri(BACKUP_DB), uri=True)
    try:
        return {to_rel(fp) for (fp,) in con.execute("SELECT filepath FROM reports")}
    finally:
        con.close()


def read_manifest() -> list:
    p = SCAN / "manifest.jsonl"
    if not p.exists():
        die("还没有清单；先运行 scan-plan")
    return read_jsonl(p)


def cmd_scan_plan(args) -> None:
    guard_record()
    guard_check("scan-plan 开始")
    mpath = SCAN / "manifest.jsonl"
    if mpath.exists():
        plan = read_json(SCAN / "plan.json")
        say(f"✓ 清单已存在（{plan['total']:,} 篇，{plan['shards']} 片，{plan['created_at']}）。不重建。下一步：各片运行 scan --shard k")
        return
    n_shards = int(args.shards)
    meta = load_meta_rows()
    indb = db_rels()
    seen, rows, missing, dup_rel = set(), [], [], 0
    say(f"  元数据 {len(meta):,} 行；逐个确认文件在磁盘上（U 盘上要几分钟）…")
    for i, r in enumerate(meta, 1):
        if i % 5000 == 0:
            say(f"    {i:,}/{len(meta):,}")
        if r["rel"] in seen:
            dup_rel += 1
            continue
        seen.add(r["rel"])
        p = LIB_ROOT / r["rel"]
        try:
            size = p.stat().st_size
        except OSError:
            missing.append(r["rel"])
            continue
        rows.append({"rel": r["rel"], "year": r["year"], "size": size, "in_db": r["rel"] in indb,
                     "need_text": r["rel"] not in indb})
    if args.sample:
        rnd = random.Random(20261110)
        a = [r for r in rows if r["need_text"]]
        b = [r for r in rows if not r["need_text"]]
        k = int(args.sample)
        rows = rnd.sample(a, min(k // 2, len(a))) + rnd.sample(b, min(k - k // 2, len(b)))
    # 分片：先发需要抽正文的（大的先发），再发其余的，轮流分给各片，使各片工作量接近
    for group in (True, False):
        part = sorted([r for r in rows if r["need_text"] == group], key=lambda r: (-r["size"], r["rel"]))
        for i, r in enumerate(part):
            r["shard"] = i % n_shards + 1
    rows.sort(key=lambda r: (r["shard"], not r["need_text"], natural_key(r["rel"])))
    for i, r in enumerate(rows, 1):
        r["seq"] = i
    SCAN.mkdir(parents=True, exist_ok=True)
    tmp = mpath.with_name(mpath.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, mpath)
    per = {}
    for k in range(1, n_shards + 1):
        part = [r for r in rows if r["shard"] == k]
        per[str(k)] = {"total": len(part), "need_text": sum(1 for r in part if r["need_text"]),
                       "bytes": sum(r["size"] for r in part)}
    plan = {"tool": TOOL, "created_at": now_iso(), "shards": n_shards, "total": len(rows),
            "need_text": sum(1 for r in rows if r["need_text"]), "in_db": sum(1 for r in rows if r["in_db"]),
            "bytes": sum(r["size"] for r in rows), "missing_on_disk": missing, "duplicate_meta_rows": dup_rel,
            "per_shard": per, "sample": bool(args.sample)}
    write_json(SCAN / "plan.json", plan)
    guard_check("scan-plan 结束")
    say(f"✓ 清单完成：{plan['total']:,} 篇（需要抽正文 {plan['need_text']:,}，库里已有记录 {plan['in_db']:,}），"
        f"共 {gb(plan['bytes'])}，分 {n_shards} 片")
    for k, v in per.items():
        say(f"  第 {k} 片：{v['total']:,} 篇，其中抽正文 {v['need_text']:,}，{gb(v['bytes'])}")
    if missing:
        say(f"提醒：元数据里有 {len(missing)} 个文件磁盘上找不到，已跳过（清单在 plan.json 的 missing_on_disk）")
    if dup_rel:
        say(f"提醒：元数据里有 {dup_rel} 行路径重复，只取第一行")
    say("下一步：各片分别运行 scan --shard k")


def load_rows(path: Path, repair: bool) -> tuple:
    """返回 (rel→row, 坏行数)。repair=True 时去掉中断时写坏的行。同一 rel 多行时取最后一行。"""
    rows, bad, good = {}, 0, []
    if not path.exists():
        return rows, 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
                obj["rel"]
            except Exception:
                bad += 1
                continue
            good.append(s)
            rows[obj["rel"]] = obj
    if bad and repair:
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for s in good:
                f.write(s + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    return rows, bad


def text_md5(pages: list, is_image: bool) -> str:
    return hashlib.md5(assemble_full_text(pages, is_image).encode("utf-8")).hexdigest()


def _line_ok(s: str) -> bool:
    try:
        json.loads(s)["rel"]
        return True
    except Exception:
        return False


def repair_jsonl(path: Path) -> int:
    """流式检查一个 JSONL 文件，去掉中断时写坏的行；返回坏行数。不把内容留在内存里。"""
    if not path.exists():
        return 0
    bad = 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if s and not _line_ok(s):
                bad += 1
    if bad:
        tmp = path.with_name(path.name + ".tmp")
        with open(path, encoding="utf-8", errors="replace") as f, open(tmp, "w", encoding="utf-8") as g:
            for line in f:
                s = line.strip()
                if s and _line_ok(s):
                    g.write(s + "\n")
            g.flush()
            os.fsync(g.fileno())
        os.replace(tmp, path)
    return bad


def text_rels(path: Path) -> set:
    """流式读正文文件，只取每行的 rel。"""
    rels = set()
    if path.exists():
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if s:
                    try:
                        rels.add(json.loads(s)["rel"])
                    except Exception:
                        pass
    return rels


def text_index(path: Path) -> tuple:
    """流式读正文文件，返回 (rel → {chars, uid, md5, pages}, 坏行数)。同一 rel 多行时取最后一行。"""
    idx, bad = {}, 0
    if not path.exists():
        return idx, 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            try:
                t = json.loads(s)
                idx[t["rel"]] = {"chars": t["chars"], "uid": t["uid"], "pages": len(t["pages"]),
                                 "md5": text_md5(t["pages"], t["is_image"])}
            except Exception:
                bad += 1
    return idx, bad


def scan_one(r: dict, pypdf):
    rel = r["rel"]
    abs_path = LIB_ROOT / rel
    row = {"rel": rel, "filename": os.path.basename(rel), "year": r["year"], "shard": r["shard"], "seq": r["seq"],
           "in_db": r["in_db"], "need_text": r["need_text"], "manifest_size": r["size"]}
    if not abs_path.exists():
        row.update(missing=True, pdf_ok=False, pdf_error="missing", tier="error", lang="none",
                   text_status="error", text_chars=0, tool=TOOL, at=now_iso())
        return row, None
    row["size"] = abs_path.stat().st_size
    row["sha256"] = sha256_file(abs_path)
    row["uid"] = row["sha256"][:16]
    row["eof_ok"] = eof_ok(abs_path)
    info, text, state = examine(pypdf, abs_path, r["need_text"])
    row.update(info)
    row["tier"] = tier_of(info)
    row["lang"] = lang_of(info)
    trow = None
    row["text_status"], row["text_chars"] = state, 0
    if text is not None:
        full = assemble_full_text(text["pages"], text["is_image"])
        row["text_pages"] = len(text["pages"])
        row["is_image_flag"] = text["is_image"]
        row["extractor"] = text["extractor"]
        if not full.strip():
            row["text_status"] = "empty"
        else:
            row["text_chars"] = len(full)
            row["text_md5"] = hashlib.md5(full.encode("utf-8")).hexdigest()
            trow = {"rel": rel, "uid": row["uid"], "sha256": row["sha256"], "chars": len(full),
                    "is_image": text["is_image"], "extractor": text["extractor"], "pages": text["pages"]}
    row["tool"] = TOOL
    row["at"] = now_iso()
    return row, trow


def cmd_scan(args) -> None:
    manifest = read_manifest()
    k = int(args.shard)
    rows = [r for r in manifest if r["shard"] == k]
    if not rows:
        die(f"第 {k} 片没有条目")
    acquire_lock(SCAN / f"shard_{k}.lock", f"第 {k} 片")
    guard_check(f"scan 第 {k} 片开始")
    pypdf = need_pypdf()
    out = SCAN / f"shard_{k}.jsonl"
    tout = SCAN / f"text_{k}.jsonl"
    tbad = repair_jsonl(tout)
    done, bad = load_rows(out, repair=True)
    trels = text_rels(tout)
    orphans = [rel for rel, v in done.items() if v.get("text_status") == "ok" and rel not in trels]
    if orphans:  # 记录在、正文丢了（比如断电时没写完）：把这些记录去掉，重做
        for rel in orphans:
            del done[rel]
        tmp = out.with_name(out.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for v in done.values():
                f.write(json.dumps(v, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, out)
    if bad or tbad or orphans:
        say(f"  · 去掉了 {bad + tbad} 行中断时写坏的记录、{len(orphans)} 条正文没写完的记录，续跑")
    todo = [r for r in rows if r["rel"] not in done]
    if args.limit:
        todo = todo[: int(args.limit)]
    budget = float(args.minutes) * 60 if args.minutes else None
    say(f"第 {k} 片：共 {len(rows):,} 篇，已完成 {len(done):,}，本次最多处理 {len(todo):,}"
        + (f"，限时 {args.minutes} 分钟" if budget else ""))
    t0 = time.time()
    tiers, n = Counter(), 0
    with open(out, "a", encoding="utf-8") as fh, open(tout, "a", encoding="utf-8") as th:
        for i, r in enumerate(todo, 1):
            row, trow = scan_one(r, pypdf)
            if trow is not None:
                th.write(json.dumps(trow, ensure_ascii=False) + "\n")
                th.flush()
                os.fsync(th.fileno())
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
            tiers[row["tier"]] += 1
            n = i
            if i % 25 == 0 or i == len(todo):
                el = time.time() - t0
                left = len(rows) - len(done) - i
                say(f"  [{k}] {len(done) + i:,}/{len(rows):,}  text {tiers['text']} · thin {tiers['thin']} · image {tiers['image']} · "
                    f"error {tiers['error']}  用时 {el / 60:.1f} 分，本片约剩 {el / i * left / 60:.0f} 分")
            if i % 200 == 0:
                guard_check(f"scan 第 {k} 片进行中")
            if budget and time.time() - t0 > budget:
                break
    guard_check(f"scan 第 {k} 片结束")
    done2, _ = load_rows(out, repair=False)
    left = len(rows) - sum(1 for r in rows if r["rel"] in done2)
    if left == 0:
        write_json(SCAN / f"shard_{k}.done.json", {"shard": k, "at": now_iso(), "total": len(rows),
                                                   "tiers": dict(Counter(v["tier"] for v in done2.values()))})
        say(f"✓ 第 {k} 片跑完（{len(rows):,} 篇）。下一步：scan-check --shard {k}")
    else:
        say(f"· 第 {k} 片本次处理 {n} 篇，还差 {left:,} 篇；再运行同一条 scan 命令续跑。")


def check_scan_shard(k: int, pypdf, sample_n: int = 3) -> dict:
    manifest = [r for r in read_manifest() if r["shard"] == k]
    rows, bad = load_rows(SCAN / f"shard_{k}.jsonl", repair=False)
    texts, tbad = text_index(SCAN / f"text_{k}.jsonl")
    errors, notes = [], []
    if bad or tbad:
        errors.append(f"结果文件里有 {bad + tbad} 行坏记录；再运行一次 scan --shard {k} 修复")
    missing = [r["rel"] for r in manifest if r["rel"] not in rows]
    if missing:
        errors.append(f"还差 {len(missing)} 篇没跑")
    tiers = Counter()
    for r in manifest:
        v = rows.get(r["rel"])
        if not v:
            continue
        tiers[v.get("tier")] += 1
        if v.get("missing"):
            notes.append(f"文件不见了：{v['rel']}")
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", v.get("sha256", "")) or v.get("uid") != v.get("sha256", "")[:16]:
            errors.append(f"sha256 字段不对：{v['rel']}")
        if v.get("tier") not in TIERS:
            errors.append(f"分档字段不对：{v['rel']}")
        if v.get("size") != r["size"]:
            notes.append(f"文件大小与清单不同（清单后被改过？）：{v['rel']}")
        st = v.get("text_status")
        if r["need_text"]:
            if st == "ok":
                t = texts.get(v["rel"])
                if not t:
                    errors.append(f"有正文记录但正文文件里找不到：{v['rel']}（再运行一次 scan --shard {k} 会自动重做）")
                elif t["chars"] != v.get("text_chars") or t["uid"] != v.get("uid") or t["md5"] != v.get("text_md5"):
                    errors.append(f"正文与记录对不上：{v['rel']}")
            elif st not in ("empty", "timeout", "error"):
                errors.append(f"正文状态字段不对：{v['rel']}")
        elif st != "skipped":
            errors.append(f"不需要抽正文的文件却有正文状态：{v['rel']}")
    # 抽样复算
    rnd = random.Random(1000 + k)
    pool = [v for v in rows.values() if not v.get("missing") and v.get("pdf_ok")]
    resample = []
    for v in rnd.sample(pool, min(sample_n, len(pool))):
        p = LIB_ROOT / v["rel"]
        sha = sha256_file(p)
        info, _, _ = examine(pypdf, p, False)
        ok = sha == v["sha256"] and info["pages"] == v["pages"] and tier_of(info) == v["tier"]
        resample.append({"rel": v["rel"], "ok": ok})
        if not ok:
            errors.append(f"抽样复算不一致（sha256/页数/分档）：{v['rel']}")
    tpool = [v for v in rows.values() if v.get("text_status") == "ok" and v["rel"] in texts]
    for v in rnd.sample(tpool, min(2, len(tpool))):
        _, text, state = examine(pypdf, LIB_ROOT / v["rel"], True)
        ok = state == "ok" and text is not None and text_md5(text["pages"], text["is_image"]) == v["text_md5"]
        resample.append({"rel": v["rel"], "text_ok": ok})
        if not ok:
            errors.append(f"抽样重抽正文不一致：{v['rel']}")
    need = [rows[r["rel"]] for r in manifest if r["need_text"] and r["rel"] in rows]
    tstat = Counter(v.get("text_status") for v in need)
    for label, key in (("打不开的 PDF", lambda v: v.get("tier") == "error" and not v.get("missing")),
                       ("抽正文超时", lambda v: v.get("text_status") == "timeout"),
                       ("末尾没有 %%EOF", lambda v: v.get("eof_ok") is False)):
        hit = [v["rel"] for v in rows.values() if key(v)]
        if hit:
            notes.append(f"{label} {len(hit)} 篇，例：{hit[0]}")
    return {"shard": k, "at": now_iso(), "tool": TOOL, "total": len(manifest), "done": len(manifest) - len(missing),
            "tiers": dict(tiers), "need_text": len(need), "text_status": dict(tstat),
            "text_chars": sum(v.get("text_chars", 0) for v in need), "resample": resample,
            "errors": errors[:50], "n_errors": len(errors), "notes": notes, "ok": not errors}


def cmd_scan_check(args) -> None:
    k = int(args.shard)
    guard_check(f"scan-check 第 {k} 片")
    pypdf = need_pypdf()
    res = check_scan_shard(k, pypdf)
    write_json(SCAN / f"check_shard_{k}.json", res)
    for n in res["notes"]:
        say(f"提醒：{n}")
    if res["ok"]:
        say(f"✓ 第 {k} 片：{res['done']:,}/{res['total']:,} 篇，分档 {res['tiers']}；"
            f"抽正文 {res['need_text']:,} 篇 {res['text_status']}，共 {res['text_chars']:,} 字符")
    else:
        for e in res["errors"][:15]:
            print(f"  ✖ {e}", file=sys.stderr)
        die(f"第 {k} 片未通过（{res['n_errors']} 处）", EXIT_CHECK)


def cmd_scan_merge(args) -> None:
    guard_check("scan-merge 开始")
    plan = read_json(SCAN / "plan.json")
    manifest = read_manifest()
    allrows = {}
    for k in range(1, plan["shards"] + 1):
        cp = SCAN / f"check_shard_{k}.json"
        if not cp.exists() or not read_json(cp).get("ok"):
            die(f"第 {k} 片还没有通过 scan-check；先让它通过")
        rows, _ = load_rows(SCAN / f"shard_{k}.jsonl", repair=False)
        allrows.update(rows)
    lack = [r["rel"] for r in manifest if r["rel"] not in allrows]
    if lack:
        die(f"有 {len(lack)} 篇在清单里但没有结果；回到对应分片续跑")
    keep = ("rel", "year", "filename", "uid", "sha256", "size", "eof_ok", "pdf_ok", "pdf_error", "encrypted", "pages",
            "tier", "lang", "en_words_p1_3", "cjk_chars_p1_3", "in_db", "need_text", "text_status", "text_chars",
            "text_pages", "is_image_flag", "extractor", "shard")
    cat = WORK / "catalog_v2.jsonl"
    tmp = cat.with_name(cat.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for r in sorted(manifest, key=lambda r: natural_key(r["rel"])):
            v = allrows[r["rel"]]
            f.write(json.dumps({c: v.get(c) for c in keep}, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, cat)
    vals = list(allrows.values())
    by_sha = defaultdict(list)
    for v in vals:
        if v.get("sha256"):
            by_sha[v["sha256"]].append(v["rel"])
    dups = {s: sorted(v) for s, v in by_sha.items() if len(v) > 1}
    with open(WORK / "dup_sha256.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["uid", "copies", "files"])
        for sha, v in sorted(dups.items(), key=lambda kv: kv[1][0]):
            w.writerow([sha[:16], len(v), " || ".join(v)])
    ocr = [v for v in vals if v.get("need_text") and (v.get("tier") in ("image", "error") or v.get("text_chars", 0) < 500)]
    with open(WORK / "needs_ocr.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rel", "uid", "pages", "tier", "text_status", "text_chars", "pdf_error"])
        for v in sorted(ocr, key=lambda v: natural_key(v["rel"])):
            w.writerow([v["rel"], v.get("uid"), v.get("pages"), v.get("tier"), v.get("text_status"), v.get("text_chars"),
                        v.get("pdf_error")])
    cross = {"compared": 0, "sha_diff": [], "pages_diff": [], "tier_diff": []}
    if INTAKE_CATALOG.exists():
        for r in read_jsonl(INTAKE_CATALOG):
            rel = r.get("rel") or to_rel(r.get("filepath", ""))
            v = allrows.get(rel)
            if not v or not r.get("sha256"):
                continue
            cross["compared"] += 1
            if r["sha256"] != v.get("sha256"):
                cross["sha_diff"].append(rel)
            if "pages" in r and r["pages"] != v.get("pages"):
                cross["pages_diff"].append(rel)
            if "tier" in r and r["tier"] != v.get("tier"):
                cross["tier_diff"].append(rel)
    need = [v for v in vals if v.get("need_text")]
    table = Counter((v["year"], "需抽正文" if v["need_text"] else "库里已有记录", v.get("tier")) for v in vals)
    res = {"tool": TOOL, "at": now_iso(), "total": len(vals), "tiers": dict(Counter(v.get("tier") for v in vals)),
           "need_text": len(need), "text_status": dict(Counter(v.get("text_status") for v in need)),
           "text_ok_ge500": sum(1 for v in need if v.get("text_chars", 0) >= 500),
           "text_chars": sum(v.get("text_chars", 0) for v in need), "needs_ocr": len(ocr),
           "dup_groups": len(dups), "dup_extra_files": sum(len(v) - 1 for v in dups.values()),
           "eof_missing": sum(1 for v in vals if v.get("eof_ok") is False),
           "intake_cross": {k: (len(v) if isinstance(v, list) else v) for k, v in cross.items()},
           "intake_cross_examples": {k: v[:5] for k, v in cross.items() if isinstance(v, list)},
           "text_files_bytes": sum((SCAN / f"text_{k}.jsonl").stat().st_size for k in range(1, plan["shards"] + 1)
                                   if (SCAN / f"text_{k}.jsonl").exists())}
    write_json(WORK / "scan_merge.json", res)
    md = ["# 全库体检与补正文 · 汇总（G-022A）", "", f"生成：{res['at']} · 工具 {TOOL}", "",
          f"- 研报 {res['total']:,} 篇；分档 {res['tiers']}",
          f"- 需要抽正文 {res['need_text']:,} 篇：{res['text_status']}；其中正文 ≥500 字符 {res['text_ok_ge500']:,} 篇，共 {res['text_chars']:,} 字符",
          f"- 需要识别（图片版、打不开或正文不足 500 字符）{res['needs_ocr']:,} 篇，清单 needs_ocr.csv",
          f"- 内容完全相同的文件 {res['dup_groups']:,} 组，多出 {res['dup_extra_files']:,} 个，清单 dup_sha256.csv",
          f"- 末尾没有 %%EOF 的 {res['eof_missing']:,} 篇",
          f"- 与入库目录交叉核对 {cross['compared']:,} 篇：sha256 不同 {len(cross['sha_diff'])}，页数不同 {len(cross['pages_diff'])}，分档不同 {len(cross['tier_diff'])}",
          "", "| 年份 | 类别 | text | thin | image | error |", "|---|---|---:|---:|---:|---:|"]
    for y in YEARS:
        for kind in ("库里已有记录", "需抽正文"):
            md.append(f"| {y} | {kind} | " + " | ".join(str(table.get((y, kind, t), 0)) for t in TIERS) + " |")
    write_text(WORK / "scan_report.md", "\n".join(md) + "\n")
    guard_check("scan-merge 结束")
    say(f"✓ 汇总完成：{res['total']:,} 篇，分档 {res['tiers']}；抽到正文（≥500 字符）{res['text_ok_ge500']:,} 篇；"
        f"需要识别 {res['needs_ocr']:,} 篇；完全相同的文件 {res['dup_groups']:,} 组")
    if cross["sha_diff"] or cross["pages_diff"] or cross["tier_diff"]:
        say(f"提醒：与入库目录不一致 sha256 {len(cross['sha_diff'])} / 页数 {len(cross['pages_diff'])} / 分档 {len(cross['tier_diff'])}（见 scan_merge.json）")
    say(f"产出：{WORK}/catalog_v2.jsonl、dup_sha256.csv、needs_ocr.csv、scan_report.md")


# ----------------------------------------------------------------------------- B 卡：mig

def run_cmd(cmd: list, timeout: int = 900):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace")


def mig_done(step: str):
    p = MIG / f"step_{step}.json"
    if p.exists():
        d = read_json(p)
        if d.get("ok"):
            return d
    return None


def mig_need(step: str, hint: str) -> dict:
    d = mig_done(step)
    if not d:
        die(f"前一步还没完成；先运行 {hint}")
    return d


def _find_mount(out: bytes) -> str:
    try:
        pl = plistlib.loads(out[out.index(b"<?xml"):])
        for ent in pl.get("system-entities", []):
            if ent.get("mount-point"):
                return ent["mount-point"]
    except Exception:
        pass
    m = re.findall(r"(/Volumes/[^\t\r\n]+)", out.decode("utf-8", "replace"))
    return m[-1].strip() if m else ""


def image_mount(create_token: bool = False) -> Path:
    """挂载工作映像（已挂载时直接返回），并核对卷里的标记确实是本工具建的那个映像。"""
    if FAKE_MOUNT:
        p = Path(FAKE_MOUNT)
        p.mkdir(parents=True, exist_ok=True)
        return p
    if not IMAGE.exists():
        die("还没有工作映像；先运行 mig-image")
    rc, out, err = run_cmd(["hdiutil", "attach", str(IMAGE), "-nobrowse", "-plist"])
    mp = _find_mount(out) if rc == 0 else ""
    if not mp:
        rc2, out2, err2 = run_cmd(["hdiutil", "attach", str(IMAGE), "-nobrowse"])
        mp = _find_mount(out2) if rc2 == 0 else ""
        err = (err + " " + err2).strip()
    if not mp and os.path.ismount(f"/Volumes/{VOLNAME}"):
        mp = f"/Volumes/{VOLNAME}"
    if not mp or not os.path.ismount(mp):
        die(f"挂载工作映像失败：{err[:300]}\n停下，把这段输出交给 Claude。", EXIT_ENV)
    mp = Path(mp)
    tok_file, marker = MIG / "image_token.json", mp / ".dbv2_image.json"
    if create_token and not tok_file.exists():
        token = hashlib.sha256(os.urandom(16)).hexdigest()[:16]
        with open(marker, "w", encoding="utf-8") as f:
            json.dump({"token": token, "tool": TOOL, "at": now_iso()}, f)
            f.flush()
            os.fsync(f.fileno())
        write_json(tok_file, {"token": token, "at": now_iso()})
    if tok_file.exists():
        ok = False
        try:
            ok = read_json(marker).get("token") == read_json(tok_file)["token"]
        except Exception:
            ok = False
        if not ok:
            die(f"挂在 {mp} 的卷不是本工具建的工作映像（标记对不上）。停下，把这句话交给 Claude。", EXIT_ENV)
    write_json(MIG / "last_mount.json", {"mount": str(mp), "at": now_iso()})
    return mp


def copy_hashed(src: Path, dst: Path) -> dict:
    """边读边算 sha256 复制，再把目标读回核对。源文件只读打开。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    h, n, t0 = hashlib.sha256(), 0, time.time()
    tmp = dst.with_name(dst.name + ".part")
    with open(src, "rb") as fi, open(tmp, "wb") as fo:
        while True:
            b = fi.read(BLOCK)
            if not b:
                break
            fo.write(b)
            h.update(b)
            n += len(b)
            if n % (BLOCK * 64) == 0:
                say(f"    {src.name}: {n / 1e9:.1f} GB")
        fo.flush()
        os.fsync(fo.fileno())
    os.replace(tmp, dst)
    back = sha256_file(dst)
    return {"name": src.name, "bytes": n, "sha256": h.hexdigest(), "dest_sha256": back, "same": back == h.hexdigest(),
            "secs": round(time.time() - t0, 1)}


def cmd_mig_preflight(args) -> None:
    guard_record()
    guard_check("mig-preflight")
    expect_frozen_state()
    problems = []
    if not FAKE_MOUNT:
        if sys.platform != "darwin":
            problems.append("这一步要在 Mac 上运行")
        if not shutil.which("hdiutil"):
            problems.append("找不到 hdiutil")
    for name in TRIO:
        if not (RAG / name).exists():
            problems.append(f"找不到 rag_data/{name}")
    if not OCR_GZ.exists():
        problems.append(f"找不到 {OCR_GZ.name}")
    free = shutil.disk_usage(str(LIB_ROOT)).free
    if free < MIN_FREE_GB * 1e9:
        problems.append(f"U 盘剩余 {gb(free)}，少于需要的 {MIN_FREE_GB:.0f} GB")
    con = sqlite3.connect(":memory:")
    try:
        con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
    except Exception:
        problems.append("当前解释器的 SQLite 不支持 FTS5")
    res = {"ok": not problems, "at": now_iso(), "tool": TOOL, "free_bytes": free, "python": sys.version.split()[0],
           "sqlite": sqlite3.sqlite_version, "problems": problems,
           "sources": {name: stat_sig(f"rag_data/{name}") for name in TRIO}}
    write_json(MIG / "step_preflight.json", res)
    if problems:
        for p in problems:
            print(f"  ✖ {p}", file=sys.stderr)
        die("预检未通过", EXIT_CHECK)
    say(f"✓ 预检通过：U 盘剩余 {gb(free)}；SQLite {sqlite3.sqlite_version}；三件套与 OCR 快照的大小与记录一致。下一步：mig-image")


def cmd_mig_image(args) -> None:
    acquire_lock(MIG / "mig.lock", "B 卡的步骤")
    mig_need("preflight", "mig-preflight")
    guard_check("mig-image 开始")
    if mig_done("image"):
        mp = image_mount()
        say(f"✓ 工作映像已建好并通过大文件测试，挂在 {mp}。下一步：mig-copy")
        return
    WORK.mkdir(parents=True, exist_ok=True)
    MIG.mkdir(parents=True, exist_ok=True)
    if not FAKE_MOUNT and not IMAGE.exists():
        rc, out, err = run_cmd(["hdiutil", "create", "-type", "SPARSEBUNDLE", "-fs", "HFS+J", "-size", IMAGE_SIZE,
                                "-volname", VOLNAME, "-nospotlight", str(IMAGE)])
        if rc != 0 or not IMAGE.exists():
            die(f"创建工作映像失败：{err.strip()[:300]}\n停下，把这段输出交给 Claude。", EXIT_ENV)
    mp = image_mount(create_token=True)
    blocks = max(1, BIGFILE_MB // 8)
    want = blocks * BLOCK
    if shutil.disk_usage(str(LIB_ROOT)).free < want + 5e9:
        die("U 盘剩余空间不够做大文件测试")
    p = mp / "bigfile_test.bin"
    say(f"  大文件测试：写 {gb(want)} 到映像里，再整个读回核对（几分钟）…")
    block = os.urandom(BLOCK)
    h, t0 = hashlib.sha256(), time.time()
    with open(p, "wb") as f:
        for i in range(blocks):
            f.write(block)
            h.update(block)
            if (i + 1) % 64 == 0:
                say(f"    已写 {(i + 1) * BLOCK / 1e9:.1f} GB")
        f.flush()
        os.fsync(f.fileno())
    t1 = time.time()
    size = p.stat().st_size
    back = sha256_file(p)
    t2 = time.time()
    os.remove(p)  # 工具自己的测试文件，在工作映像里
    ok = size == want and back == h.hexdigest() and (size > 2 ** 32 or TEST_MODE)
    bands = IMAGE / "bands"
    biggest = max((f.stat().st_size for f in bands.iterdir() if not f.name.startswith("._")), default=0) if bands.exists() else 0
    res = {"ok": ok, "at": now_iso(), "tool": TOOL, "image": str(IMAGE), "mount": str(mp), "bigfile_bytes": size,
           "over_4gb": size > 2 ** 32, "sha_same": back == h.hexdigest(), "write_secs": round(t1 - t0, 1),
           "read_secs": round(t2 - t1, 1), "write_mb_s": round(size / 1e6 / max(0.1, t1 - t0)),
           "largest_band_bytes": biggest}
    write_json(MIG / "step_image.json", res)
    guard_check("mig-image 结束")
    if not ok:
        die(f"大文件测试没通过：{res}\n停下，把这段输出交给 Claude。", EXIT_CHECK)
    say(f"✓ 工作映像可用：写入 {gb(size)} 的单个文件并读回一致（写 {res['write_mb_s']} MB/s）；挂在 {mp}。下一步：mig-copy")


def cmd_mig_copy(args) -> None:
    acquire_lock(MIG / "mig.lock", "B 卡的步骤")
    mig_need("image", "mig-image")
    guard_check("mig-copy 开始")
    expect_frozen_state()
    if mig_done("merge"):
        say("✓ 三件套副本已复制并已合并，不再重复复制。下一步：mig-ocr")
        return
    mp = image_mount()
    prev = mig_done("copy")
    if prev and all((mp / "live" / f["name"]).exists() and (mp / "live" / f["name"]).stat().st_size == f["bytes"]
                    for f in prev["files"]):
        say("✓ 三件套副本已在映像里并核对过。下一步：mig-merge")
        return
    files = []
    for name in TRIO:
        src = RAG / name
        before = stat_sig(f"rag_data/{name}")
        say(f"  复制 {name}（{gb(before['size'])}）…")
        r = copy_hashed(src, mp / "live" / name)
        r["source_unchanged"] = stat_sig(f"rag_data/{name}") == before
        files.append(r)
    ok = all(f["same"] and f["source_unchanged"] for f in files)
    res = {"ok": ok, "at": now_iso(), "tool": TOOL, "dest": str(mp / "live"), "files": files}
    write_json(MIG / "step_copy.json", res)
    guard_check("mig-copy 结束")
    if not ok:
        die(f"复制核对没通过：{files}\n停下，把这段输出交给 Claude。", EXIT_CHECK)
    say("✓ 三件套已复制进映像，副本与原件 sha256 一致，原件大小与修改时间未变："
        + "；".join(f"{f['name']} {gb(f['bytes'])}" for f in files) + "。下一步：mig-merge")


def db_counts(con) -> dict:
    return {"reports": con.execute("SELECT count(*) FROM reports").fetchone()[0],
            "chunks": con.execute("SELECT count(*) FROM chunks").fetchone()[0],
            "pages": con.execute("PRAGMA page_count").fetchone()[0],
            "page_size": con.execute("PRAGMA page_size").fetchone()[0]}


def verify_db(con, label: str) -> dict:
    out = {}
    t = time.time()
    say(f"  {label}: quick_check …")
    out["quick_check"] = con.execute("PRAGMA quick_check").fetchone()[0]
    say(f"  {label}: integrity_check（最慢的一步，可能十几分钟）…")
    rows = [r[0] for r in con.execute("PRAGMA integrity_check")]
    out["integrity_check"] = "ok" if rows == ["ok"] else rows[:5]
    say(f"  {label}: 全文索引自检 …")
    try:
        con.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('integrity-check')")
        out["fts_check"] = "ok"
    except sqlite3.DatabaseError as e:
        out["fts_check"] = f"{type(e).__name__}: {str(e)[:160]}"
    out["secs"] = round(time.time() - t, 1)
    out["ok"] = out["quick_check"] == "ok" and out["integrity_check"] == "ok" and out["fts_check"] == "ok"
    return out


def to_delete_mode(con, db: Path) -> str:
    mode = con.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
    return mode


def cmd_mig_merge(args) -> None:
    acquire_lock(MIG / "mig.lock", "B 卡的步骤")
    mig_need("copy", "mig-copy")
    guard_check("mig-merge 开始")
    if mig_done("merge"):
        say("✓ 副本已合并并通过完整性检查。下一步：mig-ocr")
        return
    mp = image_mount()
    db = mp / "live" / "reports.db"
    con = sqlite3.connect(str(db), timeout=120, isolation_level=None)
    res = {"ok": False, "at": now_iso(), "tool": TOOL, "db": str(db)}
    try:
        res["journal_mode_before"] = con.execute("PRAGMA journal_mode").fetchone()[0]
        res["before"] = db_counts(con)
        say(f"  合并前：{res['before']}")
        if res["journal_mode_before"] == "wal":
            say("  合并 WAL …")
            res["checkpoint"] = list(con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
        res["after"] = db_counts(con)
        res["file_bytes"] = db.stat().st_size
        res["size_matches_header"] = res["file_bytes"] == res["after"]["pages"] * res["after"]["page_size"]
        res["verify"] = verify_db(con, "副本")
        res["journal_mode_after"] = to_delete_mode(con, db)
    finally:
        con.close()
    wal = db.with_name(db.name + "-wal")
    res["wal_left_bytes"] = wal.stat().st_size if wal.exists() else 0
    res["matches_record"] = TEST_MODE or all(res["after"][k] == v for k, v in EXPECT_LIVE.items())
    res["ok"] = bool(res["verify"]["ok"] and res["size_matches_header"] and res["before"]["reports"] == res["after"]["reports"]
                     and res["before"]["chunks"] == res["after"]["chunks"] and res["journal_mode_after"] == "delete"
                     and res["wal_left_bytes"] == 0 and res.get("checkpoint", [0])[0] == 0 and res["matches_record"])
    write_json(MIG / "step_merge.json", res)
    guard_check("mig-merge 结束")
    if not res["ok"]:
        die(f"合并或检查没通过：{json.dumps(res, ensure_ascii=False)}\n停下，把这段输出交给 Claude。", EXIT_CHECK)
    say(f"✓ 副本已合并：{res['after']['reports']:,} 篇、{res['after']['chunks']:,} 个切片、{gb(res['file_bytes'])}；"
        f"quick_check、integrity_check、全文索引自检都是 ok（用时 {res['verify']['secs'] / 60:.1f} 分）。下一步：mig-ocr")


def cmd_mig_ocr(args) -> None:
    acquire_lock(MIG / "mig.lock", "B 卡的步骤")
    mig_need("merge", "mig-merge")
    guard_check("mig-ocr 开始")
    if mig_done("ocr"):
        say("✓ OCR 快照已解压并通过完整性检查。下一步：mig-inventory")
        return
    mp = image_mount()
    dst = mp / "ocr" / "reports_ocr.db"
    dst.parent.mkdir(parents=True, exist_ok=True)
    res = {"ok": False, "at": now_iso(), "tool": TOOL, "db": str(dst)}
    if not dst.exists():
        say(f"  解压 {OCR_GZ.name} 到映像（约 4.9 GB，几分钟）…")
        tmp = dst.with_name(dst.name + ".part")
        n, t0 = 0, time.time()
        with gzip.open(OCR_GZ, "rb") as g, open(tmp, "wb") as f:
            while True:
                b = g.read(BLOCK)
                if not b:
                    break
                f.write(b)
                n += len(b)
                if n % (BLOCK * 64) == 0:
                    say(f"    {n / 1e9:.1f} GB")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dst)
        res["gunzip_secs"] = round(time.time() - t0, 1)
    res["file_bytes"] = dst.stat().st_size
    con = sqlite3.connect(str(dst), timeout=120, isolation_level=None)
    try:
        res["journal_mode_before"] = con.execute("PRAGMA journal_mode").fetchone()[0]
        res["counts"] = db_counts(con)
        res["size_matches_header"] = res["file_bytes"] == res["counts"]["pages"] * res["counts"]["page_size"]
        res["verify"] = verify_db(con, "OCR 快照")
        res["journal_mode_after"] = to_delete_mode(con, dst)
    finally:
        con.close()
    res["matches_record"] = TEST_MODE or res["file_bytes"] == EXPECT_OCR_BYTES
    res["ok"] = bool(res["verify"]["ok"] and res["size_matches_header"] and res["journal_mode_after"] == "delete"
                     and res["matches_record"])
    write_json(MIG / "step_ocr.json", res)
    guard_check("mig-ocr 结束")
    if not res["ok"]:
        die(f"OCR 快照检查没通过：{json.dumps(res, ensure_ascii=False)}\n停下，把这段输出交给 Claude。", EXIT_CHECK)
    say(f"✓ OCR 快照已解压：{res['counts']['reports']:,} 篇、{res['counts']['chunks']:,} 个切片、{gb(res['file_bytes'])}；"
        f"三项检查都是 ok。下一步：mig-inventory")


def side_inventory(db: Path, label: str) -> dict:
    con = sqlite3.connect(ro_uri(db), uri=True)
    try:
        schema = {}
        for name, typ in con.execute("SELECT name, type FROM sqlite_master WHERE type IN ('table','view') ORDER BY name"):
            try:
                schema[name] = [r[1] for r in con.execute(f"PRAGMA table_info('{name}')")]
            except sqlite3.DatabaseError:
                schema[name] = []
        extra = {"indexes": [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index' ORDER BY name")],
                 "triggers": [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='trigger' ORDER BY name")]}
        cols = schema.get("reports", [])
        want = ["id", "filepath", "year", "date", "page_count", "text_length", "is_image_pdf", "has_summary",
                "processed_at", "summary_at", "full_text", "summary"]
        sel = ", ".join(c if c in cols else f"NULL AS {c}" for c in want)
        reports, n = {}, 0
        say(f"  {label}: 读 reports 表（含正文长度与指纹）…")
        for row in con.execute(f"SELECT {sel} FROM reports"):
            d = dict(zip(want, row))
            ft, sm = d.pop("full_text") or "", d.pop("summary") or ""
            d["ft_len"] = len(ft)
            d["ft_md5"] = hashlib.md5(ft.encode("utf-8")).hexdigest() if ft else ""
            d["sm_len"] = len(sm)
            d["sm_md5"] = hashlib.md5(sm.encode("utf-8")).hexdigest() if sm else ""
            d["raw_path_ok"] = bool(REL_RE.search(d["filepath"] or ""))
            reports[to_rel(d.pop("filepath"))] = d
            n += 1
            if n % 5000 == 0:
                say(f"    {n:,} 篇")
        say(f"  {label}: 统计切片 …")
        chunks, m = {}, 0
        for rid, ln, off in con.execute("SELECT report_id, length(text), char_offset FROM chunks"):
            c = chunks.get(rid)
            if c is None:
                c = chunks[rid] = {"n": 0, "chars": 0, "cover": 0}
            c["n"] += 1
            c["chars"] += ln or 0
            c["cover"] = max(c["cover"], (off or 0) + (ln or 0))
            m += 1
            if m % 200000 == 0:
                say(f"    {m:,} 个切片")
        ids = {d["id"] for d in reports.values()}
        orphan = sum(v["n"] for rid, v in chunks.items() if rid not in ids)
        counts = db_counts(con)
    finally:
        con.close()
    for d in reports.values():
        c = chunks.get(d["id"], {"n": 0, "chars": 0, "cover": 0})
        d["ch_n"], d["ch_chars"], d["ch_cover"] = c["n"], c["chars"], c["cover"]
    return {"schema": schema, "extra": extra, "reports": reports, "counts": counts, "orphan_chunks": orphan}


def cmd_mig_inventory(args) -> None:
    acquire_lock(MIG / "mig.lock", "B 卡的步骤")
    mig_need("ocr", "mig-ocr")
    guard_check("mig-inventory 开始")
    mp = image_mount()
    t0 = time.time()
    live = side_inventory(mp / "live" / "reports.db", "现库副本")
    ocr = side_inventory(mp / "ocr" / "reports_ocr.db", "OCR 快照")
    L, O = live["reports"], ocr["reports"]
    rels = sorted(set(L) | set(O), key=natural_key)
    agg = Counter()
    fields = ["rel", "year", "in_live", "in_ocr", "id_live", "id_ocr", "ft_len_live", "ft_len_ocr", "text_same",
              "text_length_live", "text_length_ocr", "ch_n_live", "ch_n_ocr", "ch_chars_live", "ch_chars_ocr",
              "ch_cover_live", "ch_cover_ocr", "is_image_live", "is_image_ocr", "sm_len_live", "sm_len_ocr",
              "summary_same", "processed_at_live", "processed_at_ocr", "case"]
    MIG.mkdir(parents=True, exist_ok=True)
    with open(MIG / "inventory_reports.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for rel in rels:
            a, b = L.get(rel), O.get(rel)
            la, lb = (a or {}).get("ft_len", 0), (b or {}).get("ft_len", 0)
            if a and not b:
                case = "只在现库"
            elif b and not a:
                case = "只在快照"
            elif la == 0 and lb == 0:
                case = "两边都没有正文"
            elif la > 0 and lb == 0:
                case = "只有现库有正文"
            elif lb > 0 and la == 0:
                case = "只有快照有正文"
            elif a["ft_md5"] == b["ft_md5"]:
                case = "正文相同"
            elif lb > la:
                case = "快照更长"
            elif la > lb:
                case = "现库更长"
            else:
                case = "等长但不同"
            agg["case:" + case] += 1
            y = (a or b).get("year") or ""
            agg[f"year:{y}:{case}"] += 1
            for tag, d in (("live", a), ("ocr", b)):
                if not d:
                    continue
                if d["ft_len"] > 0 and d["ch_n"] == 0:
                    agg[f"{tag}:有正文但没有切片"] += 1
                elif d["ft_len"] > 0 and d["ch_cover"] < d["ft_len"] - 250:
                    agg[f"{tag}:切片没盖满正文"] += 1
                if d["ft_len"] == 0 and d["ch_n"] > 0:
                    agg[f"{tag}:有切片但没有正文"] += 1
                if d["sm_len"] > 0:
                    agg[f"{tag}:有摘要"] += 1
                if d["is_image_pdf"]:
                    agg[f"{tag}:标为图片版"] += 1
                if d["ft_len"] >= 500:
                    agg[f"{tag}:正文≥500字符"] += 1
                if not d["raw_path_ok"]:
                    agg[f"{tag}:路径不在年份目录下"] += 1
            if a and b:
                if a["id"] != b["id"]:
                    agg["同一文件两边编号不同"] += 1
                if a["sm_len"] and b["sm_len"] and a["sm_md5"] != b["sm_md5"]:
                    agg["两边摘要不同"] += 1
                if b["sm_len"] and not a["sm_len"]:
                    agg["只有快照有摘要"] += 1
                if a["sm_len"] and not b["sm_len"]:
                    agg["只有现库有摘要"] += 1
            w.writerow({"rel": rel, "year": y, "in_live": int(bool(a)), "in_ocr": int(bool(b)),
                        "id_live": (a or {}).get("id"), "id_ocr": (b or {}).get("id"), "ft_len_live": la, "ft_len_ocr": lb,
                        "text_same": int(bool(a and b and la and a["ft_md5"] == b["ft_md5"])),
                        "text_length_live": (a or {}).get("text_length"), "text_length_ocr": (b or {}).get("text_length"),
                        "ch_n_live": (a or {}).get("ch_n"), "ch_n_ocr": (b or {}).get("ch_n"),
                        "ch_chars_live": (a or {}).get("ch_chars"), "ch_chars_ocr": (b or {}).get("ch_chars"),
                        "ch_cover_live": (a or {}).get("ch_cover"), "ch_cover_ocr": (b or {}).get("ch_cover"),
                        "is_image_live": (a or {}).get("is_image_pdf"), "is_image_ocr": (b or {}).get("is_image_pdf"),
                        "sm_len_live": (a or {}).get("sm_len"), "sm_len_ocr": (b or {}).get("sm_len"),
                        "summary_same": int(bool(a and b and a["sm_len"] and a["sm_md5"] == b["sm_md5"])),
                        "processed_at_live": (a or {}).get("processed_at"), "processed_at_ocr": (b or {}).get("processed_at"),
                        "case": case})
    schema_diff = {}
    for t in sorted(set(live["schema"]) | set(ocr["schema"])):
        ca, cb = live["schema"].get(t), ocr["schema"].get(t)
        if ca != cb:
            schema_diff[t] = {"live": ca, "ocr": cb}
    res = {"ok": True, "at": now_iso(), "tool": TOOL, "secs": round(time.time() - t0, 1),
           "live": {"counts": live["counts"], "orphan_chunks": live["orphan_chunks"], "extra": live["extra"]},
           "ocr": {"counts": ocr["counts"], "orphan_chunks": ocr["orphan_chunks"], "extra": ocr["extra"]},
           "reports_union": len(rels), "aggregates": dict(sorted(agg.items())), "schema_live": live["schema"],
           "schema_diff": schema_diff}
    write_json(MIG / "inventory.json", res)
    cases = {k[5:]: v for k, v in agg.items() if k.startswith("case:")}
    md = ["# 全文库合并与盘点（G-022B）", "", f"生成：{res['at']} · 工具 {TOOL} · 用时 {res['secs'] / 60:.1f} 分", "",
          "| | 现库副本（已合并 WAL） | OCR 快照（7-24） |", "|---|---:|---:|",
          f"| 研报 | {live['counts']['reports']:,} | {ocr['counts']['reports']:,} |",
          f"| 切片 | {live['counts']['chunks']:,} | {ocr['counts']['chunks']:,} |",
          f"| 页数 | {live['counts']['pages']:,} | {ocr['counts']['pages']:,} |",
          f"| 正文 ≥500 字符 | {agg.get('live:正文≥500字符', 0):,} | {agg.get('ocr:正文≥500字符', 0):,} |",
          f"| 有正文但没有切片 | {agg.get('live:有正文但没有切片', 0):,} | {agg.get('ocr:有正文但没有切片', 0):,} |",
          f"| 切片没盖满正文 | {agg.get('live:切片没盖满正文', 0):,} | {agg.get('ocr:切片没盖满正文', 0):,} |",
          f"| 标为图片版 | {agg.get('live:标为图片版', 0):,} | {agg.get('ocr:标为图片版', 0):,} |",
          f"| 有摘要 | {agg.get('live:有摘要', 0):,} | {agg.get('ocr:有摘要', 0):,} |",
          f"| 不属于任何研报的切片 | {live['orphan_chunks']:,} | {ocr['orphan_chunks']:,} |", "",
          f"两边合计 {len(rels):,} 篇，逐篇比较：", ""]
    md += [f"- {k}：{v:,}" for k, v in sorted(cases.items(), key=lambda kv: -kv[1])]
    md += ["", f"- 同一文件两边编号不同：{agg.get('同一文件两边编号不同', 0):,}",
           f"- 只有快照有摘要：{agg.get('只有快照有摘要', 0):,}；只有现库有摘要：{agg.get('只有现库有摘要', 0):,}；两边摘要不同：{agg.get('两边摘要不同', 0):,}",
           f"- 表结构差异：{'无' if not schema_diff else json.dumps(schema_diff, ensure_ascii=False)}", "",
           "逐篇明细（不含正文）：inventory_reports.csv；全部数字：inventory.json。"]
    write_text(MIG / "inventory_report.md", "\n".join(md) + "\n")
    write_json(MIG / "step_inventory.json", {"ok": True, "at": res["at"], "tool": TOOL})
    guard_check("mig-inventory 结束")
    say(f"✓ 盘点完成：现库 {live['counts']['reports']:,} 篇 / {live['counts']['chunks']:,} 切片；"
        f"快照 {ocr['counts']['reports']:,} 篇 / {ocr['counts']['chunks']:,} 切片；逐篇比较 {cases}")
    say(f"产出：{MIG}/inventory_report.md、inventory_reports.csv、inventory.json。下一步：mig-detach，然后回报。")


def cmd_mig_detach(args) -> None:
    guard_check("mig-detach")
    if FAKE_MOUNT:
        say("✓ 测试模式：没有真的映像，不用卸载。")
        return
    lm = MIG / "last_mount.json"
    mp = read_json(lm)["mount"] if lm.exists() else f"/Volumes/{VOLNAME}"
    if not os.path.ismount(mp):
        say("✓ 工作映像本来就没有挂载。")
        return
    try:
        same = read_json(Path(mp) / ".dbv2_image.json").get("token") == read_json(MIG / "image_token.json")["token"]
    except Exception:
        same = False
    if not same:
        die(f"{mp} 不是本工具建的工作映像，不卸载。停下，把这句话交给 Claude。", EXIT_ENV)
    rc, out, err = run_cmd(["hdiutil", "detach", mp])
    if rc != 0:
        die(f"卸载失败：{err.strip()[:200]}（可能有程序还开着映像里的文件；等一分钟再运行一次 mig-detach）", EXIT_ENV)
    say("✓ 工作映像已卸载（文件还在 U 盘上，下次用到会自动再挂）。")


# ----------------------------------------------------------------------------- 切片规则（与 rag_system/pdf_processor.py 的 chunk_text 逐行一致）

CHUNK_SIZE, CHUNK_OVERLAP, MIN_CHUNK = 1500, 200, 100
_SEPS = ("。", "！", "？", ".", "!", "?", "\n", "；", ";", "，", ",")


def _find_split_point(text: str, target_pos: int, search_range: int) -> int:
    for sep in _SEPS:
        start = max(0, target_pos - search_range)
        end = min(len(text), target_pos + search_range)
        region = text[start:end]
        offset = target_pos - start
        idx = region.find(sep, offset)
        if idx >= 0 and start + idx < target_pos + search_range:
            return start + idx + len(sep)
        idx = region.rfind(sep, 0, offset)
        if idx >= 0 and start + idx > target_pos - search_range:
            return start + idx + len(sep)
    return target_pos


def chunk_text(full_text: str) -> list:
    """返回 [(chunk_id, text, char_offset)]。"""
    if not full_text or len(full_text) < MIN_CHUNK:
        return [(0, full_text, 0)] if full_text else []
    chunks, start, cid, n = [], 0, 0, len(full_text)
    while start < n:
        end = start + CHUNK_SIZE
        if end >= n:
            remaining = full_text[start:]
            if len(remaining) >= MIN_CHUNK or not chunks:
                chunks.append((cid, remaining, start))
            else:
                c = chunks[-1]
                chunks[-1] = (c[0], c[1] + "\n" + remaining, c[2])
            break
        split_pos = _find_split_point(full_text, end, CHUNK_SIZE // 4)
        actual_end = split_pos if split_pos > start else end
        chunks.append((cid, full_text[start:actual_end], start))
        cid += 1
        start = actual_end - CHUNK_OVERLAP
    return chunks


def strip_garbled(page: str) -> str:
    """v2 规则：只去掉整行都是 40 个以上连续字母数字的乱码行，表格里的数字行保留。"""
    if not page:
        return page
    return "\n".join(ln for ln in page.split("\n") if not _GARBLED.match(ln.strip()))


def pages_v2(pages: list, is_image: bool) -> list:
    return [strip_garbled(p) for p in pages] if is_image else list(pages)


def rebuild_text(rows: list) -> str:
    """由切片拼回全文。rows = [(chunk_id, text, char_offset)]，按 chunk_id 排好序。接不上时返回 None。"""
    out, pos = [], 0
    for _, text, off in rows:
        if off > pos:
            return None
        out.append(text[pos - off:])
        pos = max(pos, off + len(text))
    return "".join(out)


# ----------------------------------------------------------------------------- C 卡：build（建分片并发布）

BUILD_NAME = (os.environ.get("DBV2_BUILD_NAME") or "build") if TEST_MODE else "build"  # 联调时换个名字，不碰正式的 build
BUILD = WORK / BUILD_NAME
V2 = Path(os.environ.get("DBV2_V2_DIR") or (RAG / "v2"))
ID_MULT = 100000                      # 切片编号 = 研报编号 × 100000 + 篇内序号
MAX_SHARD_BYTES = int(os.environ.get("DBV2_MAX_SHARD_BYTES", "3900000000"))
MONTH_RE = re.compile(r"(\d{1,2})月")
CJK_ANY = re.compile(r"[㐀-鿿]")
CJK_EACH = re.compile(r"([㐀-鿿])")
SCHEMA_VERSION = "v2.0"
SRC_LABEL = {"old_db": "沿用旧库切片", "old_db_ocr": "旧库正文重新切片", "pdf": "新抽正文", "dup": "与另一篇完全相同", "none": "没有正文"}
# 11-12 验收 A、B 两卡后，用同一份清单和盘点表算出的建库计划。正式运行时对不上就不开始。
EXPECT_PLAN = {"total": 38419, "with_text": 34576,
               "by_source": {"old_db": 22770, "old_db_ocr": 2814, "pdf": 7924, "dup": 1079, "none": 3832}}


def sql_len(s: str) -> int:
    """SQLite 的 length() 数到第一个 NUL 字符为止；盘点表里的长度是它算的，核对时用同一种算法。"""
    i = s.find("\x00")
    return len(s) if i < 0 else i


def shard_of(rel: str):
    parts = rel.split("/")
    y = parts[0][:4]
    m = MONTH_RE.search(parts[1]) if len(parts) > 1 else None
    if not (y.isdigit() and m and 1 <= int(m.group(1)) <= 12):
        return None, None, None
    mo = int(m.group(1))
    return y, mo, f"{y}Q{(mo - 1) // 3 + 1}"


def cjk_spaced(text: str) -> str:
    return CJK_EACH.sub(r" \1 ", text)


def build_done(step: str):
    p = BUILD / f"step_{step}.json"
    if p.exists():
        d = read_json(p)
        if d.get("ok"):
            return d
    return None


def read_plan() -> tuple:
    if not (BUILD / "plan.jsonl").exists():
        die("还没有建库计划；先运行 build-plan")
    return read_jsonl(BUILD / "plan.jsonl"), read_json(BUILD / "plan.json")


def cmd_build_plan(args) -> None:
    guard_check("build-plan 开始")
    if not (WORK / "scan_merge.json").exists():
        die("A 卡的汇总还没做（没有 scan_merge.json）")
    if not mig_done("inventory"):
        die("B 卡的盘点还没做（mig-inventory）")
    if (BUILD / "plan.jsonl").exists():
        plan = read_json(BUILD / "plan.json")
        say(f"✓ 建库计划已存在（{plan['total']:,} 篇，分片 {'、'.join(plan['shards'])}，{plan['created_at']}）。不重建。"
            "下一步：build-text --shard all")
        return
    cat = read_jsonl(WORK / "catalog_v2.jsonl")
    inv = {}
    with open(MIG / "inventory_reports.csv", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["in_ocr"] == "1":
                inv[r["rel"]] = {"id": int(r["id_ocr"]), "ft": int(r["ft_len_ocr"] or 0), "ch_n": int(r["ch_n_ocr"] or 0),
                                 "ch_chars": int(r["ch_chars_ocr"] or 0), "cover": int(r["ch_cover_ocr"] or 0)}
    lack = [r["rel"] for r in cat if r["in_db"] and r["rel"] not in inv]
    if lack:
        die(f"有 {len(lack)} 篇标着“库里已有记录”但盘点表里没有，例：{lack[0]}。停下，把这句话交给 Claude。", EXIT_CHECK)
    next_id = max(v["id"] for v in inv.values()) + 1
    rows, bad_shard = [], []
    for r in sorted(cat, key=lambda r: natural_key(r["rel"])):
        y, mo, sh = shard_of(r["rel"])
        if not sh:
            bad_shard.append(r["rel"])
            continue
        if r["in_db"]:
            v = inv[r["rel"]]
            rid, avail = v["id"], v["ft"]
        else:
            rid, avail = next_id, (r.get("text_chars") or 0) if r.get("text_status") == "ok" else 0
            next_id += 1
        rows.append({"id": rid, "rel": r["rel"], "uid": r["uid"], "sha256": r["sha256"], "year": y, "month": mo, "shard": sh,
                     "in_old_db": bool(r["in_db"]), "avail": avail})
    if bad_shard:
        die(f"有 {len(bad_shard)} 篇从路径里看不出年份和月份，例：{bad_shard[0]}。停下，把这句话交给 Claude。", EXIT_CHECK)
    if len({r["id"] for r in rows}) != len(rows):
        die("研报编号有重复。停下，把这句话交给 Claude。", EXIT_CHECK)
    groups = defaultdict(list)
    for r in rows:
        groups[r["sha256"]].append(r)
    for g in groups.values():
        canon = min(g, key=lambda r: (r["avail"] <= 0, not r["in_old_db"], r["id"]))
        for r in g:
            r["dup_n"], r["canon_id"] = len(g), canon["id"]
    by_id = {r["id"]: r for r in rows}
    for r in rows:
        if r["id"] != r["canon_id"]:
            r["source"] = "dup"
            r["text_id"] = r["canon_id"] if by_id[r["canon_id"]]["avail"] > 0 else None
        elif r["in_old_db"] and r["avail"] > 0:
            v = inv[r["rel"]]
            r["source"] = "old_db" if v["ch_n"] > 0 and v["cover"] == v["ft"] else "old_db_ocr"
            r["exp_chunks"], r["exp_chunk_chars"], r["exp_chars"] = v["ch_n"], v["ch_chars"], v["ft"]
            r["text_id"] = r["id"]
        elif not r["in_old_db"] and r["avail"] > 0:
            r["source"], r["text_id"] = "pdf", r["id"]
        else:
            r["source"], r["text_id"] = "none", None
    shards = sorted({r["shard"] for r in rows})
    per = {}
    for sh in shards:
        part = [r for r in rows if r["shard"] == sh]
        per[sh] = {"reports": len(part), "by_source": dict(Counter(r["source"] for r in part)),
                   "copied_chunks": sum(r.get("exp_chunks", 0) for r in part if r["source"] == "old_db")}
    src = Counter(r["source"] for r in rows)
    with_text = sum(1 for r in rows if r["text_id"])
    if not TEST_MODE:
        got = {"total": len(rows), "with_text": with_text, "by_source": dict(src)}
        if got != EXPECT_PLAN:
            die(f"建库计划与验收时的数字不一致。\n  现在算出：{json.dumps(got, ensure_ascii=False)}\n  验收时是：{json.dumps(EXPECT_PLAN, ensure_ascii=False)}\n"
                "可能是 A 卡或 B 卡的产物在验收之后被改过。停下，把这段输出交给 Claude。", EXIT_CHECK)
    BUILD.mkdir(parents=True, exist_ok=True)
    tmp = BUILD / "plan.jsonl.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, BUILD / "plan.jsonl")
    plan = {"tool": TOOL, "created_at": now_iso(), "total": len(rows), "shards": shards, "per_shard": per,
            "by_source": dict(src), "with_text": with_text, "new_ids_from": max(v["id"] for v in inv.values()) + 1,
            "max_id": max(r["id"] for r in rows)}
    write_json(BUILD / "plan.json", plan)
    guard_check("build-plan 结束")
    say(f"✓ 建库计划：{plan['total']:,} 篇，分片 {'、'.join(shards)}；能有正文 {plan['with_text']:,} 篇"
        f"（沿用旧库切片 {src['old_db']:,}、旧库正文重新切片 {src['old_db_ocr']:,}、新抽正文 {src['pdf']:,}、"
        f"与另一篇完全相同 {sum(1 for r in rows if r['source'] == 'dup' and r['text_id']):,}），没有正文 {plan['total'] - plan['with_text']:,} 篇")
    for sh in shards:
        say(f"  {sh}：{per[sh]['reports']:,} 篇，{per[sh]['by_source']}")
    say("下一步：build-text --shard all")


def _page_of(starts: list, off: int) -> int:
    lo, hi = 0, len(starts) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if starts[mid] <= off:
            lo = mid
        else:
            hi = mid - 1
    return lo


def cmd_build_text(args) -> None:
    acquire_lock(BUILD / "build.lock", "C 卡的步骤")
    rows, plan = read_plan()
    todo = plan["shards"] if args.shard == "all" else [args.shard]
    for sh in todo:
        if sh not in plan["shards"]:
            die(f"没有这个分片：{sh}。可选：all、{'、'.join(plan['shards'])}")
    for sh in todo:
        build_one_shard(sh, rows, plan)
    left = [x for x in plan["shards"] if not build_done(f"text_{x}")]
    say(f"下一步：{'build-text --shard all（还差 ' + '、'.join(left) + '）' if left else 'build-meta'}")


def build_one_shard(sh: str, rows: list, plan: dict) -> None:
    guard_check(f"build-text {sh} 开始")
    mp = image_mount()
    out = mp / BUILD_NAME / f"text_{sh}.db"
    prev = build_done(f"text_{sh}")
    if prev and out.exists() and out.stat().st_size == prev["bytes"]:
        say(f"✓ 分片 {sh} 已建好（{prev['reports_with_text']:,} 篇、{prev['chunks']:,} 个切片、{gb(prev['bytes'])}）。")
        return
    snap = mp / "ocr" / "reports_ocr.db"
    if not snap.exists():
        die("映像里没有 OCR 快照（ocr/reports_ocr.db）。先完成 B 卡。")
    out.parent.mkdir(parents=True, exist_ok=True)
    for ext in ("", "-journal", "-wal", "-shm"):
        q = Path(str(out) + ext)
        if q.exists():
            q.unlink()  # 上次没建完的半成品，在工作映像里
    part = [r for r in rows if r["shard"] == sh and r["id"] == r["canon_id"]]
    old = {r["id"]: r for r in part if r["source"] == "old_db"}
    ocr = {r["id"]: r for r in part if r["source"] == "old_db_ocr"}
    pdf = {r["rel"]: r for r in part if r["source"] == "pdf"}
    limit = int(os.environ.get("DBV2_BUILD_LIMIT", "0")) if TEST_MODE else 0
    if limit:  # 仅联调：每类只取前 N 篇
        old = dict(sorted(old.items())[:limit])
        ocr = dict(sorted(ocr.items())[:limit])
        pdf = dict(sorted(pdf.items())[:limit])
    say(f"分片 {sh}：沿用旧库切片 {len(old):,} 篇、旧库正文重新切片 {len(ocr):,} 篇、新抽正文 {len(pdf):,} 篇")
    t0 = time.time()
    src = sqlite3.connect(ro_uri(snap), uri=True)
    dst = sqlite3.connect(str(out), isolation_level=None)
    for pragma in ("page_size=4096", "journal_mode=OFF", "synchronous=OFF", "cache_size=-262144", "temp_store=MEMORY"):
        dst.execute("PRAGMA " + pragma)
    dst.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, report_id INTEGER NOT NULL, chunk_id INTEGER NOT NULL, "
                "text TEXT NOT NULL, page_start INTEGER DEFAULT 0, page_end INTEGER DEFAULT 0, char_offset INTEGER DEFAULT 0)")
    dst.execute("CREATE TABLE info (k TEXT PRIMARY KEY, v TEXT)")
    stats = {}          # report_id → [切片数, 切片字符合计, 正文长度（盖到第几个字符）, 来源, 按 SQL 算法的字符合计, 按 SQL 算法的正文长度]
    errors = []
    INS = "INSERT INTO chunks (id, report_id, chunk_id, text, page_start, page_end, char_offset) VALUES (?,?,?,?,?,?,?)"

    def add(rid, cid, text, ps, pe, off, source):
        st = stats.get(rid)
        if st is None:
            st = stats[rid] = [0, 0, 0, source, 0, 0]
        n, n_sql = len(text), sql_len(text)
        st[0] += 1
        st[1] += n
        st[2] = max(st[2], off + n)
        st[4] += n_sql
        st[5] = max(st[5], off + n_sql)
        return (rid * ID_MULT + cid, rid, cid, text, ps, pe, off)

    dst.execute("BEGIN")
    try:
        # 1) 旧库已有切片的研报：整行照抄，只换切片编号
        say("  第 1 步：从快照复制切片 …" if old else "  第 1 步：这个分片没有旧库切片，跳过")
        batch, n = [], 0
        for _id, rid, cid, text, ps, pe, off in (src.execute(
                "SELECT id, report_id, chunk_id, text, page_start, page_end, char_offset FROM chunks") if old else ()):
            if rid in old:
                batch.append(add(rid, cid, text, ps or 0, pe or 0, off or 0, "old_db"))
                if len(batch) >= 5000:
                    dst.executemany(INS, batch)
                    n += len(batch)
                    batch = []
                    if n % 100000 == 0:
                        say(f"    {n:,} 个切片")
        dst.executemany(INS, batch)
        # 2) 旧库里有正文但没有切片（或切片不全）的研报，主要是 7 月的 OCR 结果：按原规则切片
        say("  第 2 步：给旧库里没有切片的正文切片 …")
        for i, rid in enumerate(sorted(ocr), 1):
            row = src.execute("SELECT full_text FROM reports WHERE id=?", (rid,)).fetchone()
            full = (row[0] if row else "") or ""
            dst.executemany(INS, [add(rid, cid, text, 0, 0, off, "old_db_ocr") for cid, text, off in chunk_text(full)])
            st = stats.get(rid)
            if len(full) != ocr[rid]["exp_chars"] or not st or st[2] != len(full):
                errors.append(f"OCR 正文切片对不上：{ocr[rid]['rel']}")
            if i % 500 == 0:
                say(f"    {i:,}/{len(ocr):,} 篇")
        # 3) A 卡新抽的正文：v2 规则拼接后切片，页码按页边界算
        say("  第 3 步：装入新抽的正文 …")
        got = 0
        for tf in sorted(SCAN.glob("text_*.jsonl")):
            if tf.name.startswith("._") or got >= len(pdf):
                continue
            with open(tf, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    t = json.loads(line)
                    r = pdf.get(t["rel"])
                    if not r or r["id"] in stats:
                        continue
                    pv = pages_v2(t["pages"], t["is_image"])
                    full = "\n".join(pv)
                    starts, pos = [], 0
                    for p in pv:
                        starts.append(pos)
                        pos += len(p) + 1
                    rid = r["id"]
                    dst.executemany(INS, [add(rid, cid, text, _page_of(starts, off), _page_of(starts, max(off, off + len(text) - 1)), off, "pdf")
                                          for cid, text, off in chunk_text(full)])
                    if rid in stats and stats[rid][2] != len(full):
                        errors.append(f"新抽正文切片没盖满：{t['rel']}")
                    got += 1
                    if got % 1000 == 0:
                        say(f"    {got:,}/{len(pdf):,} 篇")
        dst.execute("COMMIT")
    except sqlite3.IntegrityError as e:
        dst.execute("ROLLBACK")
        die(f"切片编号冲突（{e}）。停下，把这句话交给 Claude。", EXIT_CHECK)
    # 逐篇核对。旧库切片：片数、字符合计、盖到的位置都要等于 B 卡盘点表里的数（盘点表里切片长度是 SQLite 算的，
    # 遇到 NUL 字符就停，所以这里用同一种算法 st[4]、st[5]）；另外切片要盖满整篇正文（st[2]，按真实长度）。
    for rid, r in old.items():
        st = stats.get(rid)
        if not st or (st[0], st[4], st[5], st[2]) != (r["exp_chunks"], r["exp_chunk_chars"], r["exp_chars"], r["exp_chars"]):
            errors.append(f"旧库切片对不上：{r['rel']}（应有 {r['exp_chunks']} 片 / {r['exp_chunk_chars']} 字符 / 盖到 {r['exp_chars']}，"
                          f"实际 {st[0] if st else 0} / {st[4] if st else 0} / {st[5] if st else 0}）")
    for rid, r in ocr.items():
        if rid not in stats:
            errors.append(f"OCR 正文没装进去：{r['rel']}")
    for rel, r in pdf.items():
        if r["id"] not in stats:
            errors.append(f"新抽正文没装进去：{rel}")
    # 切片规则自检：抽若干篇“沿用旧库切片”的研报，用本工具的规则重切，应与旧切片一致
    rnd = random.Random(sum(map(ord, sh)))
    sample = rnd.sample(sorted(old), min(150, len(old)))
    same = 0
    for rid in sample:
        full = (src.execute("SELECT full_text FROM reports WHERE id=?", (rid,)).fetchone()[0]) or ""
        mine = chunk_text(full)
        theirs = dst.execute("SELECT chunk_id, text, char_offset FROM chunks WHERE id BETWEEN ? AND ? ORDER BY id",
                             (rid * ID_MULT, rid * ID_MULT + ID_MULT - 1)).fetchall()
        same += [tuple(x) for x in theirs] == mine
    src.close()
    say("  第 4 步：建全文索引 …")
    dst.execute("CREATE INDEX idx_chunks_report ON chunks(report_id)")
    dst.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5(text, report_id UNINDEXED, chunk_id UNINDEXED, content='chunks', content_rowid='id')")
    dst.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
    dst.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('optimize')")
    dst.execute("CREATE VIRTUAL TABLE chunks_cjk USING fts5(text, content='')")
    cjk_n, last = 0, -1
    dst.execute("BEGIN")
    while True:  # 分批读回切片，含中文的逐字切开后进中文索引（不把正文攒在内存里）
        got_rows = dst.execute("SELECT id, text FROM chunks WHERE id > ? ORDER BY id LIMIT 4000", (last,)).fetchall()
        if not got_rows:
            break
        last = got_rows[-1][0]
        part_rows = [(i, cjk_spaced(t)) for i, t in got_rows if CJK_ANY.search(t)]
        if part_rows:
            dst.executemany("INSERT INTO chunks_cjk(rowid, text) VALUES (?, ?)", part_rows)
            cjk_n += len(part_rows)
    dst.execute("COMMIT")
    dst.execute("INSERT INTO chunks_cjk(chunks_cjk) VALUES('optimize')")
    n_chunks = dst.execute("SELECT count(*) FROM chunks").fetchone()[0]
    info = {"schema_version": SCHEMA_VERSION, "shard": sh, "tool": TOOL, "built_at": now_iso(), "chunks": n_chunks,
            "reports_with_text": len(stats), "id_rule": f"chunks.id = report_id * {ID_MULT} + chunk_id"}
    dst.executemany("INSERT INTO info VALUES (?, ?)", [(k, str(v)) for k, v in info.items()])
    say("  第 5 步：完整性检查 …")
    ic = [r[0] for r in dst.execute("PRAGMA integrity_check")]
    try:
        dst.execute("INSERT INTO chunks_fts(chunks_fts, rank) VALUES('integrity-check', 1)")
        fts = "ok"
    except sqlite3.DatabaseError as e:
        fts = f"{type(e).__name__}: {str(e)[:160]}"
    mode = dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
    dst.close()
    size = out.stat().st_size
    if ic != ["ok"]:
        errors.append(f"integrity_check: {ic[:3]}")
    if fts != "ok":
        errors.append(f"全文索引与正文不一致：{fts}")
    if mode != "delete":
        errors.append(f"journal_mode 是 {mode}")
    if n_chunks != sum(st[0] for st in stats.values()):
        errors.append("切片总数与逐篇统计不一致")
    if size >= MAX_SHARD_BYTES:
        errors.append(f"分片 {gb(size)}，超过上限 {gb(MAX_SHARD_BYTES)}，需要再拆")
    by_src = Counter(st[3] for st in stats.values())
    res = {"ok": not errors, "at": now_iso(), "tool": TOOL, "shard": sh, "file": str(out), "bytes": size,
           "reports_with_text": len(stats), "chunks": n_chunks, "chars": sum(st[1] for st in stats.values()),
           "by_source": dict(by_src), "cjk_chunks": cjk_n, "rechunk_sample": len(sample), "rechunk_same": same,
           "limit": limit, "secs": round(time.time() - t0, 1), "errors": errors[:30], "n_errors": len(errors)}
    write_json(BUILD / f"reports_{sh}.json", {str(k): v for k, v in stats.items()})
    write_json(BUILD / f"step_text_{sh}.json", res)
    guard_check(f"build-text {sh} 结束")
    if same != len(sample):
        say(f"提醒：切片规则自检 {same}/{len(sample)} 篇与旧切片一致（不影响通过，写进回报）")
    if errors:
        for e in errors[:15]:
            print(f"  ✖ {e}", file=sys.stderr)
        die(f"分片 {sh} 没通过（{len(errors)} 处）。停下，把这段输出交给 Claude。", EXIT_CHECK)
    say(f"✓ 分片 {sh} 建好：{len(stats):,} 篇有正文（{', '.join(f'{SRC_LABEL[k]} {v:,}' for k, v in by_src.items())}），"
        f"{n_chunks:,} 个切片，{gb(size)}；完整性检查与全文索引核对都是 ok；切片规则自检 {same}/{len(sample)}（用时 {res['secs'] / 60:.1f} 分）。")


META_COLS = ("broker", "broker_raw", "date", "topic", "company_name", "stock_code", "industry_l1", "industry_l2",
             "is_industry_report", "rating", "rating_action")


def cmd_build_meta(args) -> None:
    acquire_lock(BUILD / "build.lock", "C 卡的步骤")
    rows, plan = read_plan()
    for sh in plan["shards"]:
        if not build_done(f"text_{sh}"):
            die(f"分片 {sh} 还没建好；先运行 build-text --shard {sh}")
    guard_check("build-meta 开始")
    mp = image_mount()
    out = mp / BUILD_NAME / "meta.db"
    for ext in ("", "-journal", "-wal", "-shm"):
        q = Path(str(out) + ext)
        if q.exists():
            q.unlink()
    stats = {}
    for sh in plan["shards"]:
        stats.update({int(k): v for k, v in read_json(BUILD / f"reports_{sh}.json").items()})
    meta = {}
    for y in YEARS:
        for r in read_jsonl(LIB_ROOT / "output" / f"{y}_report_meta.jsonl"):
            meta.setdefault(to_rel(r["filepath"]), r)
    cat = {r["rel"]: r for r in read_jsonl(WORK / "catalog_v2.jsonl")}
    limited = any(build_done(f"text_{sh}").get("limit") for sh in plan["shards"])
    con = sqlite3.connect(str(out), isolation_level=None)
    for pragma in ("page_size=4096", "journal_mode=OFF", "synchronous=OFF"):
        con.execute("PRAGMA " + pragma)
    con.execute("""CREATE TABLE reports (
        id INTEGER PRIMARY KEY, uid TEXT NOT NULL, sha256 TEXT NOT NULL, rel TEXT NOT NULL UNIQUE, filename TEXT NOT NULL,
        year TEXT, month INTEGER, shard TEXT,
        broker TEXT, broker_raw TEXT, date TEXT, topic TEXT, company_name TEXT, stock_code TEXT, industry_l1 TEXT, industry_l2 TEXT,
        is_industry_report INTEGER, rating TEXT, rating_action TEXT,
        size INTEGER, pages INTEGER, tier TEXT, lang TEXT, eof_ok INTEGER,
        in_old_db INTEGER, dup_n INTEGER, text_source TEXT, text_id INTEGER, text_shard TEXT, text_chars INTEGER, n_chunks INTEGER)""")
    con.execute("CREATE TABLE info (k TEXT PRIMARY KEY, v TEXT)")
    by_id = {r["id"]: r for r in rows}
    data, with_text = [], 0
    for r in rows:
        m, c = meta.get(r["rel"], {}), cat[r["rel"]]
        tid = r.get("text_id")
        st = stats.get(tid) if tid else None
        if tid and not st and not limited:
            die(f"计划里有正文、分片里却没有：{r['rel']}。停下，把这句话交给 Claude。", EXIT_CHECK)
        if not st:
            tid = None
        with_text += bool(tid)
        ind = m.get("is_industry_report")
        data.append((r["id"], r["uid"], r["sha256"], r["rel"], os.path.basename(r["rel"]), r["year"], r["month"], r["shard"],
                     m.get("broker", ""), m.get("broker_raw", ""), m.get("date", ""), m.get("topic", ""), m.get("company_name", ""),
                     m.get("stock_code", ""), m.get("industry_l1", ""), m.get("industry_l2", ""),
                     None if ind is None else int(str(ind) in ("True", "true", "1")), m.get("rating", ""), m.get("rating_action", ""),
                     c.get("size"), c.get("pages"), c.get("tier"), c.get("lang"), None if c.get("eof_ok") is None else int(bool(c["eof_ok"])),
                     int(r["in_old_db"]), r["dup_n"], r["source"] if (tid or r["source"] == "none") else "none", tid,
                     by_id[tid]["shard"] if tid else None, st[2] if st else 0, st[0] if st else 0))
    con.executemany("INSERT INTO reports VALUES (" + ",".join("?" * 31) + ")", data)
    for col in ("uid", "date", "broker", "stock_code", "company_name", "shard", "text_id"):
        con.execute(f"CREATE INDEX idx_reports_{col} ON reports({col})")
    info = {"schema_version": SCHEMA_VERSION, "tool": TOOL, "built_at": now_iso(), "reports": len(data), "with_text": with_text,
            "shards": ",".join(plan["shards"]), "id_rule": f"编号 1–{plan['new_ids_from'] - 1} 沿用旧库；{plan['new_ids_from']} 起是新研报",
            "text_rule": "text_id 指向存放正文的那篇（自己，或内容完全相同的另一篇）；切片在 text_shard 那个分片里，"
                         f"chunks.id = report_id * {ID_MULT} + chunk_id"}
    con.executemany("INSERT INTO info VALUES (?, ?)", [(k, str(v)) for k, v in info.items()])
    ic = [r[0] for r in con.execute("PRAGMA integrity_check")]
    con.execute("PRAGMA journal_mode=DELETE")
    con.close()
    ok = ic == ["ok"] and len(data) == plan["total"] and (limited or with_text == plan["with_text"])
    res = {"ok": ok, "at": now_iso(), "tool": TOOL, "file": str(out), "bytes": out.stat().st_size, "reports": len(data),
           "with_text": with_text, "planned_with_text": plan["with_text"], "integrity_check": ic[:3], "limited": limited}
    write_json(BUILD / "step_meta.json", res)
    guard_check("build-meta 结束")
    if not ok:
        die(f"目录库没通过：{json.dumps(res, ensure_ascii=False)}\n停下，把这段输出交给 Claude。", EXIT_CHECK)
    say(f"✓ 目录库建好：{len(data):,} 篇，其中有正文 {with_text:,} 篇；{out.stat().st_size / 1e6:.1f} MB。下一步：build-verify")


def cmd_build_verify(args) -> None:
    acquire_lock(BUILD / "build.lock", "C 卡的步骤")
    rows, plan = read_plan()
    if not build_done("meta"):
        die("目录库还没建；先运行 build-meta")
    guard_check("build-verify 开始")
    mp = image_mount()
    t0 = time.time()
    errors, notes = [], []
    meta = sqlite3.connect(ro_uri(mp / BUILD_NAME / "meta.db"), uri=True)
    snap = sqlite3.connect(ro_uri(mp / "ocr" / "reports_ocr.db"), uri=True)
    limited = bool(build_done("meta").get("limited"))
    n_reports = meta.execute("SELECT count(*) FROM reports").fetchone()[0]
    if n_reports != plan["total"]:
        errors.append(f"目录库 {n_reports} 篇，计划 {plan['total']} 篇")
    bad_ref = meta.execute("SELECT count(*) FROM reports a WHERE text_id IS NOT NULL AND NOT EXISTS "
                           "(SELECT 1 FROM reports b WHERE b.id = a.text_id AND b.text_id = b.id AND b.n_chunks > 0)").fetchone()[0]
    if bad_ref:
        errors.append(f"有 {bad_ref} 篇的 text_id 指向没有正文的研报")
    totals = {"chunks": 0, "bytes": 0}
    queries = {"tariff": "tariff", "price target": '"price target"', "目标价": '"目 标 价"'}
    qres = {}
    sample_by_shard = {}
    for sh in plan["shards"]:
        con = sqlite3.connect(ro_uri(mp / BUILD_NAME / f"text_{sh}.db"), uri=True)
        ids_shard = {r[0] for r in con.execute("SELECT DISTINCT report_id FROM chunks")}
        if con.execute("SELECT count(*) FROM chunks WHERE id != report_id * ? + chunk_id", (ID_MULT,)).fetchone()[0]:
            errors.append(f"分片 {sh}：有切片的编号不符合“研报编号 × {ID_MULT} + 序号”")
        ids_meta = {r[0] for r in meta.execute("SELECT id FROM reports WHERE text_id = id AND text_shard = ?", (sh,))}
        if ids_shard != ids_meta:
            errors.append(f"分片 {sh}：分片里有正文的研报与目录库不一致（分片 {len(ids_shard)}，目录库 {len(ids_meta)}）")
        wrong = meta.execute("SELECT count(*) FROM reports WHERE text_id = id AND text_shard = ? AND shard != ?", (sh, sh)).fetchone()[0]
        if wrong:
            errors.append(f"分片 {sh}：有 {wrong} 篇正文放错了分片")
        n = con.execute("SELECT count(*) FROM chunks").fetchone()[0]
        totals["chunks"] += n
        qres[sh] = {k: con.execute(f"SELECT count(*) FROM {'chunks_cjk' if '目' in k else 'chunks_fts'} WHERE "
                                   f"{'chunks_cjk' if '目' in k else 'chunks_fts'} MATCH ?", (q,)).fetchone()[0] for k, q in queries.items()}
        # 抽样拼回全文，与来源逐字比对
        rnd = random.Random(len(sh) * 7919 + n)
        picks = []
        for source in ("old_db", "old_db_ocr", "pdf"):
            pool = [r[0] for r in meta.execute("SELECT id FROM reports WHERE text_id = id AND text_shard = ? AND text_source = ?", (sh, source))]
            picks += [(source, rid) for rid in rnd.sample(pool, min(100, len(pool)))]
        ok_n = 0
        want_pdf = {}
        for source, rid in picks:
            got = rebuild_text(con.execute("SELECT chunk_id, text, char_offset FROM chunks WHERE id BETWEEN ? AND ? ORDER BY id",
                                           (rid * ID_MULT, rid * ID_MULT + ID_MULT - 1)).fetchall())
            if source == "pdf":
                want_pdf[meta.execute("SELECT rel FROM reports WHERE id=?", (rid,)).fetchone()[0]] = got
                continue
            src_text = (snap.execute("SELECT full_text FROM reports WHERE id=?", (rid,)).fetchone()[0]) or ""
            if got == src_text:
                ok_n += 1
            else:
                errors.append(f"分片 {sh}：拼回的正文与快照不同，研报编号 {rid}")
        if want_pdf:
            for tf in sorted(SCAN.glob("text_*.jsonl")):
                if tf.name.startswith("._"):
                    continue
                with open(tf, encoding="utf-8") as f:
                    for line in f:
                        if not line.strip():
                            continue
                        t = json.loads(line)
                        if t["rel"] in want_pdf:
                            if want_pdf.pop(t["rel"]) == "\n".join(pages_v2(t["pages"], t["is_image"])):
                                ok_n += 1
                            else:
                                errors.append(f"分片 {sh}：拼回的正文与新抽正文不同：{t['rel']}")
            for rel in want_pdf:
                errors.append(f"分片 {sh}：新抽正文文件里找不到 {rel}")
        sample_by_shard[sh] = {"sampled": len(picks), "same": ok_n}
        con.close()
    m_chunks = meta.execute("SELECT coalesce(sum(n_chunks), 0) FROM reports WHERE text_id = id").fetchone()[0]
    if m_chunks != totals["chunks"]:
        errors.append(f"切片总数：分片合计 {totals['chunks']}，目录库合计 {m_chunks}")
    cov = {y: (a, b) for y, a, b in meta.execute(
        "SELECT year, count(*), sum(text_id IS NOT NULL) FROM reports GROUP BY year ORDER BY year")}
    ge500 = meta.execute("SELECT count(*) FROM reports a JOIN reports b ON b.id = a.text_id WHERE b.text_chars >= 500").fetchone()[0]
    by_src = dict(meta.execute("SELECT text_source, count(*) FROM reports GROUP BY text_source"))
    if not limited:
        for k, v in plan["by_source"].items():
            if k == "dup":
                continue
            if by_src.get(k, 0) != v and k != "none":
                errors.append(f"来源 {k}：计划 {v} 篇，实际 {by_src.get(k, 0)} 篇")
    meta.close()
    snap.close()
    res = {"ok": not errors, "at": now_iso(), "tool": TOOL, "reports": n_reports, "chunks": totals["chunks"], "coverage_by_year": cov,
           "with_text_ge500": ge500, "by_source": by_src, "sample": sample_by_shard, "queries": qres, "limited": limited,
           "secs": round(time.time() - t0, 1), "errors": errors[:30], "n_errors": len(errors)}
    write_json(BUILD / "step_verify.json", res)
    guard_check("build-verify 结束")
    if errors:
        for e in errors[:15]:
            print(f"  ✖ {e}", file=sys.stderr)
        die(f"核对没通过（{len(errors)} 处）。停下，把这段输出交给 Claude。", EXIT_CHECK)
    samp = "；".join(f"{sh} {v['same']}/{v['sampled']}" for sh, v in sample_by_shard.items())
    say(f"✓ 核对通过：{n_reports:,} 篇、{totals['chunks']:,} 个切片；正文 ≥500 字符 {ge500:,} 篇；"
        f"各年有正文 {', '.join(f'{y} 年 {b:,}/{a:,}' for y, (a, b) in cov.items())}；抽样拼回全文逐字相同 {samp}。下一步：build-publish")


V2_README = """# rag_data/v2 — 研报全文库 v2（只读）

由 `dbv2/dbv2_kit.py build-publish` 生成。文件写好后不再修改；要更新就重新生成。清单与校验值见 `MANIFEST.json`。

- `meta.db`：每篇研报一行（表 `reports`）。`id` 是研报编号，旧库的编号沿用；`uid` 是文件内容的指纹（sha256 前 16 位）；
  `text_id` 指向存放正文的那篇（自己，或内容完全相同的另一篇），没有正文时为空；`text_shard` 是正文所在的分片。
- `text_<分片>.db`：切片表 `chunks`、英文全文索引 `chunks_fts`、中文索引 `chunks_cjk`（逐字切开，查询时把词拆成单字短语）。
  切片编号 = 研报编号 × 100000 + 篇内序号，所以由切片编号可以直接算出研报编号。

读取方式：用 `immutable=1` 只读打开（不加锁、不写任何文件），不要用 WAL，不要往里写。
现成的入口：`/opt/anaconda3/bin/python3 -B dbv2/v2db.py search "关键词"`，或在 Python 里 `import v2db`。
"""


def cmd_build_publish(args) -> None:
    acquire_lock(BUILD / "build.lock", "C 卡的步骤")
    rows, plan = read_plan()
    ver = build_done("verify")
    if not ver:
        die("还没通过核对；先运行 build-verify")
    if ver.get("limited") and not TEST_MODE:
        die("这是联调用的小样，不能发布。")
    guard_check("build-publish 开始")
    mp = image_mount()
    names = ["meta.db"] + [f"text_{sh}.db" for sh in plan["shards"]]
    srcs = {n: mp / BUILD_NAME / n for n in names}
    for n, p in srcs.items():
        if p.stat().st_size >= MAX_SHARD_BYTES:
            die(f"{n} 有 {gb(p.stat().st_size)}，超过 FAT32 能放的大小。停下，把这句话交给 Claude。", EXIT_CHECK)
    man_path = V2 / "MANIFEST.json"
    if man_path.exists():
        man = read_json(man_path)
        same = all((V2 / f["name"]).exists() and (V2 / f["name"]).stat().st_size == f["bytes"] for f in man["files"]) \
            and man.get("build_verified_at") == ver["at"]
        if same:
            say(f"✓ 已发布过（{man['published_at']}），文件齐全。下一步：mig-detach，然后回报。")
            return
        die(f"{V2} 里已经有另一版 v2。不要覆盖，停下，把这句话交给 Claude。", EXIT_CHECK)
    need = sum(p.stat().st_size for p in srcs.values())
    if shutil.disk_usage(str(LIB_ROOT)).free < need + 2e9:
        die(f"U 盘剩余空间不够（需要 {gb(need)}）。")
    V2.mkdir(parents=True, exist_ok=True)
    files = []
    for n in names:
        say(f"  复制 {n}（{gb(srcs[n].stat().st_size)}）…")
        r = copy_hashed(srcs[n], V2 / n)
        if not r["same"]:
            die(f"{n} 复制后校验不一致。停下，把这句话交给 Claude。", EXIT_CHECK)
        files.append({"name": n, "bytes": r["bytes"], "sha256": r["sha256"]})
    # 发布后的副本再核对一遍：只读打开、quick_check、行数
    checks = {}
    for f in files:
        con = sqlite3.connect(ro_uri(V2 / f["name"]), uri=True)
        try:
            qc = con.execute("PRAGMA quick_check").fetchone()[0]
            if f["name"] == "meta.db":
                cnt = con.execute("SELECT count(*) FROM reports").fetchone()[0]
            else:
                cnt = con.execute("SELECT count(*) FROM chunks").fetchone()[0]
                con.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'tariff'").fetchone()
        finally:
            con.close()
        checks[f["name"]] = {"quick_check": qc, "rows": cnt}
        f["rows"] = cnt
    ok = all(c["quick_check"] == "ok" for c in checks.values()) and checks["meta.db"]["rows"] == ver["reports"] \
        and sum(c["rows"] for n, c in checks.items() if n != "meta.db") == ver["chunks"]
    if not ok:
        die(f"发布后的文件核对没通过：{checks}\n停下，把这段输出交给 Claude。", EXIT_CHECK)
    man = {"schema_version": SCHEMA_VERSION, "tool": TOOL, "published_at": now_iso(), "build_verified_at": ver["at"],
           "files": files, "shards": plan["shards"], "reports": ver["reports"], "chunks": ver["chunks"],
           "with_text_ge500": ver["with_text_ge500"], "coverage_by_year": ver["coverage_by_year"], "by_source": ver["by_source"],
           "sources": {"old_db": "rag_data/reports_ocr_26019_20260724.db.gz（7-24 的 OCR 快照，包含现库全部内容）",
                       "pdf": "rag_data/v2_work/scan/text_*.jsonl（G-022A 新抽正文）"}}
    write_json(man_path, man)
    write_text(V2 / "README.md", V2_README)
    write_json(BUILD / "step_publish.json", {"ok": True, "at": man["published_at"], "tool": TOOL, "dir": str(V2), "files": files})
    guard_check("build-publish 结束")
    say(f"✓ 已发布到 {V2}：" + "；".join(f"{f['name']} {gb(f['bytes'])}" for f in files)
        + f"。每个文件都小于 4 GB，复制后校验一致，只读打开检查通过。下一步：mig-detach，然后回报。")



# ----------------------------------------------------------------------------- D 卡：facts（7 月抽取成果并成可查询的表）

BURN = RAG / "burn_rescue_20260725" / "products"
FACTS_NAME = (os.environ.get("DBV2_FACTS_NAME") or "facts") if TEST_MODE else "facts"  # 联调时换个名字
FACTS = WORK / FACTS_NAME
FACT_FILES = [  # (键, 相对 products/ 的路径, 11-12 核过的行数；正式运行时行数不同就不开始)
    ("t3", "t3_structured/burn_all.jsonl", 6636),
    ("t4", "t4_structured/burn_t4.jsonl", 19428),
    ("t5", "t5_summaries/burn_t5.jsonl", 25753),
    ("t6", "t6_deep_equity/burn_t6.jsonl", 6556),
    ("t6r2", "t6_deep_equity/burn_t6_r2.jsonl", 2774),
    ("t7", "t7_verify/burn_t7.jsonl", 6650),
    ("t7v5", "t7_verify/burn_t7_5votes.jsonl", 6635),
    ("t8", "t8_deep_summary/burn_t8.jsonl", 2597),
    ("t8b", "t8_deep_summary/burn_t8_2025.jsonl", 2535),
    ("t9", "t9_sector_deep/burn_t9.jsonl", 18763),
    ("t9r2", "t9_sector_deep/burn_t9_r2.jsonl", 2488),
]
FACTS_SCHEMA = """
CREATE TABLE reports (report_id INTEGER PRIMARY KEY, uid TEXT, rel TEXT, filename TEXT, broker TEXT, date TEXT, stock_code TEXT, company_name TEXT,
  has_rating INTEGER, has_equity INTEGER, has_theme INTEGER, has_sector INTEGER, has_summary INTEGER, has_deep_summary INTEGER);
CREATE TABLE ratings (report_id INTEGER PRIMARY KEY, ticker TEXT, rating_current TEXT, rating_prior TEXT, rating_action TEXT,
  target_value REAL, target_currency TEXT, target_prior REAL, bull_target REAL, bear_target REAL, horizon_months INTEGER,
  analysts TEXT, key_thesis TEXT, evidence_quotes TEXT, json_ok INTEGER, evidence_ok INTEGER, ticker_match INTEGER,
  v_votes INTEGER, v_rating TEXT, v_rating_votes INTEGER, v_rating_conf TEXT, v_target REAL, v_target_votes INTEGER, v_target_conf TEXT,
  rating_disputed INTEGER, target_disputed INTEGER);
CREATE TABLE estimates (report_id INTEGER, seq INTEGER, metric TEXT, metric_name_raw TEXT, period TEXT, value REAL, unit TEXT, currency TEXT,
  action TEXT, change_pct REAL, PRIMARY KEY (report_id, seq));
CREATE TABLE equity_notes (report_id INTEGER PRIMARY KEY, valuation_method TEXT, valuation_params TEXT, results_vs_expectation TEXT,
  key_risks TEXT, evidence_quotes TEXT, n_estimates INTEGER, n_catalysts INTEGER, json_ok INTEGER, evidence_ok INTEGER, pass TEXT);
CREATE TABLE catalysts (report_id INTEGER, seq INTEGER, event TEXT, expected_window TEXT, PRIMARY KEY (report_id, seq));
CREATE TABLE themes (report_id INTEGER PRIMARY KEY, report_scope TEXT, primary_theme TEXT, key_thesis TEXT, n_entities INTEGER, n_macro_calls INTEGER,
  json_ok INTEGER, evidence_ok INTEGER);
CREATE TABLE entities (report_id INTEGER, seq INTEGER, name TEXT, ticker TEXT, stance TEXT, evidence_quote TEXT, PRIMARY KEY (report_id, seq));
CREATE TABLE macro_calls (report_id INTEGER, seq INTEGER, topic TEXT, direction TEXT, horizon_hint TEXT, PRIMARY KEY (report_id, seq));
CREATE TABLE sector (report_id INTEGER PRIMARY KEY, industry_or_theme TEXT, cycle_view TEXT, theme_window TEXT, policy_dependency TEXT, vs_consensus TEXT,
  evidence_quotes TEXT, n_chains INTEGER, n_picks INTEGER, json_ok INTEGER, evidence_ok INTEGER, pass TEXT);
CREATE TABLE chains (report_id INTEGER, seq INTEGER, driver TEXT, affected TEXT, logic TEXT, PRIMARY KEY (report_id, seq));
CREATE TABLE picks (report_id INTEGER, seq INTEGER, side TEXT, name TEXT, ticker TEXT, why TEXT, conviction TEXT, PRIMARY KEY (report_id, seq));
CREATE TABLE summaries (report_id INTEGER PRIMARY KEY, summary TEXT, n_chars INTEGER, summary_ok INTEGER);
CREATE TABLE deep_summaries (report_id INTEGER PRIMARY KEY, summary TEXT, n_chars INTEGER, summary_ok INTEGER);
CREATE TABLE sources (key TEXT PRIMARY KEY, path TEXT, bytes INTEGER, sha256 TEXT, rows INTEGER, bad_lines INTEGER, distinct_reports INTEGER);
CREATE TABLE info (k TEXT PRIMARY KEY, v TEXT);
"""
FACTS_INDEXES = ("ratings(ticker)", "ratings(rating_action)", "estimates(metric)", "entities(ticker)", "entities(name)", "picks(ticker)",
                 "picks(name)", "reports(date)", "reports(stock_code)", "reports(broker)", "reports(uid)", "themes(report_scope)",
                 "macro_calls(topic)", "sector(industry_or_theme)")
FACTS_README = """# rag_data/v2/facts.db — 7 月抽取成果（只读）

由 `dbv2/dbv2_kit.py facts-build` 从 `rag_data/burn_rescue_20260725/products/` 生成，`facts-publish` 发布。清单见 `MANIFEST_facts.json`。
`report_id` 就是研报编号（与 `meta.db` 的 `id` 相同；这批成果只覆盖旧库的 1–26069 号）。表 `reports` 里带着 uid、路径、机构、日期、代码，
所以这个文件可以单独查询。这些都是模型抽取的结果，不是原文：`json_ok`、`evidence_ok` 是当时的自动校验，`v_*` 是多次投票核对后的评级与目标价。

- `ratings`：评级、目标价（每篇一行）。`rating_action` 是抽取时给的动作；`v_rating`、`v_target` 是投票结果，`v_votes` 是票数（3 或 5）。
- `estimates`：盈利预测调整（每条一行）。`equity_notes`：估值方法、业绩与预期的比较、风险。`catalysts`：催化剂。
- `themes`、`entities`、`macro_calls`：行业与宏观报告的主题、涉及的公司与立场、宏观判断。
- `sector`、`chains`、`picks`：行业深度：周期判断、传导链、受益与受损的公司。
- `summaries`、`deep_summaries`：摘要与深摘要。
- `sources`：每个来源文件的大小、sha256、行数。

同一篇研报在同一份成果里出现多次时，取通过校验的最后一条；有第二轮（r2）的以第二轮为准。读取方式同其他 v2 文件：`immutable=1` 只读打开。
"""


def _num(x):
    """数字原样；能转成数字的字符串转成数字；其余原样保留成文本（不丢信息）。"""
    if x is None or isinstance(x, bool):
        return None if x is None else int(x)
    if isinstance(x, (int, float)):
        return x
    if isinstance(x, str):
        t = x.strip().replace(",", "")
        if not t:
            return None
        try:
            return float(t) if any(c in t for c in ".eE") else int(t)
        except ValueError:
            return x
    return json.dumps(x, ensure_ascii=False)


def _txt(x):
    if x is None:
        return None
    if isinstance(x, str):
        return x
    if isinstance(x, (dict, list)):
        return json.dumps(x, ensure_ascii=False)
    return str(x)


def _flag(x):
    return None if x is None else int(bool(x))


def _lst(x) -> list:
    return x if isinstance(x, list) else ([] if x is None else [x])


def _dct(x) -> dict:
    return x if isinstance(x, dict) else {}


def _jarr(x):
    v = [i for i in _lst(x) if i not in (None, "")]
    return json.dumps(v, ensure_ascii=False) if v else None


def facts_load(key: str, path: Path) -> tuple:
    rows, bad = [], 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(d, dict) and isinstance(d.get("report_id"), int):
                d["_pass"] = key
                rows.append(d)
            else:
                bad += 1
    return rows, bad


def facts_pick(rows: list, ok_key: str) -> dict:
    """每篇研报留一条：通过校验的最后一条；都没通过就留最后一条。rows 按“先第一轮、后第二轮”的顺序传入。"""
    best = {}
    for d in rows:
        rid = d["report_id"]
        ok = bool(_dct(d.get("validation")).get(ok_key))
        cur = best.get(rid)
        if cur is None or ok or not cur[0]:
            best[rid] = (ok, d)
    return {rid: d for rid, (ok, d) in best.items()}


def cmd_facts_build(args) -> None:
    acquire_lock(FACTS / "facts.lock", "D 卡的步骤")
    guard_check("facts-build 开始")
    if not mig_done("inventory") or not (WORK / "catalog_v2.jsonl").exists():
        die("A 卡的汇总和 B 卡的盘点要先完成。")
    mp = image_mount()
    out = mp / FACTS_NAME / "facts.db"
    prev = read_json(FACTS / "step_build.json") if (FACTS / "step_build.json").exists() else None
    if prev and prev.get("ok") and out.exists() and out.stat().st_size == prev["bytes"]:
        say(f"✓ 成果库已建好（{sum(prev['tables'].values()):,} 行，{prev['bytes'] / 1e6:.0f} MB）。下一步：facts-publish")
        return
    t0 = time.time()
    data, src_rows, sigs = {}, [], {}
    for key, relp, expect in FACT_FILES:
        fp = BURN / relp
        if not fp.exists():
            die(f"找不到成果文件：{fp}。停下，把这句话交给 Claude。", EXIT_CHECK)
        st = fp.stat()
        sigs[key] = (st.st_size, st.st_mtime_ns)
        say(f"  读 {relp} …")
        rows, bad = facts_load(key, fp)
        if not TEST_MODE and (len(rows) != expect or bad):
            die(f"{relp} 现在有 {len(rows)} 行（坏行 {bad}），11-12 核对时是 {expect} 行。停下，把这句话交给 Claude。", EXIT_CHECK)
        data[key] = rows
        src_rows.append([key, f"rag_data/burn_rescue_20260725/products/{relp}", st.st_size, sha256_file(fp), len(rows), bad,
                         len({d["report_id"] for d in rows})])
    idmap = {}
    cat = {r["rel"]: r["uid"] for r in read_jsonl(WORK / "catalog_v2.jsonl")}
    with open(MIG / "inventory_reports.csv", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["in_ocr"] == "1":
                idmap[int(r["id_ocr"])] = (cat.get(r["rel"]), r["rel"])
    t3 = facts_pick(data["t3"], "json_ok")
    t4 = facts_pick(data["t4"], "json_ok")
    t5 = facts_pick(data["t5"], "summary_ok")
    t6 = facts_pick(data["t6"] + data["t6r2"], "json_ok")
    t7 = facts_pick(data["t7"], "verify_ok")
    t7v5 = facts_pick(data["t7v5"], "verify_ok")
    t8 = facts_pick(data["t8"] + data["t8b"], "summary_ok")
    t9 = facts_pick(data["t9"] + data["t9r2"], "json_ok")
    T = defaultdict(list)
    head = {}

    def note(d):
        rid = d["report_id"]
        h = head.setdefault(rid, {})
        for k in ("filename", "broker", "date", "stock_code", "company_name"):
            if not h.get(k) and d.get(k):
                h[k] = _txt(d[k])

    for rid, d in t3.items():
        note(d)
        e, v = _dct(d.get("extraction")), _dct(d.get("validation"))
        tp = e.get("target_price")
        tp = tp if isinstance(tp, dict) else {"value": tp}
        c5 = _dct(_dct(t7v5.get(rid)).get("consensus5"))
        c3 = _dct(_dct(t7.get(rid)).get("consensus")) or _dct(_dct(t7v5.get(rid)).get("consensus3"))
        c, votes = (c5, 5) if c5 else ((c3, 3) if c3 else ({}, None))
        fl = _dct(_dct(t7v5.get(rid)).get("flags")) or _dct(_dct(t7.get(rid)).get("flags"))
        T["ratings"].append((rid, _txt(e.get("ticker")), _txt(e.get("rating_current")), _txt(e.get("rating_prior")), _txt(e.get("rating_action")),
                             _num(tp.get("value")), _txt(tp.get("currency")), _num(tp.get("prior_value")), _num(e.get("bull_target")),
                             _num(e.get("bear_target")), _num(e.get("horizon_months")), _jarr(e.get("analysts")), _txt(e.get("key_thesis")),
                             _jarr(e.get("evidence_quotes")), _flag(v.get("json_ok")), _flag(v.get("evidence_ok")), _flag(v.get("ticker_match")),
                             votes, _txt(c.get("rating_norm")), _num(c.get("rating_votes")), _txt(c.get("rating_confidence")),
                             _num(c.get("target_value")), _num(c.get("target_votes")), _txt(c.get("target_confidence")),
                             _flag(fl.get("rating_disputed")), _flag(fl.get("target_disputed"))))
    for rid, d in t6.items():
        note(d)
        e, v = _dct(d.get("extraction")), _dct(d.get("validation"))
        est = [x for x in _lst(e.get("estimates")) if isinstance(x, dict)]
        cats = [x for x in _lst(e.get("catalysts")) if x]
        val = _dct(e.get("valuation"))
        for i, x in enumerate(est):
            T["estimates"].append((rid, i, _txt(x.get("metric")), _txt(x.get("metric_name_raw")), _txt(x.get("period")), _num(x.get("value")),
                                   _txt(x.get("unit")), _txt(x.get("currency")), _txt(x.get("action")), _num(x.get("change_pct"))))
        for i, x in enumerate(cats):
            x = x if isinstance(x, dict) else {"event": x}
            T["catalysts"].append((rid, i, _txt(x.get("event")), _txt(x.get("expected_window"))))
        T["equity_notes"].append((rid, _txt(val.get("method")), _txt(val.get("params_raw")), _txt(e.get("results_vs_expectation")),
                                  _jarr(e.get("key_risks")), _jarr(e.get("evidence_quotes")), len(est), len(cats),
                                  _flag(v.get("json_ok")), _flag(v.get("evidence_ok")), d["_pass"]))
    for rid, d in t4.items():
        note(d)
        e, v = _dct(d.get("extraction")), _dct(d.get("validation"))
        ents = [x for x in _lst(e.get("entities")) if isinstance(x, dict)]
        macs = [x for x in _lst(e.get("macro_calls")) if isinstance(x, dict)]
        for i, x in enumerate(ents):
            T["entities"].append((rid, i, _txt(x.get("name")), _txt(x.get("ticker")), _txt(x.get("stance")), _txt(x.get("evidence_quote"))))
        for i, x in enumerate(macs):
            T["macro_calls"].append((rid, i, _txt(x.get("topic")), _txt(x.get("direction")), _txt(x.get("horizon_hint"))))
        T["themes"].append((rid, _txt(e.get("report_scope")), _txt(e.get("primary_theme")), _txt(e.get("key_thesis")), len(ents), len(macs),
                            _flag(v.get("json_ok")), _flag(v.get("evidence_ok"))))
    for rid, d in t9.items():
        note(d)
        e, v = _dct(d.get("extraction")), _dct(d.get("validation"))
        chains = [x for x in _lst(e.get("transmission_chains")) if isinstance(x, dict)]
        picks = [("beneficiary", x) for x in _lst(e.get("beneficiaries")) if isinstance(x, dict)] + \
                [("loser", x) for x in _lst(e.get("losers")) if isinstance(x, dict)]
        for i, x in enumerate(chains):
            T["chains"].append((rid, i, _txt(x.get("driver")), _txt(x.get("affected")), _txt(x.get("logic"))))
        for i, (side, x) in enumerate(picks):
            T["picks"].append((rid, i, side, _txt(x.get("name")), _txt(x.get("ticker")), _txt(x.get("why")), _txt(x.get("conviction"))))
        T["sector"].append((rid, _txt(e.get("industry_or_theme")), _txt(e.get("cycle_view")), _txt(e.get("theme_window")),
                            _txt(e.get("policy_dependency")), _txt(e.get("vs_consensus")), _jarr(e.get("evidence_quotes")),
                            len(chains), len(picks), _flag(v.get("json_ok")), _flag(v.get("evidence_ok")), d["_pass"]))
    for name, src in (("summaries", t5), ("deep_summaries", t8)):
        for rid, d in src.items():
            note(d)
            sm = _txt(d.get("summary")) or ""
            if sm.strip():
                T[name].append((rid, sm, len(sm), _flag(_dct(d.get("validation")).get("summary_ok"))))
    has = {name: {r[0] for r in T[name]} for name in ("ratings", "equity_notes", "themes", "sector", "summaries", "deep_summaries")}
    unknown = sorted(rid for rid in head if rid not in idmap)
    for rid, h in sorted(head.items()):
        uid, rel = idmap.get(rid, (None, None))
        T["reports"].append((rid, uid, rel, h.get("filename"), h.get("broker"), h.get("date"), h.get("stock_code"), h.get("company_name"),
                             *(int(rid in has[n]) for n in ("ratings", "equity_notes", "themes", "sector", "summaries", "deep_summaries"))))
    out.parent.mkdir(parents=True, exist_ok=True)
    for ext in ("", "-journal", "-wal", "-shm"):
        q = Path(str(out) + ext)
        if q.exists():
            q.unlink()  # 上次没建完的半成品，在工作映像里
    con = sqlite3.connect(str(out), isolation_level=None)
    for pragma in ("page_size=4096", "journal_mode=OFF", "synchronous=OFF"):
        con.execute("PRAGMA " + pragma)
    con.executescript(FACTS_SCHEMA)
    con.execute("BEGIN")
    for name, rows in T.items():
        con.executemany(f"INSERT INTO {name} VALUES ({','.join('?' * len(rows[0]))})", rows)
    con.executemany("INSERT INTO sources VALUES (?,?,?,?,?,?,?)", src_rows)
    con.execute("COMMIT")
    for ix in FACTS_INDEXES:
        con.execute(f"CREATE INDEX idx_{ix.replace('(', '_').replace(')', '')} ON {ix}")
    tables = {name: con.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in
              ("reports", "ratings", "estimates", "equity_notes", "catalysts", "themes", "entities", "macro_calls", "sector", "chains", "picks",
               "summaries", "deep_summaries")}
    info = {"schema_version": SCHEMA_VERSION, "tool": TOOL, "built_at": now_iso(), "source_dir": "rag_data/burn_rescue_20260725/products",
            "rule": "同一篇多条时取通过校验的最后一条；第二轮（r2）在后", "unknown_report_ids": len(unknown)}
    con.executemany("INSERT INTO info VALUES (?, ?)", [(k, str(v)) for k, v in info.items()])
    ic = [r[0] for r in con.execute("PRAGMA integrity_check")]
    dist = {}
    for label, sql in (("rating_action", "SELECT rating_action, count(*) FROM ratings GROUP BY 1 ORDER BY 2 DESC LIMIT 8"),
                       ("v_votes", "SELECT v_votes, count(*) FROM ratings GROUP BY 1 ORDER BY 2 DESC"),
                       ("report_scope", "SELECT report_scope, count(*) FROM themes GROUP BY 1 ORDER BY 2 DESC LIMIT 8"),
                       ("cycle_view", "SELECT cycle_view, count(*) FROM sector GROUP BY 1 ORDER BY 2 DESC LIMIT 8"),
                       ("estimate_action", "SELECT action, count(*) FROM estimates GROUP BY 1 ORDER BY 2 DESC LIMIT 8")):
        dist[label] = [[str(a)[:24], b] for a, b in con.execute(sql)]
    checks = {"target_numeric": con.execute("SELECT count(*) FROM ratings WHERE typeof(target_value) IN ('integer','real')").fetchone()[0],
              "target_text": con.execute("SELECT count(*) FROM ratings WHERE typeof(target_value) = 'text'").fetchone()[0],
              "ratings_with_votes": con.execute("SELECT count(*) FROM ratings WHERE v_votes IS NOT NULL").fetchone()[0],
              "orphans": sum(con.execute(f"SELECT count(*) FROM {t} WHERE report_id NOT IN (SELECT report_id FROM reports)").fetchone()[0]
                             for t in tables if t != "reports")}
    con.execute("PRAGMA journal_mode=DELETE")
    con.close()
    changed = [k for k, relp, _ in FACT_FILES if ((BURN / relp).stat().st_size, (BURN / relp).stat().st_mtime_ns) != sigs[k]]
    errors = []
    if ic != ["ok"]:
        errors.append(f"integrity_check: {ic[:3]}")
    for name, n in tables.items():
        if n != len(T[name]):
            errors.append(f"表 {name} 写入 {n} 行，应为 {len(T[name])} 行")
    if checks["orphans"]:
        errors.append(f"有 {checks['orphans']} 行的研报编号不在 reports 表里")
    if changed:
        errors.append(f"读取期间成果文件变了：{changed}")
    used = {"t3": len(t3), "t4": len(t4), "t5": len(t5), "t6+r2": len(t6), "t7": len(t7), "t7v5": len(t7v5), "t8": len(t8), "t9+r2": len(t9)}
    res = {"ok": not errors, "at": now_iso(), "tool": TOOL, "file": str(out), "bytes": out.stat().st_size, "tables": tables, "used_reports": used,
           "sources": [dict(zip(("key", "path", "bytes", "sha256", "rows", "bad_lines", "distinct_reports"), r)) for r in src_rows],
           "unknown_report_ids": unknown[:20], "n_unknown": len(unknown), "checks": checks, "dist": dist,
           "secs": round(time.time() - t0, 1), "errors": errors}
    FACTS.mkdir(parents=True, exist_ok=True)
    write_json(FACTS / "step_build.json", res)
    lines = ["# 7 月抽取成果并表 · 结果", "", f"生成：{res['at']} · {TOOL} · 只有数字和分类标签，没有研报内容", "",
             "## 各表行数", "", "| 表 | 行数 |", "|---|---|"] + [f"| {k} | {v:,} |" for k, v in tables.items()] + \
            ["", "## 来源文件", "", "| 文件 | 行数 | 坏行 | 研报数 |", "|---|---|---|---|"] + \
            [f"| {r[1].split('products/')[1]} | {r[4]:,} | {r[5]} | {r[6]:,} |" for r in src_rows] + \
            ["", "## 每份成果去重后的研报数", "", "、".join(f"{k} {v:,}" for k, v in used.items()), "",
             "## 核对", "", f"- 完整性检查：{ic[0] if ic else ''}",
             f"- 评级表里有投票核对结果的：{checks['ratings_with_votes']:,} / {tables['ratings']:,}",
             f"- 目标价是数字的 {checks['target_numeric']:,} 行，是文本的 {checks['target_text']:,} 行，其余为空",
             f"- 研报编号不在旧库里的：{len(unknown)}", "", "## 分类字段分布（前 8）", ""] + \
            [f"- {k}：" + "、".join(f"{a} {b:,}" for a, b in v) for k, v in dist.items()]
    write_text(FACTS / "facts_report.md", "\n".join(lines) + "\n")
    guard_check("facts-build 结束")
    if errors:
        for e in errors:
            print(f"  ✖ {e}", file=sys.stderr)
        die("成果库没通过。停下，把这段输出交给 Claude。", EXIT_CHECK)
    if unknown:
        say(f"提醒：有 {len(unknown)} 个研报编号不在旧库里（已照常装入，写进回报）")
    say(f"✓ 成果库建好：{len(tables)} 张表共 {sum(tables.values()):,} 行，{out.stat().st_size / 1e6:.0f} MB；评级 {tables['ratings']:,} 篇、"
        f"盈利预测 {tables['estimates']:,} 条、主题 {tables['themes']:,} 篇、行业深度 {tables['sector']:,} 篇、摘要 {tables['summaries']:,} 篇、"
        f"深摘要 {tables['deep_summaries']:,} 篇；完整性检查 ok（用时 {res['secs'] / 60:.1f} 分）。下一步：facts-publish")


def cmd_facts_publish(args) -> None:
    acquire_lock(FACTS / "facts.lock", "D 卡的步骤")
    b = read_json(FACTS / "step_build.json") if (FACTS / "step_build.json").exists() else None
    if not b or not b.get("ok"):
        die("成果库还没建好；先运行 facts-build")
    guard_check("facts-publish 开始")
    mp = image_mount()
    src = mp / FACTS_NAME / "facts.db"
    if not src.exists() or src.stat().st_size != b["bytes"]:
        die("映像里的成果库和记录对不上；重新运行 facts-build")
    if b["bytes"] >= MAX_SHARD_BYTES:
        die("成果库超过 FAT32 能放的大小。停下，把这句话交给 Claude。", EXIT_CHECK)
    man_path = V2 / "MANIFEST_facts.json"
    if man_path.exists():
        man = read_json(man_path)
        if man.get("built_at") == b["at"] and (V2 / "facts.db").exists() and (V2 / "facts.db").stat().st_size == man["bytes"]:
            say(f"✓ 已发布过（{man['published_at']}）。下一步：mig-detach，然后回报。")
            return
        die(f"{V2} 里已经有另一版 facts.db。不要覆盖，停下，把这句话交给 Claude。", EXIT_CHECK)
    if (V2 / "facts.db").exists():
        die(f"{V2} 里已经有 facts.db 但没有清单。不要覆盖，停下，把这句话交给 Claude。", EXIT_CHECK)
    V2.mkdir(parents=True, exist_ok=True)
    r = copy_hashed(src, V2 / "facts.db")
    if not r["same"]:
        die("facts.db 复制后校验不一致。停下，把这句话交给 Claude。", EXIT_CHECK)
    con = sqlite3.connect(ro_uri(V2 / "facts.db"), uri=True)
    try:
        qc = con.execute("PRAGMA quick_check").fetchone()[0]
        tables = {name: con.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in b["tables"]}
    finally:
        con.close()
    if qc != "ok" or tables != b["tables"]:
        die(f"发布后的 facts.db 核对没通过：quick_check={qc}。停下，把这段输出交给 Claude。", EXIT_CHECK)
    man = {"schema_version": SCHEMA_VERSION, "tool": TOOL, "published_at": now_iso(), "built_at": b["at"], "name": "facts.db",
           "bytes": r["bytes"], "sha256": r["sha256"], "tables": tables, "sources": b["sources"]}
    write_json(man_path, man)
    write_text(V2 / "README_facts.md", FACTS_README)
    write_json(FACTS / "step_publish.json", {"ok": True, "at": man["published_at"], "tool": TOOL, "bytes": r["bytes"], "sha256": r["sha256"]})
    guard_check("facts-publish 结束")
    say(f"✓ 已发布到 {V2 / 'facts.db'}：{r['bytes'] / 1e6:.0f} MB，{len(tables)} 张表共 {sum(tables.values()):,} 行；复制后校验一致，只读打开检查通过。"
        "下一步：mig-detach，然后回报。")


# ----------------------------------------------------------------------------- 通用

def cmd_guard(args) -> None:
    guard_check("guard")
    base = read_json(WORK / "guard_baseline.json")
    say(f"✓ 受保护文件未变（基线记录于 {base['recorded_at']}，共 {len(base['files'])} 个）")


def cmd_status(args) -> None:
    say(f"{TOOL} · 研报库 {LIB_ROOT} · 工作目录 {WORK}")
    say("— A 卡 全库体检与补正文")
    if not (SCAN / "plan.json").exists():
        say("  还没有清单。下一步：scan-plan")
    else:
        plan = read_json(SCAN / "plan.json")
        say(f"  清单 {plan['total']:,} 篇，{plan['shards']} 片")
        all_ok = True
        for k in range(1, plan["shards"] + 1):
            rows, _ = load_rows(SCAN / f"shard_{k}.jsonl", repair=False)
            total = plan["per_shard"][str(k)]["total"]
            cp = SCAN / f"check_shard_{k}.json"
            chk = "已通过核对" if cp.exists() and read_json(cp).get("ok") else ("未核对" if len(rows) >= total else "进行中")
            all_ok &= chk == "已通过核对"
            say(f"  第 {k} 片：{len(rows):,}/{total:,}  {chk}")
        if (WORK / "scan_merge.json").exists():
            say("  汇总已完成（scan_report.md）")
        elif all_ok:
            say("  四片都已通过。下一步：scan-merge")
    say("— B 卡 全文库合并与盘点")
    order = [("preflight", "mig-preflight"), ("image", "mig-image"), ("copy", "mig-copy"), ("merge", "mig-merge"),
             ("ocr", "mig-ocr"), ("inventory", "mig-inventory")]
    nxt = None
    for step, cmd in order:
        d = mig_done(step)
        say(f"  {cmd}: {'完成 ' + d.get('at', '') if d else '未完成'}")
        if not d and not nxt:
            nxt = cmd
    say(f"  下一步：{nxt}" if nxt else "  六步都已完成。")
    say("— C 卡 建分片并发布")
    if not (BUILD / "plan.json").exists():
        say("  还没有建库计划。下一步：build-plan")
    else:
        plan = read_json(BUILD / "plan.json")
        steps = [(f"text_{sh}", f"build-text（分片 {sh}）") for sh in plan["shards"]] + [
            ("meta", "build-meta"), ("verify", "build-verify"), ("publish", "build-publish")]
        nxt = None
        for step, cmd in steps:
            d = build_done(step)
            say(f"  {cmd}: {'完成 ' + d.get('at', '') if d else '未完成'}")
            if not d and not nxt:
                nxt = "build-text --shard all" if step.startswith("text_") else cmd
        say(f"  下一步：{nxt}" if nxt else "  全部完成。")
    say("— D 卡 抽取成果并表")
    fb = read_json(FACTS / "step_build.json") if (FACTS / "step_build.json").exists() else {}
    fp = read_json(FACTS / "step_publish.json") if (FACTS / "step_publish.json").exists() else {}
    say(f"  facts-build: {'完成 ' + fb.get('at', '') if fb.get('ok') else '未完成'}")
    say(f"  facts-publish: {'完成 ' + fp.get('at', '') if fp.get('ok') else '未完成'}")
    say("  全部完成。" if fp.get("ok") else f"  下一步：{'facts-publish' if fb.get('ok') else 'facts-build'}")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="dbv2_kit", description="研报库 v2 升级工具（G-022）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("guard").set_defaults(fn=cmd_guard)
    p = sub.add_parser("scan-plan")
    p.add_argument("--shards", default=4)
    p.add_argument("--sample", default=0, help="仅测试用：只取这么多篇")
    p.set_defaults(fn=cmd_scan_plan)
    p = sub.add_parser("scan")
    p.add_argument("--shard", required=True)
    p.add_argument("--limit", default=0)
    p.add_argument("--minutes", default=0)
    p.set_defaults(fn=cmd_scan)
    p = sub.add_parser("scan-check")
    p.add_argument("--shard", required=True)
    p.set_defaults(fn=cmd_scan_check)
    sub.add_parser("scan-merge").set_defaults(fn=cmd_scan_merge)
    for name, fn in (("mig-preflight", cmd_mig_preflight), ("mig-image", cmd_mig_image), ("mig-copy", cmd_mig_copy),
                     ("mig-merge", cmd_mig_merge), ("mig-ocr", cmd_mig_ocr), ("mig-inventory", cmd_mig_inventory),
                     ("mig-detach", cmd_mig_detach)):
        sub.add_parser(name).set_defaults(fn=fn)
    sub.add_parser("build-plan").set_defaults(fn=cmd_build_plan)
    p = sub.add_parser("build-text")
    p.add_argument("--shard", required=True)
    p.set_defaults(fn=cmd_build_text)
    for name, fn in (("build-meta", cmd_build_meta), ("build-verify", cmd_build_verify), ("build-publish", cmd_build_publish),
                     ("facts-build", cmd_facts_build), ("facts-publish", cmd_facts_publish)):
        sub.add_parser(name).set_defaults(fn=fn)
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
