"""检索层：分词、BM25 倒排检索、收紧版 DeepSeek 查询改写与同页相邻块补全。"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

from openai import OpenAI

STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "of", "in", "on", "at",
    "to", "for", "with", "by", "from", "what", "which", "who", "how", "did",
    "do", "does", "this", "that", "these", "those", "it", "its", "and", "or",
    "but", "about", "as", "into", "be", "been", "well", "many", "much",
    "can", "could", "would", "should", "same", "different", "papers",
}

REWRITE_SYSTEM_PROMPT = (
    "你是学术文献检索关键词提取助手。只根据用户的问题本身，提取或翻译出 3 到 6 个最核心的"
    "英文实词检索词。\n"
    "严格遵守：\n"
    "1. 原样保留专有名词和缩写（如 GPT-4, GPT-3.5, FCI, Claude, Ethel, Mathpix），不要把缩写拆成多个泛词，也不要输出单独的纯数字（如 3）。\n"
    "2. 最多附带 1 个最关键的学术同义词（如 assignments->homework）。\n"
    "3. 严格去掉所有英文虚词/停用词（the, of, is, how, what, same, different 等）。\n"
    "只返回合法 JSON：{\"keywords\": [\"word1\", \"word2\"]}"
)


def tokenize(text: str) -> list[str]:
    """按英文单词（保留内部连字符与版本号小数点如 gpt-4、gpt-3.5）或中文连续字符切词并转小写。"""
    return re.findall(r"[a-z0-9]+(?:-[a-z0-9]+|\.[0-9]+)*|[\u4e00-\u9fff]+", text.lower())


def build_bm25_stats(chunks: list[dict]) -> dict:
    """预计算 BM25 所需的词频、段长、倒排索引与 chunk_id 下标映射。"""
    token_counters: list[Counter] = []
    doc_lens: list[int] = []
    inv_index: dict[str, list[int]] = defaultdict(list)
    index_by_id: dict[str, int] = {}

    for idx, chunk in enumerate(chunks):
        toks = tokenize(chunk["text"])
        counts = Counter(toks)
        token_counters.append(counts)
        doc_lens.append(len(toks))
        index_by_id[chunk["chunk_id"]] = idx
        for word in counts:
            inv_index[word].append(idx)

    avg_len = (sum(doc_lens) / len(doc_lens)) if doc_lens else 1.0
    return {
        "token_counters": token_counters,
        "doc_lens": doc_lens,
        "avg_len": avg_len,
        "inv_index": dict(inv_index),
        "index_by_id": index_by_id,
    }


def rewrite_to_english_keywords(client: OpenAI, question: str) -> list[str]:
    """只将用户单句问题发给 DeepSeek，改写为 3–6 个去停用词的英文核心检索词。"""
    try:
        resp = client.chat.completions.create(
            model="deepseek-chat",
            temperature=0,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": REWRITE_SYSTEM_PROMPT},
                {"role": "user", "content": question},
            ],
            timeout=20,
        )
        raw = json.loads(resp.choices[0].message.content or "{}")
        tokens: list[str] = []
        for item in raw.get("keywords", []):
            tokens.extend(tokenize(str(item)))
        cleaned = [t for t in dict.fromkeys(tokens) if t not in STOPWORDS]
        if cleaned:
            return cleaned[:6]
    except Exception as exc:
        print(f"[改写回退] 问题 {question[:24]!r} 改写失败({type(exc).__name__})，回退本地分词。")

    return [t for t in dict.fromkeys(tokenize(question)) if t not in STOPWORDS]


def search_bm25(
    chunks: list[dict],
    bm25_stats: dict,
    keywords: list[str],
    top_k: int = 5,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[dict]:
    """利用倒排索引召回候选并用 BM25 打分排序，返回 Top-K。"""
    unique_terms = [t for t in dict.fromkeys(keywords) if t not in STOPWORDS]
    if not unique_terms:
        return []

    inv_index = bm25_stats["inv_index"]
    token_counters = bm25_stats["token_counters"]
    doc_lens = bm25_stats["doc_lens"]
    avg_len = bm25_stats["avg_len"]
    total_docs = len(chunks)

    candidate_indices: set[int] = set()
    for term in unique_terms:
        candidate_indices.update(inv_index.get(term, []))

    scored: list[tuple[float, str, dict]] = []
    for idx in candidate_indices:
        counts = token_counters[idx]
        doc_len = doc_lens[idx]
        score = 0.0
        for term in unique_terms:
            tf = counts.get(term, 0)
            if tf == 0:
                continue
            df = len(inv_index.get(term, []))
            idf = math.log((total_docs - df + 0.5) / (df + 0.5) + 1.0)
            tf_part = (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * (doc_len / avg_len)))
            score += idf * tf_part

        if score > 0:
            c = chunks[idx]
            scored.append((
                score,
                c["chunk_id"],
                {
                    "score": round(score, 4),
                    "chunk_id": c["chunk_id"],
                    "paper": c["paper"],
                    "page_no": c["page_no"],
                    "text": c["text"],
                },
            ))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:top_k]]


def expand_neighbor_chunks(
    chunks: list[dict],
    bm25_stats: dict,
    hits: list[dict],
    max_total: int = 7,
) -> list[dict]:
    """修复同页相邻块被切碎遗漏问题：为前 2 名命中顺手补入同论文同页的紧邻下一块。"""
    expanded = list(hits)
    seen_ids = {h["chunk_id"] for h in expanded}
    index_by_id = bm25_stats["index_by_id"]

    for hit in hits[:2]:
        if len(expanded) >= max_total:
            break
        idx = index_by_id.get(hit["chunk_id"])
        if idx is None or idx + 1 >= len(chunks):
            continue
        nxt = chunks[idx + 1]
        if nxt["paper"] == hit["paper"] and nxt["page_no"] == hit["page_no"] and nxt["chunk_id"] not in seen_ids:
            seen_ids.add(nxt["chunk_id"])
            expanded.append({
                "score": 0.0,
                "chunk_id": nxt["chunk_id"],
                "paper": nxt["paper"],
                "page_no": nxt["page_no"],
                "text": nxt["text"],
                "is_neighbor": True,
            })

    return expanded
