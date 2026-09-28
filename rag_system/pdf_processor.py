#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PDF文本提取与分块模块
使用pypdf提取PDF文本，按固定大小+重叠进行分块
支持检测图片型PDF（Aspose.PDF生成的DRM保护文件）
"""

import os
import re
from dataclasses import dataclass
from typing import Optional
from pypdf import PdfReader


@dataclass
class TextChunk:
    """文本分块"""
    chunk_id: int          # 块序号（同一PDF内）
    text: str              # 块文本
    page_start: int        # 起始页码(0-based)
    page_end: int          # 结束页码(0-based)
    char_offset: int       # 在全文中的字符偏移


# 图片型PDF的常见标识
_IMAGE_PDF_PRODUCERS = ['aspose', 'foxit', 'solid', 'pdfcreator']
# 乱码文本模式（Aspose PDF特有的编码混淆）
_GARBLED_PATTERN = re.compile(r'^[A-Za-z0-9]{40,}$')


def _is_image_pdf(reader: PdfReader) -> bool:
    """检测是否为图片型PDF（文字以图片存储，文本层不可读）"""
    # 方法1: 检查Producer元数据
    metadata = reader.metadata or {}
    producer = (metadata.get('/Producer') or '').lower()
    if any(p in producer for p in _IMAGE_PDF_PRODUCERS):
        return True
    
    # 方法2: 检查前3页的文本是否全是乱码
    readable_chars = 0
    total_chars = 0
    for page in reader.pages[:3]:
        text = page.extract_text() or ""
        total_chars += len(text)
        # 统计可读中文字符和英文单词
        readable_chars += len(re.findall(r'[\u4e00-\u9fff]', text))
        readable_chars += len(re.findall(r'[a-zA-Z]{3,}', text))
    
    # 如果可读字符占比低于10%，判定为图片型
    if total_chars > 50 and readable_chars / total_chars < 0.1:
        return True
    
    return False


def extract_text_from_pdf(pdf_path: str) -> tuple[str, list[dict], bool]:
    """
    从PDF提取全文文本和页面映射。
    
    Returns:
        (full_text, page_map, is_image_pdf)
    """
    if not os.path.exists(pdf_path):
        return "", [], False
    
    try:
        reader = PdfReader(pdf_path)
    except Exception as e:
        print(f"  ⚠️ 无法打开PDF: {pdf_path} — {e}")
        return "", [], False
    
    is_image = _is_image_pdf(reader)
    
    text_parts = []
    page_map = []
    current_offset = 0
    
    for page_num, page in enumerate(reader.pages):
        try:
            page_text = page.extract_text() or ""
        except Exception:
            page_text = ""
        
        # 清理文本
        page_text = _clean_text(page_text)
        
        start_offset = current_offset
        text_parts.append(page_text)
        current_offset += len(page_text)
        page_map.append({
            "page_num": page_num,
            "start_offset": start_offset,
            "end_offset": current_offset,
        })
    
    full_text = "\n".join(text_parts)

    # 如果是图片型PDF，过滤掉乱码文本
    if is_image:
        full_text = _filter_garbled(full_text)

    # Fallback: pypdf 抽出空文本时用 pdfplumber 重试。
    # pypdf 对某些生产工具（如 Cantor Fitzgerald 的 PDF）会在 extract_text 里
    # 抛 "unsupported operand for +: 'float' and 'IndirectObject'"（未 resolve 间接对象），
    # 或静默返回空串——但这些文件文字层完好，pdfplumber 能正常抽取。实测救回率高。
    if len(full_text.strip()) < 50 and not is_image:
        pb_text, pb_map = _extract_with_pdfplumber(pdf_path)
        if len(pb_text.strip()) >= 50:
            return pb_text, pb_map, False

    return full_text, page_map, is_image


def _extract_with_pdfplumber(pdf_path: str) -> tuple[str, list[dict]]:
    """pdfplumber 兜底提取。仅在 pypdf 失败/空文本时调用。"""
    try:
        import pdfplumber
    except ImportError:
        return "", []
    try:
        text_parts = []
        page_map = []
        current_offset = 0
        with pdfplumber.open(pdf_path) as pdf:
            for page_num, page in enumerate(pdf.pages):
                try:
                    page_text = _clean_text(page.extract_text() or "")
                except Exception:
                    page_text = ""
                start_offset = current_offset
                text_parts.append(page_text)
                current_offset += len(page_text)
                page_map.append({
                    "page_num": page_num,
                    "start_offset": start_offset,
                    "end_offset": current_offset,
                })
        return "\n".join(text_parts), page_map
    except Exception as e:
        print(f"  ⚠️ pdfplumber fallback 也失败: {pdf_path} — {e}")
        return "", []


def _clean_text(text: str) -> str:
    """清理提取的文本"""
    # 去除多余空白
    text = re.sub(r'\n{3,}', '\n\n', text)
    # 去除页眉页脚常见模式
    text = re.sub(r'^\s*\d+\s*$', '', text, flags=re.MULTILINE)
    # 去除零宽字符
    text = text.replace('\u200b', '').replace('\ufeff', '')
    return text.strip()


def _filter_garbled(text: str) -> str:
    """过滤掉图片型PDF中的乱码文本，保留可读部分"""
    lines = text.split('\n')
    clean_lines = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        # 跳过纯乱码行（40+个连续字母数字，无中文）
        if _GARBLED_PATTERN.match(line):
            continue
        # 保留含中文或正常英文的行
        if re.search(r'[\u4e00-\u9fff]', line) or re.search(r'[a-zA-Z]{3,}', line):
            clean_lines.append(line)
    return '\n'.join(clean_lines)


def chunk_text(full_text: str, chunk_size: int = 1500,
               overlap: int = 200, min_chunk: int = 100) -> list[TextChunk]:
    """
    将全文按固定大小分块，带重叠。
    尝试在自然断句处分割。
    """
    if not full_text or len(full_text) < min_chunk:
        if full_text:
            return [TextChunk(0, full_text, 0, 0, 0)]
        return []
    
    chunks = []
    start = 0
    chunk_id = 0
    
    while start < len(full_text):
        end = start + chunk_size
        
        if end >= len(full_text):
            # 最后一块
            remaining = full_text[start:]
            if len(remaining) >= min_chunk or not chunks:
                chunks.append(TextChunk(
                    chunk_id=chunk_id,
                    text=remaining,
                    page_start=0, page_end=0,
                    char_offset=start
                ))
            else:
                # 太短则合并到前一块
                chunks[-1].text += "\n" + remaining
            break
        
        # 尝试在自然断句处分割
        split_pos = _find_split_point(full_text, end, chunk_size // 4)
        actual_end = split_pos if split_pos > start else end
        
        chunk_text_str = full_text[start:actual_end]
        chunks.append(TextChunk(
            chunk_id=chunk_id,
            text=chunk_text_str,
            page_start=0, page_end=0,
            char_offset=start
        ))
        
        chunk_id += 1
        start = actual_end - overlap  # 带重叠回退
    
    return chunks


def _find_split_point(text: str, target_pos: int, search_range: int) -> int:
    """在目标位置附近寻找自然断句点"""
    # 优先级：句号 > 换行 > 分号 > 逗号
    for sep in ['。', '！', '？', '.', '!', '?', '\n', '；', ';', '，', ',']:
        # 在target_pos附近搜索
        start = max(0, target_pos - search_range)
        end = min(len(text), target_pos + search_range)
        region = text[start:end]
        
        # 从target_pos开始向后搜索
        offset = target_pos - start
        idx = region.find(sep, offset)
        if idx >= 0 and start + idx < target_pos + search_range:
            return start + idx + len(sep)
        
        # 向前搜索
        idx = region.rfind(sep, 0, offset)
        if idx >= 0 and start + idx > target_pos - search_range:
            return start + idx + len(sep)
    
    return target_pos


def get_page_number(page_map: list[dict], char_offset: int) -> int:
    """根据字符偏移获取页码"""
    for pm in page_map:
        if pm["start_offset"] <= char_offset < pm["end_offset"]:
            return pm["page_num"]
    return 0


# ============================================================
# 批量处理
# ============================================================

def process_pdf(pdf_path: str, chunk_size: int = 1500,
                overlap: int = 200) -> tuple[str, list[TextChunk], bool]:
    """
    处理单个PDF：提取文本 + 分块
    Returns: (full_text, chunks, is_image_pdf)
    """
    full_text, page_map, is_image = extract_text_from_pdf(pdf_path)
    if not full_text:
        return "", [], is_image
    
    chunks = chunk_text(full_text, chunk_size, overlap)
    
    # 填充页码信息
    for chunk in chunks:
        chunk.page_start = get_page_number(page_map, chunk.char_offset)
        chunk.page_end = get_page_number(page_map, chunk.char_offset + len(chunk.text))
    
    return full_text, chunks, is_image
