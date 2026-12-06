"""问答与护栏层：HTTP 分级重试、多论文实验条件对齐与冲突并列（HAII）、引用校验与本地原句回填。"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from openai import (
    APIConnectionError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    OpenAI,
    RateLimitError,
)

from retriever import (
    expand_neighbor_chunks,
    rewrite_to_english_keywords,
    search_bm25,
)

VALID_STATUSES = {"answered", "partial", "insufficient"}

QA_SYSTEM_PROMPT = """你是一个严谨的物理与AI学术文献证据问答助手。必须严格遵守以下铁律：
1. 只能根据用户提供的候选证据 [E1]..[Ek] 回答，严禁使用外部记忆、编造数字或引用不存在的编号。
2. 全程使用中文回答；不要自己抄写论文名、页码或英文原句——只需在每条结论的 evidence_ids 中填支持该结论的证据编号（如 ["E1"]）。
3. 多篇论文实验条件对齐与冲突规则（极其重要）：
   - 若多篇论文涉及不同实验条件（如模型版本、测试年份、题目是否带图或改写、语言版本不同），必须在 claims 中**分别列出**，并在每条结论的 "condition" 字段写清该结论对应的论文与实验条件（例如 "West 2023: 2023年3月GPT-3.5, 改写部分带图题"）；
   - 若实验条件可比但结果不一致，**严禁取平均或隐去分歧**，必须并列展示双方结论，并在 "conflict_note" 中明确指出条件差异或数值冲突；
   - 若无条件差异或冲突，"conflict_note" 写空字符串 ""。
4. 严格分类 status：
   - "answered"：现有证据足以完整回答；
   - "partial"：只能回答其中一部分（例如只有 A 缺 B，或有不同论文数据但未覆盖问题中全部条件），先在 claims 报告已知部分，并在 missing_evidence 写清缺口；
   - "insufficient"：证据与问题无关或无法支撑任何结论（claims 必须为 []，在 missing_evidence 写清缺口）。
