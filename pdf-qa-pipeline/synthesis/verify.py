"""Post-generation sentence-level claim verification against cited source chunks."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Optional, Sequence

from observability import llm_client
from observability.logger import log_tool_call

CITATION_MARKER_RE = re.compile(r"\[(\d+)\]")
VALID_VERDICTS = {"supported", "partial", "unsupported"}


def _extract_llm_text(response: Any) -> str:
    if isinstance(response, dict):
        if "message" in response and isinstance(response["message"], dict):
            return str(response["message"].get("content", "")).strip()
        if "choices" in response and response["choices"]:
            msg = response["choices"][0].get("message") or {}
            return str(msg.get("content", "")).strip()
    try:
        msg = getattr(response, "message", None) or response["message"]
        content = (
            getattr(msg, "content", None)
            if not isinstance(msg, dict)
            else msg.get("content")
        )
        return str(content or "").strip()
    except Exception:
        return str(response).strip()


def _parse_verdict_json(raw_text: str) -> tuple[str, str]:
    cleaned = raw_text.strip()
    match = re.search(r"\{[\s\S]*\}", cleaned)
    if match:
        try:
            obj = json.loads(match.group(0))
            if isinstance(obj, dict):
                for key in ("verdict", "status", "result", "support"):
                    val = str(obj.get(key, "")).strip().lower()
                    if val in VALID_VERDICTS:
                        return val, str(obj.get("reason", ""))
                for k in obj.keys():
                    if k.strip().lower() in VALID_VERDICTS:
                        return k.strip().lower(), str(obj.get(k, ""))
        except Exception:
            pass

    lower = cleaned.lower()
    if '"unsupported"' in lower or "unsupported" in lower:
        return "unsupported", cleaned[:200]
    if '"partial"' in lower or "partial" in lower:
        return "partial", cleaned[:200]
    return "supported", cleaned[:200]


def split_into_sentences(text: str) -> list[str]:
    """Splits answer text into individual sentences/bullet lines while preserving citations."""
    if not text or not text.strip():
        return []
    segments: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'\(\[])", stripped)
        for p in parts:
            if p.strip():
                segments.append(p.strip())
    return segments


def verify_answer(
    answer_text: str,
    sources_by_index: dict[int, dict[str, Any]],
    *,
    verify_mode: Optional[str] = None,
) -> dict[str, Any]:
    """Splits the answer into cited sentences and checks each against its cited chunk text only.

    Args:
        answer_text: Answer string with valid [n] markers.
        sources_by_index: 1-based index -> retrieved chunk dict.
        verify_mode: 'flag' (default) or 'strip'. Reads VERIFY_MODE env var if None.

    Returns:
        {
            "answer": final_answer_text,
            "verified": bool,
            "unsupported_claims": list[dict],
            "sentence_verdicts": list[dict],
        }
    """
    mode = (verify_mode or os.environ.get("VERIFY_MODE", "flag")).strip().lower()
    if mode not in ("flag", "strip"):
        mode = "flag"

    sentences = split_into_sentences(answer_text)
    unsupported_claims: list[dict[str, Any]] = []
    sentence_verdicts: list[dict[str, Any]] = []
    output_sentences: list[str] = []

    for sent in sentences:
        cited_nums = sorted(
            {
                int(m)
                for m in CITATION_MARKER_RE.findall(sent)
                if int(m) in sources_by_index
            }
        )
        if not cited_nums:
            output_sentences.append(sent)
            continue

        cited_texts = []
        cited_chunk_ids = []
        for idx in cited_nums:
            src = sources_by_index[idx]
            cited_chunk_ids.append(src.get("chunk_id"))
            cited_texts.append(f"[{idx}] {src.get('content') or src.get('text', '')}")

        joined_sources = "\n\n".join(cited_texts)
        prompt = (
            "You are a strict grounding verifier.\n"
            "Given ONLY the cited source text below, evaluate whether the claim sentence is "
            "supported by the cited source text.\n"
            "Rules:\n"
            "- Return 'supported' if all facts in the sentence come from the cited source text "
            "(or if the sentence accurately states that a detail is not specified in the source text).\n"
            "- Return 'partial' if the core claim is in the source text but minor phrasing goes slightly beyond.\n"
            "- Return 'unsupported' if the sentence states facts, numbers, or specifications not present in the source text.\n"
            'Respond ONLY with valid JSON: {"verdict": "supported"|"partial"|"unsupported", "reason": "..."}\n\n'
            f"CITED SOURCE TEXT:\n{joined_sources}\n\n"
            f"CLAIM SENTENCE:\n{sent}"
        )

        start = time.perf_counter()
        try:
            resp = llm_client.chat(
                messages=[{"role": "user", "content": prompt}],
                component="synthesis.verify",
                metadata={
                    "cited_indices": cited_nums,
                    "cited_chunk_ids": cited_chunk_ids,
                },
            )
            raw_reply = _extract_llm_text(resp)
            verdict, reason = _parse_verdict_json(raw_reply)
            elapsed_ms = (time.perf_counter() - start) * 1000.0

            verdict_record = {
                "sentence": sent,
                "cited_indices": cited_nums,
                "cited_chunk_ids": cited_chunk_ids,
                "verdict": verdict,
                "reason": reason,
                "verify_mode": mode,
            }
            sentence_verdicts.append(verdict_record)

            log_tool_call(
                component="synthesis.verify",
                tool_name="verify_sentence",
                input_payload={
                    "sentence": sent,
                    "cited_indices": cited_nums,
                    "cited_chunk_ids": cited_chunk_ids,
                },
                output_payload=verdict_record,
                latency_ms=elapsed_ms,
                status="ok",
            )

            if verdict == "unsupported":
                unsupported_claims.append(verdict_record)
                if mode == "strip":
                    continue
                else:
                    output_sentences.append(f"{sent} [unsupported]")
            else:
                output_sentences.append(sent)

        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            log_tool_call(
                component="synthesis.verify",
                tool_name="verify_sentence",
                input_payload={"sentence": sent, "cited_indices": cited_nums},
                output_payload=None,
                latency_ms=elapsed_ms,
                status="error",
                error=f"{type(exc).__name__}: {exc}",
            )
            output_sentences.append(sent)

    final_text = " ".join(output_sentences) if mode == "strip" or unsupported_claims else answer_text
    return {
        "answer": final_text,
        "verified": len(unsupported_claims) == 0,
        "unsupported_claims": unsupported_claims,
        "sentence_verdicts": sentence_verdicts,
    }
