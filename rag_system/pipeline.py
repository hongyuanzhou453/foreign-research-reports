#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
批量处理Pipeline
1. 导入元数据 → 2. 提取PDF文本 → 3. 生成摘要
"""

import os
import sys
import time
import argparse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# 添加项目根目录到路径（与 app.py / run_summaries.py 一致）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rag_system.config import META_FILES, PDF_DIRS, DATA_DIR, SUMMARY_DIR, CHUNK_SIZE, CHUNK_OVERLAP
from rag_system.database import (
    init_db, import_meta_from_jsonl, get_unprocessed_reports,
    get_unsummarized_reports, update_report_text, update_report_summary,
    insert_chunks, get_stats, mark_report_extraction_failed
)
from rag_system.pdf_processor import process_pdf
from rag_system.mimo_client import batch_generate_summaries, generate_summary


@dataclass(frozen=True)
class Step2Outcome:
    attempted: int
    processed: int
    failed: int
    total_chunks: int
    stalled_batch: bool = False

    @property
    def zero_success_failure(self) -> bool:
        return self.stalled_batch or self.attempted > 0 and self.processed == 0


def step1_import_meta(year: str):
    """Step 1: 导入分类元数据"""
    print(f"\n{'='*60}")
    print(f"📋 Step 1: 导入 {year} 年分类元数据")
    print(f"{'='*60}")
    
    jsonl_path = META_FILES.get(year)
    if not jsonl_path:
        print(f"⚠️ 未找到 {year} 年的JSONL文件")
        return 0
    
    return import_meta_from_jsonl(year, jsonl_path)


def step2_extract_text(year: str, batch_size: int = 100, max_files: int = 0) -> Step2Outcome:
    """Step 2: 提取PDF文本并分块"""
    print(f"\n{'='*60}")
    print(f"📄 Step 2: 提取 {year} 年PDF文本")
    print(f"{'='*60}")
    
    processed = 0
    failed = 0
    attempted = 0
    total_chunks = 0
    stalled_batch = False
    
    while True:
        if max_files > 0 and attempted >= max_files:
            break

        limit = min(batch_size, max_files - attempted) if max_files > 0 else batch_size
        reports = get_unprocessed_reports(year, limit=limit)
        if not reports:
            break

        batch_attempted_before = attempted
        batch_processed_before = processed
        batch_failed_before = failed
        
        for r in reports:
            if max_files > 0 and attempted >= max_files:
                break

            attempted += 1
            try:
                full_text, chunks, is_image = process_pdf(
                    r['filepath'], 
                    chunk_size=CHUNK_SIZE,
                    overlap=CHUNK_OVERLAP
                )
                
                if full_text:
                    update_report_text(
                        r['id'], full_text,
                        page_count=max(c.page_end for c in chunks) + 1 if chunks else 0,
                        text_length=len(full_text),
                        is_image=is_image
                    )
                    
                    if chunks:
                        insert_chunks(r['id'], chunks)
                        total_chunks += len(chunks)
                    
                    processed += 1
                else:
                    mark_report_extraction_failed(r['id'], reason="empty_text")
                    failed += 1

            except Exception as e:
                print(f"  ⚠️ 处理失败: {r['filename']} — {e}")
                mark_report_extraction_failed(r['id'], reason=f"{type(e).__name__}: {e}")
                failed += 1
            
            # 进度显示
            if attempted % 50 == 0:
                print(f"  📊 已处理: {processed}, 失败: {failed}, 分块: {total_chunks}")

        # 真·卡死判据：一批取到了报告，但既没成功也没记录失败 → 记录未出队，
        # 下一次会取回同一批。根因修复（失败写 text_length=-1 出队）后，
        # 每条报告必落入 processed 或 failed，此条件不再因「整批都是 image PDF」误触发
        # ——那种批次会全部计入 failed 并出队，队列正常前进。保留作未来回归兜底。
        batch_made_no_progress = (
            attempted > batch_attempted_before
            and processed == batch_processed_before
            and failed == batch_failed_before
        )
        if batch_made_no_progress:
            stalled_batch = True
            print(
                "  ❌ 当前批次既无成功也无失败记录，疑似记录未出队；停止以避免死循环。"
            )
            break
    
    outcome = Step2Outcome(
        attempted=attempted,
        processed=processed,
        failed=failed,
        total_chunks=total_chunks,
        stalled_batch=stalled_batch,
    )
    print(f"\n✅ 文本提取完成:")
    print(f"   尝试: {attempted:,}, 成功: {processed:,}, 失败: {failed:,}, 总分块: {total_chunks:,}")
    return outcome


def step3_generate_summaries(year: str, batch_size: int = 50, max_files: int = 0):
    """Step 3: 调用MiMo API生成摘要"""
    print(f"\n{'='*60}")
    print(f"🤖 Step 3: 生成 {year} 年研报摘要")
    print(f"{'='*60}")
    
    total_summarized = 0
    attempted = 0
    
    while True:
        if max_files > 0 and attempted >= max_files:
            break

        limit = min(batch_size, max_files - attempted) if max_files > 0 else batch_size
        reports = get_unsummarized_reports(year, limit=limit)
        if not reports:
            break
        attempted += len(reports)
        
        # 批量生成摘要
        results = batch_generate_summaries(reports)
        
        # 更新数据库
        for report_id, summary in results.items():
            update_report_summary(report_id, summary)
            total_summarized += 1
        
        # 同时保存到文件
        os.makedirs(SUMMARY_DIR, exist_ok=True)
        year_summary_dir = os.path.join(SUMMARY_DIR, year)
        os.makedirs(year_summary_dir, exist_ok=True)
        
        for r in reports:
            if r['id'] in results and results[r['id']]:
                # 用 broker_date_topic 作为文件名
                safe_name = f"{r.get('broker', '未知')}_{r.get('date', '未知')}_{r.get('topic', '')[:30]}".replace('/', '_').replace(' ', '_')
                summary_path = os.path.join(year_summary_dir, f"{safe_name}.md")
                with open(summary_path, 'w', encoding='utf-8') as f:
                    f.write(results[r['id']])
    
    print(f"\n✅ 摘要生成完成: 尝试 {attempted:,} 篇，成功 {total_summarized:,} 篇")
    return total_summarized


def show_stats():
    """显示数据库统计"""
    stats = get_stats()
    print(f"\n📊 数据库统计:")
    print(f"   总报告: {stats['total_reports']:,}")
    print(f"   已提取文本: {stats['processed']:,}")
    print(f"   已生成摘要: {stats['summarized']:,}")
    print(f"   总文本分块: {stats['total_chunks']:,}")
    
    for year, ys in stats.get('by_year', {}).items():
        print(f"\n   {year}年: {ys['total']:,} 篇 | 已提取: {ys['processed']:,} | 已摘要: {ys['summarized']:,}")
    
    print(f"\n   行业分布:")
    for ind, cnt in stats.get('by_industry', {}).items():
        print(f"   - {ind}: {cnt:,}")


def main():
    parser = argparse.ArgumentParser(description="外资研报RAG系统 - 数据处理Pipeline")
    parser.add_argument("--year", default="2026", help="年份")
    parser.add_argument("--step", type=int, default=0,
                        help="执行步骤: 1=导入元数据, 2=提取文本, 3=生成摘要, 0=全部")
    parser.add_argument("--max-files", type=int, default=0,
                        help="最大处理文件数(0=全部)")
    parser.add_argument("--stats", action="store_true",
                        help="仅显示统计信息")
    args = parser.parse_args()
    
    # 确保数据目录存在
    os.makedirs(DATA_DIR, exist_ok=True)
    
    # 初始化数据库
    init_db()
    
    if args.stats:
        show_stats()
        return
    
    year = args.year
    
    if args.step == 0 or args.step == 1:
        step1_import_meta(year)
    
    step2_outcome = None
    if args.step == 0 or args.step == 2:
        step2_outcome = step2_extract_text(year, max_files=args.max_files)
    
    if args.step == 0 or args.step == 3:
        if step2_outcome and step2_outcome.zero_success_failure:
            show_stats()
            raise_step2_failure(step2_outcome)
        step3_generate_summaries(year, max_files=args.max_files)
    
    # 显示最终统计
    show_stats()

    if step2_outcome and step2_outcome.zero_success_failure:
        raise_step2_failure(step2_outcome)


def raise_step2_failure(outcome: Step2Outcome) -> None:
    detail = (
        "某一批次成功提取数为 0，已停止以避免重复处理。"
        if outcome.stalled_batch
        else f"已尝试 {outcome.attempted:,} 份报告，但成功提取数为 0。"
    )
    print(f"\n❌ RAG Step 2 失败: {detail}")
    raise SystemExit(1)


if __name__ == "__main__":
    main()
