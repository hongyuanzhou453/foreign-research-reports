#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
外资研报RAG系统 - Streamlit Web界面
功能：全文检索、智能问答、摘要浏览
"""

import os
import sys
import streamlit as st
from pathlib import Path

# 添加项目路径
BASE_DIR = str(Path(__file__).parent.parent)
sys.path.insert(0, BASE_DIR)

from rag_system.database import (
    init_db, search_bm25, get_stats, get_unprocessed_reports,
    get_unsummarized_reports
)
from rag_system.mimo_client import rag_query

# ============================================================
# 页面配置
# ============================================================
st.set_page_config(
    page_title="外资研报RAG系统",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ============================================================
# 初始化
# ============================================================

@st.cache_resource
def init_system():
    """初始化系统（只执行一次）"""
    init_db()
    return True

init_system()


def get_industries() -> list[str]:
    """获取所有行业列表"""
    stats = get_stats()
    return [k for k in stats.get('by_industry', {}).keys() if k != '其他']


def get_brokers() -> list[str]:
    """获取所有券商列表"""
    # TODO: 从数据库获取
    return ['高盛', '大摩', '小摩', '瑞银', '花旗', '美银', '巴克莱',
            '杰富瑞', '麦格理', '汇丰', '法巴', '里昂', '野村',
            '中金', '中信', '交银国际', '富瑞', 'TD Cowen', 'Evercore ISI']


# ============================================================
# 侧边栏
# ============================================================
with st.sidebar:
    st.title("📊 外资研报RAG系统")
    st.caption("基于MiMo大模型的检索增强系统")
    
    # 功能选择
    page = st.radio("功能", ["🔍 全文检索", "💬 智能问答", "📋 摘要浏览", "📈 数据统计"],
                    label_visibility="collapsed")
    
    st.divider()
    
    # 筛选器
    st.subheader("筛选条件")
    year_filter = st.multiselect("年份", ["2025", "2026"], default=["2026"])
    industry_filter = st.multiselect("行业", get_industries())
    broker_filter = st.multiselect("券商", get_brokers())
    
    st.divider()
    
    # API配置
    st.subheader("⚙️ MiMo API")
    api_key = st.text_input("API Key", type="password",
                            value=os.environ.get("MIMO_API_KEY", ""),
                            help="在mimo.mi.com获取API Key")
    if api_key:
        os.environ["MIMO_API_KEY"] = api_key
    
    st.divider()
    
    # 系统信息
    stats = get_stats()
    st.caption(f"数据库: {stats['total_reports']:,} 篇 | {stats['total_chunks']:,} 块")
    st.caption(f"已提取: {stats['processed']:,} | 已摘要: {stats['summarized']:,}")


# ============================================================
# 主内容区
# ============================================================

if page == "🔍 全文检索":
    st.header("🔍 全文检索")
    
    query = st.text_input("输入关键词搜索研报内容", placeholder="例如：英伟达 HBM 产能")
    
    col1, col2 = st.columns([3, 1])
    with col2:
        search_limit = st.slider("返回结果数", 5, 50, 20)
        search_btn = st.button("🔍 搜索", use_container_width=True)
    
    if (query or search_btn) and query:
        with st.spinner("搜索中..."):
            year_str = year_filter[0] if len(year_filter) == 1 else ""
            industry_str = industry_filter[0] if len(industry_filter) == 1 else ""
            broker_str = broker_filter[0] if len(broker_filter) == 1 else ""
            
            results = search_bm25(
                query=query,
                year=year_str,
                industry_l1=industry_str,
                broker=broker_str,
                limit=search_limit
            )
        
        if results:
            st.success(f"找到 {len(results)} 个相关片段")
            
            # 按报告分组显示
            from collections import defaultdict
            by_report = defaultdict(list)
            for r in results:
                key = f"{r['broker']}|{r['date']}|{r['topic']}"
                by_report[key].append(r)
            
            for key, chunks in by_report.items():
                broker, date, topic = key.split("|", 2)
                
                with st.expander(f"📌 {broker} | {date} | {topic[:60]}", expanded=True):
                    # 显示摘要（如有）
                    first_chunk = chunks[0]
                    if first_chunk.get('summary'):
                        st.markdown("**📋 摘要:**")
                        st.markdown(first_chunk['summary'][:500])
                        st.divider()
                    
                    # 显示匹配的文本片段
                    for c in chunks:
                        # 高亮关键词
                        text_display = c['text'][:300]
                        for kw in query.split():
                            text_display = text_display.replace(kw, f"**{kw}**")
                        
                        st.markdown(f"📄 第{c['page_start']+1}页:")
                        st.markdown(f"> {text_display}...")
                        st.caption(f"行业: {c['industry_l1']} / {c['industry_l2']} | "
                                  f"公司: {c.get('company_name', '-')} | "
                                  f"评级: {c.get('rating', '-')}")
        else:
            st.warning("未找到相关结果，请尝试其他关键词")


elif page == "💬 智能问答":
    st.header("💬 智能问答")
    st.caption("基于MiMo大模型，从研报中检索相关内容并生成带出处的回答")
    
    # 初始化对话历史
    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "context_chunks" not in st.session_state:
        st.session_state.context_chunks = []
    
    # 显示对话历史
    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
    
    # 输入框
    if prompt := st.chat_input("提问关于研报的任何问题..."):
        # 检查API Key
        if not os.environ.get("MIMO_API_KEY"):
            st.error("请先在侧边栏输入MiMo API Key")
            st.stop()
        
        # 显示用户消息
        with st.chat_message("user"):
            st.markdown(prompt)
        st.session_state.messages.append({"role": "user", "content": prompt})
        
        # 检索相关文档
        with st.status("🔍 检索相关研报...", expanded=True):
            year_str = year_filter[0] if len(year_filter) == 1 else ""
            industry_str = industry_filter[0] if len(industry_filter) == 1 else ""
            broker_str = broker_filter[0] if len(broker_filter) == 1 else ""
            
            context_chunks = search_bm25(
                query=prompt,
                year=year_str,
                industry_l1=industry_str,
                broker=broker_str,
                limit=15
            )
            st.write(f"检索到 {len(context_chunks)} 个相关文档片段")
            
            # 显示检索来源
            sources = set()
            for c in context_chunks[:5]:
                sources.add(f"- {c['broker']} | {c['date']} | {c.get('topic', '')[:50]}")
            st.markdown("**检索来源:**\n" + "\n".join(sources))
        
        # 生成回答
        with st.chat_message("assistant"):
            with st.spinner("🤖 MiMo正在生成回答..."):
                # 构建对话历史（只取最近几轮）
                history = []
                for msg in st.session_state.messages[-6:]:
                    if msg["role"] in ["user", "assistant"]:
                        history.append(msg)
                
                answer = rag_query(
                    query=prompt,
                    context_chunks=context_chunks,
                    conversation_history=history
                )
                st.markdown(answer)
        
        st.session_state.messages.append({"role": "assistant", "content": answer})


elif page == "📋 摘要浏览":
    st.header("📋 研报摘要浏览")
    
    # 行业选择
    col1, col2, col3 = st.columns(3)
    with col1:
        sel_year = st.selectbox("年份", ["2026", "2025"], index=0)
    with col2:
        sel_industry = st.selectbox("行业", ["全部"] + get_industries())
    with col3:
        sel_broker = st.selectbox("券商", ["全部"] + get_brokers())
    
    # 查询数据库
    from rag_system.database import get_connection
    with get_connection() as conn:
        sql = """
            SELECT id, broker, date, topic, company_name, industry_l1, industry_l2,
                   rating, summary, page_count, text_length
            FROM reports
            WHERE year = ? AND has_summary = 1
        """
        params = [sel_year]
        
        if sel_industry != "全部":
            sql += " AND industry_l1 = ?"
            params.append(sel_industry)
        if sel_broker != "全部":
            sql += " AND broker = ?"
            params.append(sel_broker)
        
        sql += " ORDER BY date DESC LIMIT 100"
        
        reports = [dict(row) for row in conn.execute(sql, params).fetchall()]
    
    if reports:
        st.success(f"共 {len(reports)} 篇已生成摘要")
        
        for r in reports:
            title = f"📌 {r['broker']} | {r['date']} | {r['topic'][:50]}"
            if r.get('company_name'):
                title += f" | {r['company_name']}"
            
            with st.expander(title):
                # 元信息
                col1, col2, col3, col4 = st.columns(4)
                col1.metric("行业", r['industry_l1'])
                col2.metric("子行业", r.get('industry_l2', '-'))
                col3.metric("评级", r.get('rating', '-'))
                col4.metric("页数", r.get('page_count', '-'))
                
                # 摘要
                if r.get('summary'):
                    st.markdown(r['summary'])
                else:
                    st.info("摘要生成中...")
    else:
        st.info("暂无摘要数据，请先运行 pipeline.py --step 3 --year 2026")


elif page == "📈 数据统计":
    st.header("📈 数据库统计")
    
    stats = get_stats()
    
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("📄 总报告", f"{stats['total_reports']:,}")
    col2.metric("📝 已提取文本", f"{stats['processed']:,}")
    col3.metric("📋 已生成摘要", f"{stats['summarized']:,}")
    col4.metric("📦 总文本分块", f"{stats['total_chunks']:,}")
    
    st.divider()
    
    # 按年份统计
    st.subheader("按年份")
    for year, ys in stats.get('by_year', {}).items():
        progress_text = f"{year}年: 已提取 {ys['processed']}/{ys['total']} | 已摘要 {ys['summarized']}/{ys['total']}"
        progress_pct = ys['processed'] / ys['total'] if ys['total'] > 0 else 0
        st.progress(progress_pct, text=progress_text)
    
    # 按行业统计
    st.subheader("按行业")
    industry_data = stats.get('by_industry', {})
    if industry_data:
        import pandas as pd
        df = pd.DataFrame(
            list(industry_data.items()), columns=['行业', '报告数']
        ).sort_values('报告数', ascending=False)
        st.bar_chart(df.set_index('行业'))
    
    # 处理进度
    st.subheader("处理进度")
    total = stats['total_reports']
    processed = stats['processed']
    summarized = stats['summarized']
    
    if total > 0:
        col1, col2 = st.columns(2)
        col1.metric("文本提取进度", f"{processed/total*100:.1f}%", f"{processed:,}/{total:,}")
        col2.metric("摘要生成进度", f"{summarized/total*100:.1f}%", f"{summarized:,}/{total:,}")


# ============================================================
# 启动命令
# ============================================================
# streamlit run /Volumes/NAMEZY/外资研报/rag_system/app.py --server.port 8501
