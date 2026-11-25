"""Grounded question answering with numbered citations [1]..[n] and claim verification."""

from __future__ import annotations

import re
from typing import Any, Optional, Sequence

from observability import llm_client
from observability.logger import log_tool_call
from retrieval.retriever import retrieve
from retrieval.vector_store import VectorStore
from synthesis.verify import verify_answer, _extract_llm_text

NO_DOCS_REPLY = "No documents are indexed yet. Please upload a PDF document first."
NO_HITS_REPLY = "I couldn't find this in the uploaded documents"

CITATION_RE = re.compile(r"\[(\d+)\]")


def _format_source_block(idx: int, hit: dict[str, Any]) -> str:
    doc_label = hit.get("doc_title") or hit.get("doc_id") or "Document"
    page_start = int(hit.get("page", 0)) + 1  # 1-indexed for human display, keep raw in metadata
    page_end = int(hit.get("page_end", hit.get("page", 0))) + 1
    page_str = f"p. {page_start}" if page_start == page_end else f"pp. {page_start}-{page_end}"
    section = hit.get("section_title") or "General"
    is_fig = bool(hit.get("is_ai_generated") or hit.get("block_type") == "figure")
    type_tag = " [AI-generated figure caption]" if is_fig else ""
    body = hit.get("expanded_content") or hit.get("content") or ""
    return (
        f"[{idx}] Document: {doc_label} | Page: {page_str} (0-idx: {hit.get('page', 0)}) "
        f"| Section: {section}{type_tag}\n{body}"
    )


