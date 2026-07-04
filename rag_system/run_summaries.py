#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
批量生成摘要脚本
对已提取文本但未生成摘要的研报调用MiMo API生成摘要
"""

import os
import sys
import time
import json
from pathlib import Path

# 添加项目路径
BASE_DIR = str(Path(__file__).parent.parent)
sys.path.insert(0, BASE_DIR)

from rag_system.database import (
    init_db, get_connection, get_unsummarized_reports, 
    update_report_summary, get_stats
)
from rag_system.mimo_client import generate_summary
from rag_system.config import SUMMARY_DIR, SUMMARY_DELAY

def generate_summaries_batch(year: str = "2026", batch_size: int = 10, 
                              max_files: int = 0, dry_run: bool = False):
    """批量生成摘要"""
    print(f"\n{'='*60}")
    print(f"🤖 开始生成 {year} 年研报摘要")
    print(f"{'='*60}")
    
    # 统计
    with get_connection() as conn:
        total_unsummarized = conn.execute("""
            SELECT COUNT(*) FROM reports 
            WHERE year = ? AND text_length > 0 AND has_summary = 0
        """, (year,)).fetchone()[0]
    
    print(f"待处理: {total_unsummarized} 篇")
    
    if dry_run:
        print("⚠️ DRY RUN模式，不实际调用API")
        return 0
    
    if total_unsummarized == 0:
        print("✅ 没有需要处理的报告")
        return 0
    
    total_summarized = 0
    total_failed = 0
    total_empty = 0
    total_attempted = 0
    start_time = time.time()
    target_total = min(total_unsummarized, max_files) if max_files > 0 else total_unsummarized
    
    # 确保摘要目录存在
    os.makedirs(SUMMARY_DIR, exist_ok=True)
    year_summary_dir = os.path.join(SUMMARY_DIR, year)
    os.makedirs(year_summary_dir, exist_ok=True)
    
    while True:
        if max_files > 0 and total_attempted >= max_files:
            break

        limit = min(batch_size, max_files - total_attempted) if max_files > 0 else batch_size
        reports = get_unsummarized_reports(year, limit=limit)
        if not reports:
            break
        
        for r in reports:
            if max_files > 0 and total_attempted >= max_files:
                break

            total_attempted += 1
            # 跳过文本太短的（可能提取失败）
            if not r.get('full_text') or len(r.get('full_text', '')) < 50:
                print(f"  ⏭️ 跳过（文本太短）: {r.get('topic', '')[:40]}")
                total_empty += 1
                # 标记为已处理（空摘要）
                update_report_summary(r['id'], "[文本过短，无法生成摘要]")
                continue
            
            elapsed = time.time() - start_time
            rate = total_summarized / elapsed * 60 if elapsed > 0 else 0
            eta_min = (target_total - total_attempted) / rate if rate > 0 else 0
            
            print(f"  📝 [{total_attempted}/{target_total}] "
                  f"{r.get('broker', '?')[:8]} | {r.get('topic', '')[:35]}... "
                  f"(速率: {rate:.1f}/min, ETA: {eta_min:.0f}min)")
            
            try:
                summary = generate_summary(
                    full_text=r['full_text'],
                    broker=r.get('broker', ''),
                    topic=r.get('topic', ''),
                    company=r.get('company_name', '')
                )
                
                if summary:
                    # 更新数据库
                    update_report_summary(r['id'], summary)
                    total_summarized += 1
                    
                    # 保存到文件
                    safe_name = f"{r.get('broker', '未知')}_{r.get('date', '未知')}_{r.get('topic', '')[:30]}".replace('/', '_').replace(' ', '_').replace(':', '_')
                    summary_path = os.path.join(year_summary_dir, f"{r['id']}_{safe_name}.md")
                    with open(summary_path, 'w', encoding='utf-8') as f:
                        f.write(f"# {r.get('broker', '')} - {r.get('topic', '')}\n\n")
                        f.write(f"- 日期: {r.get('date', '')}\n")
                        f.write(f"- 公司: {r.get('company_name', '')}\n")
                        f.write(f"- 行业: {r.get('industry_l1', '')} / {r.get('industry_l2', '')}\n\n")
                        f.write(summary)
                else:
                    print(f"    ⚠️ 摘要为空")
                    total_empty += 1
                    
            except Exception as e:
                print(f"    ❌ 失败: {e}")
                total_failed += 1
            
            # 速率控制
            time.sleep(SUMMARY_DELAY)
    
    elapsed = time.time() - start_time
    print(f"\n{'='*60}")
    print(f"✅ 摘要生成完成!")
    print(f"   尝试: {total_attempted:,} 篇")
    print(f"   成功: {total_summarized:,} 篇")
    print(f"   失败: {total_failed:,} 篇")
    print(f"   跳过: {total_empty:,} 篇")
    print(f"   耗时: {elapsed/60:.1f} 分钟")
    print(f"   速率: {total_summarized/elapsed*60:.1f} 篇/分钟")
    print(f"{'='*60}")
    
    # 显示最新统计
    stats = get_stats()
    print(f"\n📊 数据库统计:")
    print(f"   总报告: {stats['total_reports']:,}")
    print(f"   已提取文本: {stats['processed']:,}")
    print(f"   已生成摘要: {stats['summarized']:,}")
    
    return total_summarized


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="批量生成研报摘要")
    parser.add_argument("--year", default="2026", help="年份")
    parser.add_argument("--batch-size", type=int, default=10, help="每批处理数")
    parser.add_argument("--max-files", type=int, default=0, help="最大处理数(0=全部)")
    parser.add_argument("--dry-run", action="store_true", help="仅统计不执行")
    args = parser.parse_args()
    
    # 设置API密钥
    if not os.environ.get("MIMO_API_KEY"):
        print("⚠️ 请设置 MIMO_API_KEY 环境变量")
        sys.exit(1)
    
    init_db()
    generate_summaries_batch(
        year=args.year,
        batch_size=args.batch_size,
        max_files=args.max_files,
        dry_run=args.dry_run
    )
