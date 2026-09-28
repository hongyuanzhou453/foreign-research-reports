#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
数据库模块
SQLite存储：PDF元数据、文本分块、摘要、全文检索索引
"""

import os
import json
import sqlite3
from contextlib import contextmanager
from typing import Optional

from .config import DB_PATH, DATA_DIR


def get_db_path() -> str:
    """获取数据库路径，确保目录存在"""
    os.makedirs(DATA_DIR, exist_ok=True)
    return DB_PATH


@contextmanager
def get_connection():
    """获取数据库连接的上下文管理器"""
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
    finally:
        conn.close()


def init_db():
    """初始化数据库表结构"""
    with get_connection() as conn:
        # PDF报告主表
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filepath TEXT UNIQUE NOT NULL,
                filename TEXT NOT NULL,
                year TEXT NOT NULL,
                broker TEXT DEFAULT '',
                broker_raw TEXT DEFAULT '',
                date TEXT DEFAULT '',
                topic TEXT DEFAULT '',
                company_name TEXT DEFAULT '',
                stock_code TEXT DEFAULT '',
                industry_l1 TEXT DEFAULT '',
                industry_l2 TEXT DEFAULT '',
                is_industry_report INTEGER DEFAULT 1,
                rating TEXT DEFAULT '',
                rating_action TEXT DEFAULT '',
                -- 新增字段
                full_text TEXT DEFAULT '',
                page_count INTEGER DEFAULT 0,
                text_length INTEGER DEFAULT 0,
                has_summary INTEGER DEFAULT 0,
                summary TEXT DEFAULT '',
                is_image_pdf INTEGER DEFAULT 0,
                processed_at TEXT DEFAULT '',
                summary_at TEXT DEFAULT ''
            )
        """)
        
        # 文本分块表
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_id INTEGER NOT NULL,
                chunk_id INTEGER NOT NULL,
                text TEXT NOT NULL,
                page_start INTEGER DEFAULT 0,
                page_end INTEGER DEFAULT 0,
                char_offset INTEGER DEFAULT 0,
                FOREIGN KEY (report_id) REFERENCES reports(id) ON DELETE CASCADE
            )
        """)
        
        # 全文检索索引（FTS5）
        conn.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                text,
                report_id UNINDEXED,
                chunk_id UNINDEXED,
                content='chunks',
                content_rowid='id'
            )
        """)
        
        # FTS触发器：插入时同步
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
                INSERT INTO chunks_fts(rowid, text, report_id, chunk_id)
                VALUES (new.id, new.text, new.report_id, new.chunk_id);
            END
        """)
        
        # FTS触发器：删除时同步
        conn.execute("""
            CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
                INSERT INTO chunks_fts(chunks_fts, rowid, text, report_id, chunk_id)
                VALUES ('delete', old.id, old.text, old.report_id, old.chunk_id);
            END
        """)
        
        # 索引
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_year ON reports(year)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_broker ON reports(broker)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_industry_l1 ON reports(industry_l1)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_company ON reports(company_name)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_date ON reports(date)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_report_id ON chunks(report_id)")
        
        conn.commit()
        print("✅ 数据库初始化完成")


def import_meta_from_jsonl(year: str, jsonl_path: str):
    """从classify_reports生成的JSONL导入缺失元数据。

    注意：此函数使用 INSERT OR IGNORE，不会更新已存在报告的分类、
    公司名或 ticker。需要同步最新版分类时，使用 rag_system/sync_metadata.py。
    """
    if not os.path.exists(jsonl_path):
        print(f"⚠️ JSONL文件不存在: {jsonl_path}")
        return 0
    
    imported = 0
    with get_connection() as conn:
        with open(jsonl_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                r = json.loads(line)
                
                try:
                    conn.execute("""
                        INSERT OR IGNORE INTO reports 
                        (filepath, filename, year, broker, broker_raw, date, topic,
                         company_name, stock_code, industry_l1, industry_l2,
                         is_industry_report, rating, rating_action)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        r['filepath'], r['filename'], year, r['broker'], r['broker_raw'],
                        r['date'], r['topic'], r['company_name'], r['stock_code'],
                        r['industry_l1'], r['industry_l2'],
                        1 if r['is_industry_report'] else 0, r['rating'], r['rating_action']
                    ))
                    imported += 1
                except sqlite3.IntegrityError:
                    pass  # 已存在，跳过
        
        conn.commit()
    
    print(f"✅ 导入 {year} 年元数据: {imported:,} 条")
    return imported


