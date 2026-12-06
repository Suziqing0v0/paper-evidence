"""数据层（纯本地）：PDF 遍历、断词清洗、排版块切段、JSON 索引读写。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# 避免导入 pymupdf 时自动加载重型 ONNX 版面模型导致低内存报错
sys.modules.setdefault("pymupdf.layout", None)
import pymupdf


def list_target_pdfs(
    papers_dir: Path,
    exclude: set[str] | None = None,
) -> list[Path]:
    """返回目录下按文件名排序的目标 PDF 列表（排除指定文件名）。"""
    if not papers_dir.exists():
        raise FileNotFoundError(f"找不到论文目录：{papers_dir}")
    skip = exclude or set()
    return [
        path
        for path in sorted(papers_dir.glob("*.pdf"))
        if path.name not in skip
    ]


def clean_block_text(raw_text: str) -> str:
    """修复英文行尾连字符断词，并将换行与多余空白压成单空格。"""
    step1 = re.sub(r"([a-zA-Z])-\n([a-z])", r"\1\2", raw_text)
    return re.sub(r"\s+", " ", step1).strip()


def extract_chunks_from_pdf(
    pdf_path: Path,
    min_chars: int = 20,
) -> tuple[list[dict], int, int]:
    """抽取单篇 PDF 的全部有效文字排版块，返回 (chunks, total_pages, skipped_pages)。"""
    chunks: list[dict] = []
    skipped_pages = 0

    with pymupdf.open(pdf_path) as doc:
        total_pages = len(doc)
        for page in doc:
            page_no = page.number + 1
            page_chunks: list[dict] = []
            for block in page.get_text("blocks"):
                _, _, _, _, raw_text, block_no, block_type = block
                if block_type != 0:
                    continue
                text = clean_block_text(raw_text)
                if len(text) < min_chars:
                    continue
                page_chunks.append({
                    "chunk_id": f"{pdf_path.stem}_p{page_no}_b{block_no}",
                    "paper": pdf_path.name,
                    "page_no": page_no,
                    "block_no": int(block_no),
                    "text": text,
                })
            if not page_chunks:
                skipped_pages += 1
            else:
                chunks.extend(page_chunks)

    return chunks, total_pages, skipped_pages


def save_json(data: list[dict] | dict, out_path: Path) -> None:
    """将数据保存为 UTF-8 编码、可读缩进的 JSON 文件。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_chunks(chunks_json: Path) -> list[dict]:
    """从本地 JSON 读取段落列表。"""
    if not chunks_json.exists():
        raise FileNotFoundError(f"找不到段落索引文件：{chunks_json}")
    return json.loads(chunks_json.read_text(encoding="utf-8"))


def import_papers_folder(
    papers_dir: Path,
    out_json: Path,
    exclude: set[str] | None = None,
    min_chars: int = 20,
) -> list[dict]:
    """导入文件夹下全部目标 PDF 并保存统一段落索引 JSON。"""
    pdf_paths = list_target_pdfs(papers_dir, exclude=exclude)
    all_chunks: list[dict] = []
    for pdf_path in pdf_paths:
        chunks, _, _ = extract_chunks_from_pdf(pdf_path, min_chars=min_chars)
        all_chunks.extend(chunks)
    save_json(all_chunks, out_json)
    return all_chunks


def scan_papers_folder(
    papers_dir: Path,
    exclude: set[str] | None = None,
    min_chars: int = 20,
) -> dict:
    """容错扫描文件夹下全部 PDF，隔离损坏文件并统计跳过的无字/扫描页。"""
    pdf_paths = list_target_pdfs(papers_dir, exclude=exclude)
    all_chunks: list[dict] = []
    loaded_papers: list[str] = []
    total_pages = 0
    skipped_pages = 0
    failed_files: list[tuple[str, str]] = []

    for pdf_path in pdf_paths:
        try:
            chunks, pages, skipped = extract_chunks_from_pdf(pdf_path, min_chars=min_chars)
            all_chunks.extend(chunks)
            loaded_papers.append(pdf_path.name)
            total_pages += pages
            skipped_pages += skipped
        except Exception as exc:
            failed_files.append((pdf_path.name, f"{type(exc).__name__}: {exc}"))

    return {
        "chunks": all_chunks,
        "pdf_count": len(pdf_paths),
        "loaded_papers": loaded_papers,
        "total_pages": total_pages,
        "skipped_pages": skipped_pages,
        "failed_files": failed_files,
    }
