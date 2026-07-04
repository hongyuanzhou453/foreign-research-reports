#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MiMo API调用模块（使用requests库直连Token Plan端点）
用于：1) 生成研报摘要 2) RAG问答
"""

import os
import time
import json
import requests

from .config import (
    MIMO_API_KEY, MIMO_BASE_URL, MIMO_MODEL, MIMO_MODEL_CHEAP,
    SUMMARY_SYSTEM_PROMPT, SUMMARY_MAX_TOKENS,
    SUMMARY_RETRY, SUMMARY_DELAY,
    RAG_SYSTEM_PROMPT, RAG_MAX_CONTEXT_TOKENS,
)

# 全局requests session（复用连接，不使用代理）
_session = None

def _get_session() -> requests.Session:
    """获取复用的requests Session"""
    global _session
    if _session is None:
        _session = requests.Session()
        _session.trust_env = False  # 不走代理
    return _session


def _get_api_key() -> str:
    """获取API Key"""
    key = MIMO_API_KEY or os.environ.get("MIMO_API_KEY", "")
    if not key:
        raise ValueError("请设置MIMO_API_KEY环境变量或在config.py中填写")
    return key


def _call_mimo(model: str, messages: list[dict], max_tokens: int = 4096,
               temperature: float = 0.5) -> str:
    """
    调用MiMo API（OpenAI兼容格式，Token Plan端点）
    
    Args:
        model: 模型ID
        messages: 消息列表
        max_tokens: 最大生成token数
        temperature: 采样温度
    
    Returns:
        生成的文本内容
    """
    api_key = _get_api_key()
    
    payload = {
        "model": model,
        "messages": messages,
        "max_completion_tokens": max_tokens,
        "temperature": temperature,
    }
    
    headers = {
        "Content-Type": "application/json",
        "api-key": api_key,
        "Authorization": f"Bearer {api_key}",
    }
    
    url = f"{MIMO_BASE_URL}/chat/completions"
    
    session = _get_session()
    response = session.post(url, json=payload, headers=headers, timeout=180.0)
    response.raise_for_status()
    
    data = response.json()
    content = data["choices"][0]["message"].get("content", "")
    return content.strip() if content else ""


def generate_summary(full_text: str, broker: str = "", topic: str = "",
                     company: str = "") -> str:
    """
    为单个研报生成摘要
    
    Args:
        full_text: 研报全文
        broker: 券商名
        topic: 报告主题
        company: 公司名
    
    Returns:
        摘要文本
    """
    # 截断过长文本（mimo-v2-omni 256K上下文，约170K中文字符）
    max_chars = 150000
    if len(full_text) > max_chars:
        full_text = full_text[:max_chars] + "\n\n[... 文本已截断 ...]"
    
    # 构建用户消息
    user_msg = f"券商: {broker}\n主题: {topic}"
    if company:
        user_msg += f"\n公司: {company}"
    user_msg += f"\n\n---\n研报全文:\n{full_text}"
    
    for attempt in range(SUMMARY_RETRY):
        try:
            return _call_mimo(
                model=MIMO_MODEL_CHEAP,
                messages=[
                    {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
                    {"role": "user", "content": user_msg},
                ],
                max_tokens=SUMMARY_MAX_TOKENS,
                temperature=0.3,
            )
        except Exception as e:
            print(f"  ⚠️ 摘要生成失败 (尝试 {attempt+1}/{SUMMARY_RETRY}): {e}")
            if attempt < SUMMARY_RETRY - 1:
                time.sleep(SUMMARY_DELAY * (attempt + 1))
    
    return ""


def rag_query(query: str, context_chunks: list[dict],
              conversation_history: list[dict] = None) -> str:
    """
    RAG问答：基于检索到的文本块生成回答
    
    Args:
        query: 用户问题
        context_chunks: 检索到的文本块列表
        conversation_history: 对话历史
    
    Returns:
        回答文本
    """
    # 构建上下文
    context_parts = []
    total_chars = 0
    max_chars = RAG_MAX_CONTEXT_TOKENS
    
    for i, chunk in enumerate(context_chunks):
        source_info = f"[{chunk.get('broker', '未知')}-{chunk.get('date', '未知')}]"
        if chunk.get('company_name'):
            source_info += f" {chunk['company_name']}"
        if chunk.get('topic'):
            source_info += f"「{chunk['topic'][:50]}」"
        
        part = f"--- 来源 {i+1} {source_info} ---\n{chunk['text']}\n"
        
        if total_chars + len(part) > max_chars:
            break
        context_parts.append(part)
        total_chars += len(part)
    
    context_text = "\n".join(context_parts)
    
    # 构建消息
    messages = [
        {"role": "system", "content": RAG_SYSTEM_PROMPT},
    ]
    
    # 添加对话历史（最近5轮）
    if conversation_history:
        for msg in conversation_history[-10:]:
            messages.append(msg)
    
    # 当前问题 + 上下文
    user_msg = f"基于以下研报内容回答问题。\n\n【检索到的研报内容】\n{context_text}\n\n【用户问题】{query}"
    messages.append({"role": "user", "content": user_msg})
    
    try:
        return _call_mimo(
            model=MIMO_MODEL,
            messages=messages,
            max_tokens=4096,
            temperature=0.5,
        )
    except Exception as e:
        return f"❌ 问答失败: {e}"


def batch_generate_summaries(reports: list[dict],
                             concurrency: int = 3) -> dict:
    """
    批量生成摘要（串行，带速率控制）
    
    Args:
        reports: 报告列表
        concurrency: 并发数（暂为串行，保留接口）
    
    Returns:
        {report_id: summary}
    """
    results = {}
    total = len(reports)
    
    for i, r in enumerate(reports):
        print(f"  📝 [{i+1}/{total}] 生成摘要: {r.get('topic', '')[:40]}...")
        
        summary = generate_summary(
            full_text=r['full_text'],
            broker=r.get('broker', ''),
            topic=r.get('topic', ''),
            company=r.get('company_name', '')
        )
        
        if summary:
            results[r['id']] = summary
        else:
            print(f"    ⚠️ 摘要为空")
        
        # 速率控制
        if i < total - 1:
            time.sleep(SUMMARY_DELAY)
    
    return results