def update_report_text(report_id: int, full_text: str, page_count: int,
                       text_length: int, is_image: bool = False):
    """更新报告的全文内容"""
    with get_connection() as conn:
        conn.execute("""
            UPDATE reports 
            SET full_text = ?, page_count = ?, text_length = ?, 
                is_image_pdf = ?, processed_at = datetime('now')
            WHERE id = ?
        """, (full_text, page_count, text_length, 1 if is_image else 0, report_id))
        conn.commit()


def mark_report_extraction_failed(report_id: int, reason: str = ""):
    """标记报告文本提取失败。

    text_length = -1 是失败哨兵：让 get_unprocessed_reports 的
    `text_length = 0` 队列不再反复取回同一批失败记录。
    全仓「已完成」统计一律用 `text_length > 0`，不受 -1 影响。
    失败记录通过 get_failed_reports 查询，不会静默消失。
    """
    with get_connection() as conn:
        conn.execute("""
            UPDATE reports
            SET text_length = -1, processed_at = datetime('now')
            WHERE id = ?
        """, (report_id,))
        conn.commit()


def get_failed_reports(year: str = "", limit: int = 0) -> list[dict]:
    """获取文本提取失败的报告（text_length = -1）"""
    sql = """
        SELECT id, filepath, filename, year, broker, date, topic,
               company_name, industry_l1, industry_l2, processed_at
        FROM reports
        WHERE text_length = -1
    """
    params: list = []
    if year:
        sql += " AND year = ?"
        params.append(year)
    sql += " ORDER BY date DESC"
    if limit > 0:
        sql += " LIMIT ?"
        params.append(limit)
    with get_connection() as conn:
        return [dict(row) for row in conn.execute(sql, params)]


def reset_failed_reports(year: str = "") -> int:
    """把失败记录放回待处理队列（-1 → 0）。修好提取器后重试用。"""
    sql = "UPDATE reports SET text_length = 0 WHERE text_length = -1"
    params: list = []
    if year:
        sql += " AND year = ?"
        params.append(year)
    with get_connection() as conn:
        cursor = conn.execute(sql, params)
        conn.commit()
        return cursor.rowcount


def update_report_summary(report_id: int, summary: str):
    """更新报告摘要"""
    with get_connection() as conn:
        conn.execute("""
            UPDATE reports 
            SET summary = ?, has_summary = 1, summary_at = datetime('now')
            WHERE id = ?
        """, (summary, report_id))
        conn.commit()