def _strip_invalid_markers_and_collect(
    text: str, max_index: int
) -> tuple[str, list[int]]:
    """Strips any [n] marker where n < 1 or n > max_index and returns ordered unique valid indices."""
    valid_indices: list[int] = []

    def _repl(match: re.Match) -> str:
        num = int(match.group(1))
        if 1 <= num <= max_index:
            if num not in valid_indices:
                valid_indices.append(num)
            return f"[{num}]"
        return ""

    cleaned = CITATION_RE.sub(_repl, text)
    # Clean up any double spaces before punctuation left by stripped markers
    cleaned = re.sub(r"[ \t]+([.,;:])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip(), valid_indices


def _make_snippet(content: str, max_chars: int = 240) -> str:
    compact = " ".join((content or "").split())
    if len(compact) <= max_chars:
        return compact
    return compact[:max_chars].rstrip() + "..."


def answer(
    question: str,
    session_history: Optional[Sequence[dict[str, Any]]] = None,
    *,
    k: int = 8,
    min_score: Optional[float] = None,
    domain_ids: Optional[Sequence[str]] = None,
    doc_ids: Optional[Sequence[str]] = None,
    expand_neighbors: bool = False,
    user_roles: Optional[Sequence[str]] = None,
    verify: bool = True,
    verify_mode: Optional[str] = None,
    vector_store: Optional[VectorStore] = None,
) -> dict[str, Any]:
    """Answers `question` grounded strictly in retrieved chunks.

    Returns:
        {
            "answer": str,
            "citations": list[dict],
            "retrieved": list[dict],
            "verified": bool,
            "unsupported_claims": list[dict],
        }
    """
    store = vector_store or VectorStore()

    # 1. Check if any active documents are indexed
    active_count = store.count_active_chunks(doc_ids=doc_ids)
    if active_count == 0:
        log_tool_call(
            component="synthesis.answer",
            tool_name="grounded_answer_no_docs",
            input_payload={"question": question},
            output_payload={"answer": NO_DOCS_REPLY, "active_chunks": 0},
            status="ok",
        )
        return {
            "answer": NO_DOCS_REPLY,
            "citations": [],
            "retrieved": [],
            "verified": True,
            "unsupported_claims": [],
        }

    # 2. Retrieve relevant chunks above min_score
    hits = retrieve(
        query=question,
        k=k,
        domain_ids=domain_ids,
        doc_ids=doc_ids,
        min_score=min_score,
        expand_neighbors=expand_neighbors,
        user_roles=user_roles,
        vector_store=store,
    )

    if not hits:
        log_tool_call(
            component="synthesis.answer",
            tool_name="grounded_answer_no_hits",
            input_payload={"question": question},
            output_payload={"answer": NO_HITS_REPLY, "hits": 0},
            status="ok",
        )
        return {
            "answer": NO_HITS_REPLY,
            "citations": [],
            "retrieved": [],
            "verified": True,
            "unsupported_claims": [],
        }

    # 3. Build numbered sources [1]..[n]
    sources_by_index: dict[int, dict[str, Any]] = {}
    formatted_sources: list[str] = []
    for idx, hit in enumerate(hits, start=1):
        sources_by_index[idx] = hit
        formatted_sources.append(_format_source_block(idx, hit))

    sources_block = "\n\n---\n\n".join(formatted_sources)

    system_prompt = (
        "You are a technical document assistant. Follow these strict grounding rules:\n"
        "1. Answer ONLY from the numbered sources [1]..[n] provided below.\n"
        "2. Place the source marker [n] immediately after every claim or sentence that uses source n (e.g., 'Cavitation damages the impeller [1].').\n"
        "3. Never cite a source number outside [1]..[" + str(len(hits)) + "].\n"
        "4. If the provided sources do not contain the answer—or do not specify a requested number, temperature, pressure, or specification—explicitly state that it is not specified in the uploaded documents.\n"
        "5. NEVER use outside knowledge. NEVER invent or guess numbers, temperatures, or specifications.\n"
        "6. Sources tagged with [AI-generated figure caption] are AI-generated visual descriptions of diagrams; if you cite one, mention that it is from an AI-generated figure caption."
    )

    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]

    if session_history:
        for msg in list(session_history)[-6:]:
            role = msg.get("role")
            content = msg.get("content")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": str(content)})

    user_content = (
        f"SOURCES:\n{sources_block}\n\n"
        f"QUESTION: {question}\n\n"
        "Provide a grounded answer following all rules above:"
    )
    messages.append({"role": "user", "content": user_content})

    # 4. Call active LLM (resolved dynamically via llm_client.get_active_llm_config)
    response = llm_client.chat(
        messages=messages,
        component="synthesis.answer",
        metadata={
            "question": question,
            "source_count": len(hits),
            "source_chunk_ids": [h["chunk_id"] for h in hits],
        },
    )
    raw_answer = _extract_llm_text(response)

    # 5. Parse [n] markers and strip any marker referencing a non-existent source
    cleaned_answer, cited_indices = _strip_invalid_markers_and_collect(
        raw_answer, max_index=len(hits)
    )

    # 6. Verify cited claims against their cited chunk text
    verified = True
    unsupported_claims: list[dict[str, Any]] = []
    if verify and cited_indices:
        v_res = verify_answer(
            cleaned_answer,
            sources_by_index=sources_by_index,
            verify_mode=verify_mode,
        )
        cleaned_answer = v_res["answer"]
        verified = v_res["verified"]
        unsupported_claims = v_res["unsupported_claims"]
        # Re-collect cited indices in case strip mode removed a sentence
        _, cited_indices = _strip_invalid_markers_and_collect(
            cleaned_answer, max_index=len(hits)
        )

    # 7. Build citations list strictly from real cited chunks
    citations: list[dict[str, Any]] = []
    for idx in cited_indices:
        hit = sources_by_index[idx]
        is_fig = bool(
            hit.get("is_ai_generated") or hit.get("block_type") == "figure"
        )
        citations.append({
            "index": idx,
            "chunk_id": hit.get("chunk_id"),
            "doc_id": hit.get("doc_id"),
            "doc_title": hit.get("doc_title") or hit.get("doc_id"),
            "section_title": hit.get("section_title") or "",
            "page": hit.get("page", 0),
            "page_end": hit.get("page_end", hit.get("page", 0)),
            "block_type": hit.get("block_type", "text"),
            "is_ai_generated": is_fig,
            "caption_tag": "AI-generated caption" if is_fig else None,
            "snippet": _make_snippet(hit.get("content", "")),
            "content": hit.get("content", ""),
            "score": round(float(hit.get("score", 0.0)), 4),
        })

    return {
        "answer": cleaned_answer,
        "citations": citations,
        "retrieved": hits,
        "verified": verified,
        "unsupported_claims": unsupported_claims,
    }