5. 每条 claim 必须至少绑定 1 个合法 evidence_ids。严格返回合法 JSON：
{
  "status": "answered | partial | insufficient",
  "claims": [
    {"text": "中文结论", "condition": "实验条件与来源简述（无特殊条件可写空串）", "evidence_ids": ["E1"]}
  ],
  "conflict_note": "若存在多论文条件差异或结论冲突写清说明，否则写空串",
  "missing_evidence": "若为 partial 或 insufficient 写清缺口，否则写空串"
}"""


def call_deepseek_json(
    client: OpenAI,
    messages: list[dict],
    max_retries: int = 2,
) -> dict:
    """HTTP 分级重试：乙类错误(401/400)立即停止，甲类错误(超时/429/5xx)退避重试。"""
    for attempt in range(max_retries + 1):
        try:
            resp = client.chat.completions.create(
                model="deepseek-chat",
                temperature=0,
                response_format={"type": "json_object"},
                messages=messages,
                timeout=30,
            )
            return json.loads(resp.choices[0].message.content or "{}")
        except (AuthenticationError, BadRequestError) as exc:
            raise RuntimeError(
                f"API 确定性错误（不可重试，请检查 DEEPSEEK_API_KEY 或参数）：{type(exc).__name__}"
            ) from exc
        except (
            APITimeoutError,
            APIConnectionError,
            RateLimitError,
            InternalServerError,
            json.JSONDecodeError,
        ) as exc:
            if attempt >= max_retries:
                raise RuntimeError(
                    f"API 临时故障，已重试 {max_retries} 次仍失败：{type(exc).__name__}"
                ) from exc
            wait_sec = 1.5 * (attempt + 1)
            time.sleep(wait_sec)
    raise RuntimeError("未知调用失败")


def build_evidence_map(hits: list[dict]) -> tuple[dict[str, dict], str]:
    """将候选段落编号为 E1..Ek，返回查表字典与喂给模型的上下文块。"""
    evidence_map: dict[str, dict] = {}
    blocks: list[str] = []
    for idx, hit in enumerate(hits, start=1):
        eid = f"E{idx}"
        evidence_map[eid] = hit
        blocks.append(f"[{eid}] (paper={hit['paper']}, page={hit['page_no']})\n{hit['text']}")
    return evidence_map, "\n\n".join(blocks)


def validate_and_backfill(
    raw: dict,
    evidence_map: dict[str, dict],
) -> tuple[dict | None, list[str]]:
    """纯本地硬把关：校验结构与编号白名单，并一字不差回填论文名、PDF 页码与英文原句。"""
    errors: list[str] = []
    if not isinstance(raw, dict):
        return None, ["模型输出不是 JSON 对象。"]

    status = raw.get("status")
    if status not in VALID_STATUSES:
        errors.append(f"status 非法: {status!r}，只允许 {sorted(VALID_STATUSES)}")

    claims = raw.get("claims")
    if not isinstance(claims, list):
        errors.append("claims 必须是列表。")
        claims = []

    conflict_note = str(raw.get("conflict_note", "") or "").strip()
    missing_evidence = str(raw.get("missing_evidence", "") or "").strip()

    if status in {"answered", "partial"} and len(claims) == 0:
        errors.append(f"status={status!r} 时至少需要 1 条带证据结论。")
    if status in {"partial", "insufficient"} and not missing_evidence:
        errors.append(f"status={status!r} 时必须在 missing_evidence 中写清证据缺口。")

    verified_claims: list[dict] = []
    for idx, claim in enumerate(claims, start=1):
        if not isinstance(claim, dict):
            errors.append(f"第 {idx} 条 claim 不是字典。")
            continue
        text = str(claim.get("text", "")).strip()
        condition = str(claim.get("condition", "") or "").strip()
        eids = claim.get("evidence_ids")
        if not text:
            errors.append(f"第 {idx} 条 claim 缺少 text。")
            continue
        if not isinstance(eids, list) or len(eids) == 0:
            errors.append(f"第 {idx} 条 claim 没有任何 evidence_ids（严禁无据结论）。")
            continue

        bad_eids = [eid for eid in eids if eid not in evidence_map]
        if bad_eids:
            errors.append(f"第 {idx} 条 claim 引用了不存在的编号: {bad_eids}")
            continue

        citations = [
            {
                "eid": eid,
                "chunk_id": evidence_map[eid]["chunk_id"],
                "paper": evidence_map[eid]["paper"],
                "page_no": evidence_map[eid]["page_no"],
                "quote": evidence_map[eid]["text"],
            }
            for eid in dict.fromkeys(eids)
        ]
        verified_claims.append({
            "text": text,
            "condition": condition,
            "citations": citations,
        })

    if errors:
        return None, errors

    return {
        "status": status,
        "claims": verified_claims,
        "conflict_note": conflict_note,
        "missing_evidence": missing_evidence,
    }, []


def append_qa_log(log_path: Path, record: dict) -> None:
    """追加写入 JSONL 日志（绝不记录 API Key）。"""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def answer_question(
    client: OpenAI,
    chunks: list[dict],
    bm25_stats: dict,
    question: str,
    top_k: int = 5,
    use_neighbors: bool = True,
    max_validation_retries: int = 1,
    log_path: Path | None = None,
) -> dict:
    """端到端受证据约束问答：改写 -> BM25 -> 邻接补全 -> 生成与校验重试 -> 回填。"""
    t0 = time.perf_counter()
    keywords = rewrite_to_english_keywords(client, question)
    hits = search_bm25(chunks, bm25_stats, keywords, top_k=top_k)
    top1_score = hits[0]["score"] if hits else 0.0

    if hits and use_neighbors:
        hits = expand_neighbor_chunks(chunks, bm25_stats, hits, max_total=top_k + 2)

    if not hits:
        result = {
            "question": question,
            "keywords": keywords,
            "status": "insufficient",
            "claims": [],
            "conflict_note": "",
            "missing_evidence": "本地论文库中未检索到相关段落。",
            "validation_retries": 0,
            "fallback_reason": "",
            "candidates": [],
        }
    else:
        evidence_map, context_block = build_evidence_map(hits)
        messages = [
            {"role": "system", "content": QA_SYSTEM_PROMPT},
            {"role": "user", "content": f"用户问题：{question}\n\n候选证据：\n{context_block}"},
        ]

        verified = None
        last_errors: list[str] = []
        retries_used = 0
        for attempt in range(max_validation_retries + 1):
            raw = call_deepseek_json(client, messages)
            verified, last_errors = validate_and_backfill(raw, evidence_map)
            if verified is not None:
                break
            if attempt < max_validation_retries:
                retries_used += 1
                messages.append({"role": "assistant", "content": json.dumps(raw, ensure_ascii=False)})
                messages.append({
                    "role": "user",
                    "content": "输出未通过本地校验：\n" + "\n".join(f"- {e}" for e in last_errors) + "\n请修正后重新返回合法 JSON。",
                })

        if verified is not None:
            result = {
                "question": question,
                "keywords": keywords,
                **verified,
                "validation_retries": retries_used,
                "fallback_reason": "",
                "candidates": hits,
            }
        else:
            result = {
                "question": question,
                "keywords": keywords,
                "status": "insufficient",
                "claims": [],
                "conflict_note": "",
                "missing_evidence": "模型多次未通过本地引用校验，已安全拦截。",
                "validation_retries": retries_used,
                "fallback_reason": "; ".join(last_errors),
                "candidates": hits,
            }

    result["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    if log_path is not None:
        append_qa_log(log_path, {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "question": question,
            "keywords": keywords,
            "top1_score": top1_score,
            "status": result["status"],
            "claims_count": len(result["claims"]),
            "validation_retries": result["validation_retries"],
            "latency_ms": result["latency_ms"],
        })
    return result


def format_answer_report(result: dict) -> str:
    """HAII 友好排版：突出实验条件、冲突提示、本地回填原句与证据缺口。"""
    badges = {
        "answered": "明确可答 [answered]",
        "partial": "仅部分可答 [partial]",
        "insufficient": "证据不足 [insufficient]",
    }
    lines = [
        f"问题: {result['question']}",
        f"改写关键词: {result['keywords']} | 状态: {badges.get(result['status'], result['status'])} | 耗时: {result['latency_ms']} ms | 校验重试: {result['validation_retries']} 次",
    ]
    if result["claims"]:
        lines.append("[中文结论与实验条件]")
        for i, claim in enumerate(result["claims"], start=1):
            cond = f" [条件: {claim['condition']}]" if claim.get("condition") else ""
            lines.append(f"  {i}. {claim['text']}{cond}")
            for cit in claim["citations"]:
                q_short = cit["quote"][:180] + ("..." if len(cit["quote"]) > 180 else "")
                lines.append(f"     └─ [{cit['eid']}] {cit['paper']} | PDF第 {cit['page_no']} 页 ({cit['chunk_id']})")
                lines.append(f"        原文: {q_short}")
    if result.get("conflict_note"):
        lines.append(f"[条件差异 / 冲突提示] {result['conflict_note']}")
    if result.get("missing_evidence"):
        lines.append(f"[证据缺口 / 拒答说明] {result['missing_evidence']}")
    return "\n".join(lines)
