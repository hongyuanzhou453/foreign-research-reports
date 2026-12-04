#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v2db — 研报全文库 v2 的只读入口（可以当库用，也可以当命令用）

命令：
  /opt/anaconda3/bin/python3 -B dbv2/v2db.py stats
  /opt/anaconda3/bin/python3 -B dbv2/v2db.py search "price target" --since 2026-07-01 --broker 高盛 --limit 10
  /opt/anaconda3/bin/python3 -B dbv2/v2db.py search "目标价" --snippets 1
  /opt/anaconda3/bin/python3 -B dbv2/v2db.py show 26070            # 一篇研报的目录信息；加 --text 输出全文
  /opt/anaconda3/bin/python3 -B dbv2/v2db.py ratings --code NVDA   # 评级与目标价时间线（来自 facts.db）
  /opt/anaconda3/bin/python3 -B dbv2/v2db.py moves --kind rating --since 2025-10-01      # 评级上调、下调
  /opt/anaconda3/bin/python3 -B dbv2/v2db.py moves --kind target --min-pct 20 --sort pct # 目标价变动 20% 以上，按幅度排
  /opt/anaconda3/bin/python3 -B dbv2/v2db.py sql --db facts "SELECT rating_action, count(*) FROM ratings GROUP BY 1"

当库用：
  import sys; sys.path.insert(0, "dbv2"); import v2db
  db = v2db.V2()
  hits = db.search("tariff", since="2026-09-01", limit=20)   # 每项是一篇研报：id、date、broker、filename、hits …
  text = db.text(hits[0]["id"])                               # 全文
  rows = db.chunks(hits[0]["id"])                             # 切片

