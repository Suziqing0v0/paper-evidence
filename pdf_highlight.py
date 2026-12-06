"""PDF 定位与渲染层：单页跳转、三级原句高亮回退与仅内存标注渲染。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# 避免导入 pymupdf 时自动加载重型 ONNX 版面模型导致低内存报错
sys.modules.setdefault("pymupdf.layout", None)
import pymupdf

LIGATURE_MAP = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
}


def normalize_ligatures(text: str) -> str:
    """将常见 PDF 连字与弯引号规范化，并将空白压成单空格。"""
    cleaned = text
    for src, dst in LIGATURE_MAP.items():
        cleaned = cleaned.replace(src, dst)
    return re.sub(r"\s+", " ", cleaned).strip()


def _search_page(page: pymupdf.Page, needle: str) -> list[pymupdf.Rect]:
    """双通道页内搜索：先按原始空白压缩串检索，未命中再以去连字/展开标志重试。"""
    cleaned = re.sub(r"\s+", " ", needle).strip()
    if not cleaned:
        return []
    rects = page.search_for(cleaned)
    if rects:
        return rects
    normalized = normalize_ligatures(cleaned)
    if normalized:
        return page.search_for(normalized, flags=pymupdf.TEXT_DEHYPHENATE)
    return []


def _first_sentence(quote: str, max_chars: int = 160) -> str:
    """提取第一句（若过短则取整段）并按词边界截断到 max_chars。"""
    cleaned = re.sub(r"\s+", " ", quote).strip()
    if not cleaned:
        return ""
    parts = re.split(r"(?<=[.!?。！？])\s+", cleaned)
    candidate = parts[0] if parts and len(parts[0]) >= 25 else cleaned
    if len(candidate) <= max_chars:
        return candidate
    clipped = candidate[:max_chars]
    if " " in clipped:
        clipped = clipped.rsplit(" ", 1)[0]
    return clipped.strip()


def find_quote_rects(
    page: pymupdf.Page,
    quote: str,
    phrase_words: int = 5,
) -> tuple[list[pymupdf.Rect], str]:
    """三级定位原句矩形：1) 整句/短引文直搜 -> 2) 连续短词组滑窗搜 -> 3) 仅跳页降级。"""
    cleaned = re.sub(r"\s+", " ", quote).strip()
    if not cleaned:
        return [], "page_only"

    # Tier 1: 短引文直接整段搜，否则取首句搜索
    if len(cleaned) <= 160:
        rects = _search_page(page, cleaned)
        if rects:
            return rects, "sentence"
    first_sent = _first_sentence(cleaned, max_chars=160)
    if first_sent and first_sent != cleaned:
        rects = _search_page(page, first_sent)
        if rects:
            return rects, "sentence"

    # Tier 2: 连续短词组非重叠切片搜索（外加末尾窗口兜底），收集并按坐标去重
    words = cleaned.split()
    if len(words) >= 3:
        phrases: list[str] = []
        if len(words) < phrase_words:
            phrases.append(" ".join(words))
        else:
            for start in range(0, len(words), phrase_words):
                chunk = words[start : start + phrase_words]
                if len(chunk) >= 3:
                    phrases.append(" ".join(chunk))
            tail = " ".join(words[-phrase_words:])
            if tail not in phrases:
                phrases.append(tail)

        collected: list[pymupdf.Rect] = []
        seen_boxes: set[tuple[float, float, float, float]] = set()
        for phrase in phrases:
            for rect in _search_page(page, phrase):
                key = (
                    round(rect.x0, 1),
                    round(rect.y0, 1),
                    round(rect.x1, 1),
                    round(rect.y1, 1),
                )
                if key not in seen_boxes:
                    seen_boxes.add(key)
                    collected.append(rect)

        if collected:
            return collected, "short_phrases"

    # Tier 3: 温柔降级，不崩溃
    return [], "page_only"


def get_pdf_page_sizes(pdf_path: Path, zoom: float = 1.35) -> list[tuple[int, int]]:
    """快速读取 PDF 每页渲染后的像素尺寸 (width, height)，不触发像素渲染。"""
    if not pdf_path.exists():
        raise FileNotFoundError(f"找不到论文 PDF 文件：{pdf_path}")
    with pymupdf.open(pdf_path) as doc:
        return [
            (max(1, int(round(page.rect.width * zoom))), max(1, int(round(page.rect.height * zoom))))
            for page in doc
        ]


def render_highlighted_png_bytes(
    pdf_path: Path,
    page_no: int,
    quote: str = "",
    zoom: float = 1.6,
) -> tuple[bytes, dict]:
    """打开本地 PDF 跳转到指定页，在内存中叠加黄色高亮并直接输出 PNG 字节流（绝不改动原 PDF）。"""
    if not pdf_path.exists():
        raise FileNotFoundError(f"找不到论文 PDF 文件：{pdf_path}")

    with pymupdf.open(pdf_path) as doc:
        total_pages = len(doc)
        if page_no < 1 or page_no > total_pages:
            raise ValueError(f"页码 {page_no} 越界，该论文共有 {total_pages} 页。")

        page = doc[page_no - 1]
        if quote.strip():
            rects, match_mode = find_quote_rects(page, quote)
            for rect in rects:
                page.add_highlight_annot(rect)
            if rects:
                message = f"已定位到第 {page_no} 页，并高亮 {len(rects)} 处区域（匹配模式：{match_mode}）。"
            else:
                message = f"已定位到第 {page_no} 页，未能自动高亮，请人工对照原文。"
        else:
            rects = []
            match_mode = "browse"
            message = f"正在浏览第 {page_no} / {total_pages} 页。"

        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
        png_bytes = pix.tobytes("png")

    meta = {
        "paper": pdf_path.name,
        "page_no": page_no,
        "total_pages": total_pages,
        "match_mode": match_mode,
        "highlight_count": len(rects),
        "message": message,
    }
    return png_bytes, meta


def render_highlighted_page(
    pdf_path: Path,
    page_no: int,
    quote: str,
    out_png: Path,
    zoom: float = 2.0,
) -> dict:
    """打开本地 PDF 跳转到指定页，在内存中叠加黄色高亮并渲染保存为 PNG（绝不改动原 PDF）。"""
    png_bytes, meta = render_highlighted_png_bytes(pdf_path, page_no=page_no, quote=quote, zoom=zoom)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    out_png.write_bytes(png_bytes)
    meta["out_png"] = str(out_png)
    return meta