def insert_chunks(report_id: int, chunks: list):
    """批量插入文本分块"""
    with get_connection() as conn:
        # 先删除旧分块
        conn.execute("DELETE FROM chunks WHERE report_id = ?", (report_id,))
        
        for chunk in chunks:
            conn.execute("""
                INSERT INTO chunks (report_id, chunk_id, text, page_start, page_end, char_offset)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (report_id, chunk.chunk_id, chunk.text, chunk.page_start, 
                  chunk.page_end, chunk.char_offset))
        
        conn.commit()


def get_unprocessed_reports(year: str, limit: int = 100) -> list[dict]:
    """获取未处理文本的报告列表"""
    with get_connection() as conn:
        cursor = conn.execute("""
            SELECT id, filepath, filename, year, broker, date, topic,
                   company_name, industry_l1, industry_l2
            FROM reports 
            WHERE year = ? AND text_length = 0
            ORDER BY date DESC
            LIMIT ?
        """, (year, limit))
        return [dict(row) for row in cursor.fetchall()]


def get_unsummarized_reports(year: str, limit: int = 100) -> list[dict]:
    """获取未生成摘要的报告列表（已有文本）"""
    with get_connection() as conn:
        cursor = conn.execute("""
            SELECT id, filepath, filename, year, broker, date, topic,
                   company_name, industry_l1, industry_l2, full_text
            FROM reports 
            WHERE year = ? AND text_length > 0 AND has_summary = 0
            ORDER BY date DESC
            LIMIT ?
        """, (year, limit))
        return [dict(row) for row in cursor.fetchall()]


def search_bm25(query: str, year: str = "", industry_l1: str = "",
                broker: str = "", company: str = "",
                limit: int = 20) -> list[dict]:
    """
    使用SQLite FTS5进行全文检索
    返回匹配的分块及其关联的报告信息
    """
    with get_connection() as conn:
        # 构建FTS查询
        # 对中文查询做简单的分词处理（按字分割作为前缀匹配）
        fts_query = _build_fts_query(query)
        
        sql = """
            SELECT 
                c.id as chunk_id, c.text, c.page_start, c.page_end,
                r.id as report_id, r.filepath, r.filename, r.year,
                r.broker, r.date, r.topic, r.company_name, r.stock_code,
                r.industry_l1, r.industry_l2, r.rating, r.summary
            FROM chunks_fts cf
            JOIN chunks c ON cf.rowid = c.id
            JOIN reports r ON c.report_id = r.id
            WHERE cf.text MATCH ?
        """
        params = [fts_query]
        
        # 添加过滤条件
        conditions = []
        if year:
            conditions.append("r.year = ?")
            params.append(year)
        if industry_l1:
            conditions.append("r.industry_l1 = ?")
            params.append(industry_l1)
        if broker:
            conditions.append("r.broker = ?")
            params.append(broker)
        if company:
            conditions.append("r.company_name LIKE ?")
            params.append(f"%{company}%")
        
        if conditions:
            sql += " AND " + " AND ".join(conditions)
        
        sql += " ORDER BY cf.rank LIMIT ?"
        params.append(limit)
        
        try:
            cursor = conn.execute(sql, params)
            return [dict(row) for row in cursor.fetchall()]
        except sqlite3.OperationalError as e:
            # FTS查询语法错误时，回退到LIKE搜索
            print(f"⚠️ FTS查询失败，回退到LIKE搜索: {e}")
            return _search_like(conn, query, year, industry_l1, broker, company, limit)


def _build_fts_query(query: str) -> str:
    """构建FTS5查询表达式"""
    # 清理特殊字符
    query = query.replace('"', '').replace("'", '').replace("*", "")
    if not query:
        return "*"
    
    # 对于中文，按字符分割构建OR查询
    # 对于英文/数字，保留原词
    tokens = []
    for char in query:
        if '\u4e00' <= char <= '\u9fff':
            tokens.append(f'"{char}"')
        elif char.isalnum() or char.isspace():
            tokens.append(char)
    
    # 简化：直接用整个查询字符串作为短语匹配
    return f'"{query}"'


def _search_like(conn, query: str, year: str = "", industry_l1: str = "",
                 broker: str = "", company: str = "", limit: int = 20) -> list[dict]:
    """LIKE回退搜索"""
    sql = """
        SELECT 
            c.id as chunk_id, c.text, c.page_start, c.page_end,
            r.id as report_id, r.filepath, r.filename, r.year,
            r.broker, r.date, r.topic, r.company_name, r.stock_code,
            r.industry_l1, r.industry_l2, r.rating, r.summary
        FROM chunks c
        JOIN reports r ON c.report_id = r.id
        WHERE c.text LIKE ?
    """
    params = [f"%{query}%"]
    
    conditions = []
    if year:
        conditions.append("r.year = ?")
        params.append(year)
    if industry_l1:
        conditions.append("r.industry_l1 = ?")
        params.append(industry_l1)
    if broker:
        conditions.append("r.broker = ?")
        params.append(broker)
    if company:
        conditions.append("r.company_name LIKE ?")
        params.append(f"%{company}%")
    
    if conditions:
        sql += " AND " + " AND ".join(conditions)
    
    sql += " LIMIT ?"
    params.append(limit)
    
    cursor = conn.execute(sql, params)
    return [dict(row) for row in cursor.fetchall()]


def get_stats() -> dict:
    """获取数据库统计信息"""
    with get_connection() as conn:
        stats = {}
        
        # 总报告数
        stats['total_reports'] = conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
        stats['processed_reports'] = conn.execute("SELECT text_length > 0 FROM reports WHERE text_length > 0").fetchone()
        stats['processed'] = conn.execute("SELECT COUNT(*) FROM reports WHERE text_length > 0").fetchone()[0]
        stats['summarized'] = conn.execute("SELECT COUNT(*) FROM reports WHERE has_summary = 1").fetchone()[0]
        stats['total_chunks'] = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        
        # 按年份统计
        year_stats = {}
        for row in conn.execute("""
            SELECT year, COUNT(*) as total,
                   SUM(CASE WHEN text_length > 0 THEN 1 ELSE 0 END) as processed,
                   SUM(CASE WHEN has_summary = 1 THEN 1 ELSE 0 END) as summarized
            FROM reports GROUP BY year
        """):
            year_stats[row[0]] = {
                'total': row[1], 'processed': row[2], 'summarized': row[3]
            }
        stats['by_year'] = year_stats
        
        # 按行业统计
        industry_stats = {}
        for row in conn.execute("""
            SELECT industry_l1, COUNT(*) FROM reports GROUP BY industry_l1 ORDER BY COUNT(*) DESC
        """):
            industry_stats[row[0]] = row[1]
        stats['by_industry'] = industry_stats
        
        return stats