只读：用 immutable=1 打开，不加锁、不写任何文件。检索先在全文索引里取命中的切片，再按研报汇总，
按“命中的切片数”排序（同分按日期新的在前）。含中文的查询走中文索引（逐字短语；用空格隔开的几个词要同时出现）。
内容完全相同的重复文件只返回存放正文的那一篇。
"""
import argparse
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import quote

ROOT = Path(os.environ.get("V2DB_DIR") or (Path(__file__).resolve().parent.parent / "rag_data" / "v2"))
ID_MULT = 100000
CJK = re.compile(r"[㐀-鿿]")
TOKEN = re.compile(r"[㐀-鿿]|[0-9A-Za-z]+")


def _open(path: Path):
    return sqlite3.connect("file:" + quote(str(path)) + "?mode=ro&immutable=1", uri=True)


def _phrase(s: str) -> str:
    toks = [t.lower() for t in TOKEN.findall(s)]
    return '"' + " ".join(toks) + '"' if toks else ""


def fts_plan(query: str) -> tuple:
    """返回 (表名, MATCH 表达式, 备用表达式)。
    含中文 → 中文索引：按空格分成几个词，每个词是逐字短语，词与词之间是“都要出现”（同一个切片里）。
    不含中文 → 英文索引，原样支持 FTS5 语法（AND / OR / NOT / "短语" / 前缀*）；语法有错时退回整句短语。"""
    if CJK.search(query):
        parts = [p for p in (_phrase(w) for w in query.split()) if p]
        return "chunks_cjk", " AND ".join(parts), None
    return "chunks_fts", query, _phrase(query)


class V2:
    def __init__(self, root=None):
        self.root = Path(root or ROOT)
        mp = self.root / "MANIFEST.json"
        if not mp.exists():
            raise FileNotFoundError(f"{self.root} 里没有 MANIFEST.json：v2 还没有发布")
        self.manifest = json.loads(mp.read_text(encoding="utf-8"))
        self.meta = _open(self.root / "meta.db")
        self.meta.row_factory = sqlite3.Row
        self.shards = {sh: _open(self.root / f"text_{sh}.db") for sh in self.manifest["shards"]}
        self.facts = _open(self.root / "facts.db") if (self.root / "facts.db").exists() else None
        self._rows = None

    def _all(self) -> dict:
        if self._rows is None:
            self._rows = {r["id"]: dict(r) for r in self.meta.execute(
                "SELECT id, uid, rel, filename, year, month, shard, broker, date, topic, company_name, stock_code, industry_l1, "
                "pages, tier, dup_n, text_source, text_id, text_shard, text_chars, n_chunks FROM reports")}
        return self._rows

    def report(self, key) -> dict:
        """按编号、uid 或路径取一篇研报的目录信息。"""
        if isinstance(key, int) or str(key).isdigit():
            row = self.meta.execute("SELECT * FROM reports WHERE id = ?", (int(key),)).fetchone()
        else:
            row = self.meta.execute("SELECT * FROM reports WHERE uid = ? OR rel = ? ORDER BY id LIMIT 1", (key, key)).fetchone()
        return dict(row) if row else None

    def chunks(self, report_id: int) -> list:
        r = self.report(report_id)
        if not r or not r["text_id"]:
            return []
        tid = r["text_id"]
        return [dict(zip(("chunk_id", "text", "page_start", "page_end", "char_offset"), x)) for x in self.shards[r["text_shard"]].execute(
            "SELECT chunk_id, text, page_start, page_end, char_offset FROM chunks WHERE id BETWEEN ? AND ? ORDER BY id",
            (tid * ID_MULT, tid * ID_MULT + ID_MULT - 1))]

    def text(self, report_id: int) -> str:
        out, pos = [], 0
        for c in self.chunks(report_id):
            off = c["char_offset"]
            out.append(c["text"][max(0, pos - off):])
            pos = max(pos, off + len(c["text"]))
        return "".join(out)

    def search(self, query: str, limit: int = 20, since: str = None, until: str = None, broker: str = None,
               company: str = None, code: str = None, shard: str = None, sort: str = "hits", snippets: int = 0) -> list:
        table, expr, fallback = fts_plan(query)
        rows = self._all()
        hits, first = Counter(), {}
        for sh, con in self.shards.items():
            if shard and sh != shard:
                continue
            try:
                cur = con.execute(f"SELECT rowid FROM {table} WHERE {table} MATCH ?", (expr,))
                ids = [r[0] for r in cur]
            except sqlite3.OperationalError:
                if not fallback:
                    raise
                ids = [r[0] for r in con.execute(f"SELECT rowid FROM {table} WHERE {table} MATCH ?", (fallback,))]
            for cid in ids:
                rid = cid // ID_MULT
                hits[rid] += 1
                lst = first.setdefault(rid, [])
                if len(lst) < max(1, snippets):
                    lst.append(cid)
        out = []
        for rid, n in hits.items():
            r = rows.get(rid)
            if not r:
                continue
            d = r["date"] or ""
            if since and (not d or d < since):
                continue
            if until and (not d or d > until):
                continue
            if broker and broker not in (r["broker"] or ""):
                continue
            if company and company.lower() not in ((r["company_name"] or "") + " " + (r["filename"] or "")).lower():
                continue
            if code and code.lower() not in (r["stock_code"] or "").lower():
                continue
            out.append({**r, "hits": n})
        out.sort(key=(lambda r: (r["date"] or "", r["hits"])) if sort == "date" else (lambda r: (r["hits"], r["date"] or "")), reverse=True)
        total = len(out)
        out = out[:limit]
        if snippets:
            terms = [t for t in TOKEN.findall(query) if len(t) > 1 or CJK.match(t)]
            cjk_words = [w for w in query.split() if CJK.search(w)]
            needle = cjk_words[0] if cjk_words else (max(terms, key=len) if terms else "")
            for r in out:
                r["snippets"] = []
                con = self.shards[r["text_shard"]]
                for cid in first.get(r["id"], [])[:snippets]:
                    text = con.execute("SELECT text FROM chunks WHERE id = ?", (cid,)).fetchone()[0]
                    k = text.lower().find(needle.lower()) if needle else -1
                    k = max(0, k)
                    r["snippets"].append(re.sub(r"\s+", " ", text[max(0, k - 70):k + 110]).strip())
        for r in out:
            r["total_reports"] = total
        return out

    _RT = ("SELECT r.report_id, r.date, r.broker, r.stock_code, r.company_name, t.ticker, t.rating_prior, t.rating_current, t.rating_action, "
           "t.target_prior, t.target_value, t.target_currency, t.v_rating, t.v_target, t.v_votes, "
           "CASE WHEN typeof(t.target_value) IN ('integer','real') AND typeof(t.target_prior) IN ('integer','real') AND t.target_prior > 0 "
           "THEN round(100.0 * (t.target_value - t.target_prior) / t.target_prior, 1) END AS pct, r.filename "
           "FROM ratings t JOIN reports r USING (report_id)")
    _RT_COLS = ("report_id", "date", "broker", "stock_code", "company_name", "ticker", "rating_prior", "rating_current", "rating_action",
                "target_prior", "target_value", "target_currency", "v_rating", "v_target", "v_votes", "pct", "filename")

    def _facts(self):
        if self.facts is None:
            raise FileNotFoundError(f"{self.root} 里没有 facts.db")
        return self.facts

    def _rt(self, where: list, args: list, order: str, limit: int) -> list:
        sql = f"SELECT * FROM ({self._RT}) WHERE {' AND '.join(where) or '1=1'} ORDER BY {order} LIMIT ?"
        return [dict(zip(self._RT_COLS, r)) for r in self._facts().execute(sql, args + [limit])]

    @staticmethod
    def _rt_filters(code, company, broker, since, until) -> tuple:
        where, args = [], []
        if code:
            where.append("(stock_code LIKE ? OR ticker LIKE ?)")
            args += [code + "%", code + "%"]
        if company:
            where.append("(company_name LIKE ? OR filename LIKE ?)")
            args += ["%" + company + "%", "%" + company + "%"]
        if broker:
            where.append("broker LIKE ?")
            args.append("%" + broker + "%")
        if since:
            where.append("date >= ?")
            args.append(since)
        if until:
            where.append("date <= ?")
            args.append(until)
        return where, args

    def ratings(self, code: str = None, company: str = None, broker: str = None, since: str = None, until: str = None, limit: int = 200) -> list:
        """评级与目标价时间线，按日期排。来自 7 月的抽取成果（facts.db），只覆盖编号 1–26069 里抽过评级的研报。"""
        where, args = self._rt_filters(code, company, broker, since, until)
        return self._rt(where, args, "date, broker, report_id", limit)

    def moves(self, kind: str = "all", min_pct: float = 0.0, code: str = None, company: str = None, broker: str = None,
              since: str = None, until: str = None, sort: str = "date", limit: int = 50) -> list:
        """“变脸”候选。kind=rating：评级上调或下调；kind=target：目标价相对报告里写的上一次有变动；all：两者之一。
        pct 是目标价变动的百分比。这些是模型抽取的结果，用之前要回到原文核对。"""
        where, args = self._rt_filters(code, company, broker, since, until)
        thr = max(float(min_pct), 0.05)
        rating = "rating_action IN ('upgrade', 'downgrade')"
        target = "(pct IS NOT NULL AND abs(pct) >= ?)"
        if kind == "rating":
            where.append(rating)
        elif kind == "target":
            where.append(target)
            args.append(thr)
        else:
            where.append(f"({rating} OR {target})")
            args.append(thr)
        order = "abs(coalesce(pct, 0)) DESC, date DESC" if sort == "pct" else "date DESC, broker, report_id"
        return self._rt(where, args, order, limit)

    def sql(self, query: str, db: str = "meta", max_rows: int = 200) -> tuple:
        """只读执行一条 SELECT / WITH。db 可以是 meta、facts 或分片名（如 2025Q4）；查 facts 或分片时目录库挂在 meta 这个名字下，
        可以写 JOIN meta.reports m ON m.id = …。返回 (列名, 行)。"""
        q = query.strip().rstrip(";").strip()
        if ";" in q or not re.match(r"(?is)^(select|with)\b", q):
            raise ValueError("只接受一条 SELECT 或 WITH 语句")
        if db == "meta":
            path = self.root / "meta.db"
        elif db == "facts":
            path = self.root / "facts.db"
        elif db in self.shards:
            path = self.root / f"text_{db}.db"
        else:
            raise ValueError(f"没有这个库：{db}。可选：meta、facts、{'、'.join(self.shards)}")
        con = _open(path)
        try:
            con.execute("PRAGMA query_only=ON")
            if db != "meta":
                con.execute("ATTACH DATABASE ? AS meta", ("file:" + quote(str(self.root / "meta.db")) + "?mode=ro&immutable=1",))
            cur = con.execute(q)
            cols = [d[0] for d in cur.description or []]
            return cols, cur.fetchmany(max_rows)
        finally:
            con.close()

    def stats(self) -> dict:
        m = self.manifest
        out = {"published_at": m["published_at"], "reports": m["reports"], "chunks": m["chunks"],
               "with_text_ge500": m["with_text_ge500"], "coverage_by_year": m["coverage_by_year"],
               "files": {f["name"]: f["bytes"] for f in m["files"]}}
        fm = self.root / "MANIFEST_facts.json"
        if fm.exists():
            f = json.loads(fm.read_text(encoding="utf-8"))
            out["facts"] = {"published_at": f["published_at"], "bytes": f["bytes"], "tables": f["tables"]}
        return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="v2db", description="研报全文库 v2 的只读入口")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stats")
    p = sub.add_parser("search")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--since")
    p.add_argument("--until")
    p.add_argument("--broker")
    p.add_argument("--company")
    p.add_argument("--code")
    p.add_argument("--shard")
    p.add_argument("--sort", choices=("hits", "date"), default="hits")
    p.add_argument("--snippets", type=int, default=0, help="每篇附几段命中的上下文（含研报原文，不要贴进回报）")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("show")
    p.add_argument("key")
    p.add_argument("--text", action="store_true", help="输出全文（研报原文，不要贴进回报）")
    for name in ("ratings", "moves"):
        p = sub.add_parser(name)
        p.add_argument("--code")
        p.add_argument("--company")
        p.add_argument("--broker")
        p.add_argument("--since")
        p.add_argument("--until")
        p.add_argument("--limit", type=int, default=200 if name == "ratings" else 50)
        p.add_argument("--json", action="store_true")
        if name == "moves":
            p.add_argument("--kind", choices=("all", "rating", "target"), default="all")
            p.add_argument("--min-pct", type=float, default=0.0)
            p.add_argument("--sort", choices=("date", "pct"), default="date")
    p = sub.add_parser("sql")
    p.add_argument("query")
    p.add_argument("--db", default="meta")
    p.add_argument("--max-rows", type=int, default=200)
    p.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    db = V2()
    if args.cmd == "stats":
        print(json.dumps(db.stats(), ensure_ascii=False, indent=2))
    elif args.cmd == "search":
        res = db.search(args.query, limit=args.limit, since=args.since, until=args.until, broker=args.broker, company=args.company,
                        code=args.code, shard=args.shard, sort=args.sort, snippets=args.snippets)
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
            return
        print(f"共 {res[0]['total_reports'] if res else 0} 篇命中，显示前 {len(res)} 篇（编号 | 日期 | 机构 | 命中切片数 | 文件名）")
        for r in res:
            print(f"{r['id']:>6} | {r['date'] or '-':10} | {r['broker'] or '-'} | {r['hits']:>3} | {r['filename']}")
            for s in r.get("snippets", []):
                print(f"         … {s} …")
    elif args.cmd in ("ratings", "moves"):
        if args.cmd == "ratings":
            res = db.ratings(code=args.code, company=args.company, broker=args.broker, since=args.since, until=args.until, limit=args.limit)
        else:
            res = db.moves(kind=args.kind, min_pct=args.min_pct, code=args.code, company=args.company, broker=args.broker,
                           since=args.since, until=args.until, sort=args.sort, limit=args.limit)
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
            return

        def v(x):
            return "-" if x in (None, "") else (f"{x:g}" if isinstance(x, float) else str(x))
        print(f"{len(res)} 行（编号 | 日期 | 机构 | 代码 | 评级 原→现（动作）| 目标价 原→现 币种（变动%）| 投票核对后的评级 / 目标价 | 文件名）")
        for r in res:
            print(f"{r['report_id']:>6} | {v(r['date']):10} | {v(r['broker'])} | {v(r['stock_code'] or r['ticker'])} | "
                  f"{v(r['rating_prior'])}→{v(r['rating_current'])}（{v(r['rating_action'])}）| "
                  f"{v(r['target_prior'])}→{v(r['target_value'])} {v(r['target_currency'])}（{v(r['pct'])}）| "
                  f"{v(r['v_rating'])} / {v(r['v_target'])} | {r['filename']}")
    elif args.cmd == "sql":
        try:
            cols, rows = db.sql(args.query, db=args.db, max_rows=args.max_rows)
        except (ValueError, sqlite3.Error) as e:
            print(f"✖ {e}", file=sys.stderr)
            sys.exit(2)
        if args.json:
            print(json.dumps([dict(zip(cols, r)) for r in rows], ensure_ascii=False))
            return
        print(" | ".join(cols))
        for r in rows:
            print(" | ".join("-" if x is None else re.sub(r"\s+", " ", str(x))[:160] for x in r))
        print(f"（{len(rows)} 行{'，已截到上限' if len(rows) >= args.max_rows else ''}）")
    elif args.cmd == "show":
        r = db.report(args.key)
        if not r:
            print("没有这篇研报")
            sys.exit(1)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        if args.text:
            print(db.text(r["id"]))


if __name__ == "__main__":
    main()
