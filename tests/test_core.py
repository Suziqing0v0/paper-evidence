"""第 5 周自动化回归测试（纯离线，0 API 调用）：守住切段、BM25、邻接补全与引用护栏红线。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from pdf_highlight import (  # noqa: E402
    find_quote_rects,
    get_pdf_page_sizes,
    render_highlighted_page,
    render_highlighted_png_bytes,
)
from pdf_store import clean_block_text, scan_papers_folder  # noqa: E402
from qa_engine import validate_and_backfill  # noqa: E402
from retriever import build_bm25_stats, expand_neighbor_chunks, search_bm25, tokenize  # noqa: E402


def test_clean_block_text_fixes_hyphen_and_spaces() -> None:
    raw = "electro-\nactive   sensors\nin\tphysics"
    assert clean_block_text(raw) == "electroactive sensors in physics"


def test_bm25_rare_term_outranks_frequent_term() -> None:
    chunks = [
        {"chunk_id": "c1", "paper": "p1", "page_no": 1, "text": "physics physics physics physics"},
        {"chunk_id": "c2", "paper": "p2", "page_no": 1, "text": "physics course"},
        {"chunk_id": "c3", "paper": "p3", "page_no": 1, "text": "physics education"},
        {"chunk_id": "c4", "paper": "p4", "page_no": 2, "text": "handwritten physics homework"},
    ]
    stats = build_bm25_stats(chunks)
    hits = search_bm25(chunks, stats, ["physics", "handwritten"], top_k=2)
    assert hits[0]["chunk_id"] == "c4"
    assert hits[0]["score"] > hits[1]["score"]


def test_expand_neighbor_chunks_adds_same_page_next_block() -> None:
    chunks = [
        {"chunk_id": "p1_p2_b1", "paper": "p1.pdf", "page_no": 2, "text": "GPT-3.5 scored 50%."},
        {"chunk_id": "p1_p2_b2", "paper": "p1.pdf", "page_no": 2, "text": "GPT-4 scored 28/30."},
        {"chunk_id": "p1_p3_b1", "paper": "p1.pdf", "page_no": 3, "text": "Next page summary."},
    ]
    stats = build_bm25_stats(chunks)
    hits = [{"score": 5.0, **chunks[0]}]
    expanded = expand_neighbor_chunks(chunks, stats, hits, max_total=5)
    ids = [h["chunk_id"] for h in expanded]
    assert ids == ["p1_p2_b1", "p1_p2_b2"]
    assert expanded[1].get("is_neighbor") is True

    # 跨页时不应把第 3 页误补进来
    hits_p2_end = [{"score": 5.0, **chunks[1]}]
    expanded_end = expand_neighbor_chunks(chunks, stats, hits_p2_end, max_total=5)
    assert [h["chunk_id"] for h in expanded_end] == ["p1_p2_b2"]


def test_validator_blocks_fabricated_eid_and_empty_ids() -> None:
    emap = {"E1": {"chunk_id": "c1", "paper": "p1.pdf", "page_no": 2, "text": "quote 1"}}
    out_fake, err_fake = validate_and_backfill(
        {"status": "answered", "claims": [{"text": "结论", "evidence_ids": ["E9"]}], "missing_evidence": ""},
        emap,
    )
    assert out_fake is None and any("E9" in e for e in err_fake)

    out_empty, err_empty = validate_and_backfill(
        {"status": "answered", "claims": [{"text": "结论", "evidence_ids": []}], "missing_evidence": ""},
        emap,
    )
    assert out_empty is None and err_empty


def test_validator_requires_missing_evidence_on_partial() -> None:
    emap = {"E1": {"chunk_id": "c1", "paper": "p1.pdf", "page_no": 2, "text": "quote 1"}}
    out, errs = validate_and_backfill(
        {"status": "partial", "claims": [{"text": "已知", "evidence_ids": ["E1"]}], "missing_evidence": ""},
        emap,
    )
    assert out is None and errs


def test_validator_backfills_multi_paper_conditions_and_conflict_note() -> None:
    emap = {
        "E1": {"chunk_id": "c1", "paper": "01.pdf", "page_no": 2, "text": "GPT-3.5 gave 50%."},
        "E2": {"chunk_id": "c2", "paper": "03.pdf", "page_no": 3, "text": "ChatGPT scored 60%."},
    }
    raw = {
        "status": "answered",
        "claims": [
            {"text": "论文1测得50%", "condition": "2023年3月GPT-3.5, 改写带图题", "evidence_ids": ["E1"]},
            {"text": "论文3测得60%", "condition": "2023年1月ChatGPT", "evidence_ids": ["E2"]},
        ],
        "conflict_note": "两篇测试模型日期与题目处理方式不同，数值分别为 50% 与 60%。",
        "missing_evidence": "",
    }
    out, errs = validate_and_backfill(raw, emap)
    assert out is not None and not errs
    assert out["claims"][0]["condition"] == "2023年3月GPT-3.5, 改写带图题"
    assert out["claims"][1]["citations"][0]["paper"] == "03.pdf"
    assert out["claims"][1]["citations"][0]["page_no"] == 3
    assert "50%" in out["conflict_note"]


def test_tokenize_keeps_version_numbers() -> None:
    assert tokenize("Compare GPT-3.5, GPT-4, and 56.3%.") == [
        "compare",
        "gpt-3.5",
        "gpt-4",
        "and",
        "56.3",
    ]
    assert tokenize("end.Next") == ["end", "next"]


def test_pdf_highlight_sentence_and_short_phrases(tmp_path: Path) -> None:
    pdf = ROOT_DIR / "papers" / "01_west2023_gpt4_fci_2303.17012.pdf"
    if not pdf.exists():
        pytest.skip("本地缺少测试论文 01_west2023_gpt4_fci_2303.17012.pdf")

    out1 = tmp_path / "case1_sentence.png"
    res1 = render_highlighted_page(
        pdf,
        page_no=2,
        quote="GPT-4, by contrast, achieved a staggering 28/30 on its ﬁrst attempt, missing items 19 and 26.",
        out_png=out1,
    )
    assert res1["match_mode"] == "sentence"
    assert res1["highlight_count"] >= 1
    assert out1.exists() and out1.stat().st_size > 1000

    out2 = tmp_path / "case2_phrases.png"
    res2 = render_highlighted_page(
        pdf,
        page_no=2,
        quote="GPT-4, by contrast, achieved a staggering 28/30 on its first_typo_word, missing items 19 and 26.",
        out_png=out2,
    )
    assert res2["match_mode"] == "short_phrases"
    assert res2["highlight_count"] >= 2
    assert out2.exists() and out2.stat().st_size > 1000


def test_pdf_highlight_graceful_fallback(tmp_path: Path) -> None:
    pdf = ROOT_DIR / "papers" / "01_west2023_gpt4_fci_2303.17012.pdf"
    if not pdf.exists():
        pytest.skip("本地缺少测试论文 01_west2023_gpt4_fci_2303.17012.pdf")

    out3 = tmp_path / "case3_fallback.png"
    res3 = render_highlighted_page(
        pdf,
        page_no=2,
        quote="∑Ψ(x,t) = ∫φ_quantum_nonexistent dx",
        out_png=out3,
    )
    assert res3["match_mode"] == "page_only"
    assert res3["highlight_count"] == 0
    assert "未能自动高亮" in res3["message"]
    assert out3.exists() and out3.stat().st_size > 1000


def test_scan_papers_folder_handles_corrupted_pdf(tmp_path: Path) -> None:
    bad_pdf = tmp_path / "broken_sample.pdf"
    bad_pdf.write_bytes(b"not a real pdf file at all")

    res = scan_papers_folder(tmp_path)
    assert res["pdf_count"] == 1
    assert res["chunks"] == []
    assert len(res["failed_files"]) == 1
    assert res["failed_files"][0][0] == "broken_sample.pdf"


def test_render_highlighted_png_bytes_browse_and_highlight() -> None:
    pdf = ROOT_DIR / "papers" / "01_west2023_gpt4_fci_2303.17012.pdf"
    if not pdf.exists():
        pytest.skip("本地缺少测试论文 01_west2023_gpt4_fci_2303.17012.pdf")

    png_hl, meta_hl = render_highlighted_png_bytes(
        pdf,
        page_no=2,
        quote="GPT-4, by contrast, achieved a staggering 28/30 on its ﬁrst attempt, missing items 19 and 26.",
        zoom=1.2,
    )
    assert png_hl.startswith(b"\x89PNG")
    assert meta_hl["match_mode"] == "sentence"
    assert meta_hl["highlight_count"] >= 1

    png_br, meta_br = render_highlighted_png_bytes(pdf, page_no=1, quote="", zoom=1.2)
    assert png_br.startswith(b"\x89PNG")
    assert meta_br["match_mode"] == "browse"
    assert meta_br["total_pages"] == 6


def test_get_pdf_page_sizes_returns_six_pages() -> None:
    pdf = ROOT_DIR / "papers" / "01_west2023_gpt4_fci_2303.17012.pdf"
    if not pdf.exists():
        pytest.skip("本地缺少测试论文 01_west2023_gpt4_fci_2303.17012.pdf")

    sizes_1x = get_pdf_page_sizes(pdf, zoom=1.0)
    sizes_2x = get_pdf_page_sizes(pdf, zoom=2.0)
    assert len(sizes_1x) == 6
    assert len(sizes_2x) == 6
    assert all(w > 0 and h > 0 for w, h in sizes_1x)
    assert sizes_2x[0][0] > sizes_1x[0][0] and sizes_2x[0][1] > sizes_1x[0][1]
