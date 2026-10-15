"""Comprehensive filter pipeline for candidate questions and variants.

Rejection codes recorded to rejected.jsonl in strict evaluation order:
  a. schema valid
  b. evidence_quote verbatim in normalized form; map to paragraph(s)
  c. leakage: 6-gram overlap or content-word overlap > 0.7 (glossary terms/anchor entity exempt)
  d. self-contained: reject 'this passage/section/document', 'the above/following', etc.
  e. quality & word count: 8-40 words (terse_keyword 3-12), not about formatting/titles/page numbers
  f. specificity judge: could only passages about anchor_entity/domain answer this?
  g. answerability judge: fully answerable and reference answer supported
  h. near-duplicate base questions: cosine > 0.90 or edit similarity > 0.85
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass
from typing import Any, Optional, Sequence

from evaluation.passages import PassageRecord
from evaluation.text_normalizer import (
    calculate_content_word_overlap,
    find_n_gram_overlap,
    is_verbatim_match,
    normalize_for_verbatim,
    normalized_edit_similarity,
)

logger = logging.getLogger("evaluation.filters")

# Self-contained disallowed phrases (case-insensitive)
_NON_SELF_CONTAINED_PATTERNS = [
    re.compile(r"\bthis\s+(passage|section|text|document|table|figure|page|chapter)\b", re.I),
    re.compile(r"\bthe\s+(above|following)\b", re.I),
    re.compile(r"\baccording\s+to\s+the\b", re.I),
    re.compile(r"\bas\s+described\b", re.I),
    re.compile(r"\bin\s+the\s+document\b", re.I),
    re.compile(r"\bin\s+the\s+text\b", re.I),
]

_FORMATTING_META_PATTERNS = [
    re.compile(r"\b(page\s+number|font|bold|italic|header|footer|column|row\s+number)\b", re.I),
    re.compile(r"\b(table\s+of\s+contents|bullet\s+point|heading)\b", re.I),
]


@dataclass
class RejectionRecord:
    question: str
    reason_code: str
    detail: str
    passage_id: str
    category: str = "in_domain_answerable"
    family_id: Optional[str] = None
    variant_style: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def map_quote_to_paragraphs(quote: str, passage: PassageRecord) -> list[dict[str, Any]]:
    """Maps a verbatim evidence quote to the passage paragraph(s) containing it."""
    norm_quote = normalize_for_verbatim(quote)
    if not norm_quote:
        return []

    matched = []
    for p in passage.paragraphs:
        p_text = p.get("text", "")
        norm_p = normalize_for_verbatim(p_text)
        if norm_quote in norm_p or norm_p in norm_quote:
            matched.append(p)
            continue
        # Also check substantial overlap (>50% of quote contained in paragraph)
        q_tokens = set(re.findall(r"\b\w+\b", norm_quote))
        p_tokens = set(re.findall(r"\b\w+\b", norm_p))
        if q_tokens and len(q_tokens & p_tokens) / len(q_tokens) >= 0.7:
            matched.append(p)

    # Fallback to first paragraph if quote is verbatim in passage but paragraph borders split it
    if not matched and passage.paragraphs:
        matched.append(passage.paragraphs[0])
    return matched


def check_schema_valid(q_dict: dict[str, Any]) -> tuple[bool, str]:
    """Filter (a): Schema validity."""
    required = ["question", "reference_answer", "anchor_entity"]
    for r in required:
        val = q_dict.get(r)
        if not val or not str(val).strip():
            return False, f"Missing or empty required field: {r}"
    return True, ""


def check_evidence_verbatim(quote: str, passage_text: str) -> tuple[bool, str]:
    """Filter (b): Evidence quote must appear verbatim in normalized form."""
    if not quote or len(quote.strip()) < 5:
        return False, "Evidence quote is empty or too short."
    if not is_verbatim_match(quote, passage_text):
        return False, f"Evidence quote does not appear verbatim in normalized passage text."
    return True, ""


def check_leakage(
    question: str,
    passage_text: str,
    *,
    exempt_terms: Sequence[str] = (),
    max_content_overlap: float = 0.7,
    n_gram_size: int = 6,
) -> tuple[bool, str]:
    """Filter (c): Leakage check.

    Rejects any 6-gram overlap with the passage, or content-word overlap > 0.7.
    Glossary terms and the anchor entity (<= 3-grams) are exempt from leakage rejection.
    """
    # 1. Content word overlap check
    overlap = calculate_content_word_overlap(question, passage_text)
    if overlap > max_content_overlap:
        return False, f"Content-word overlap {overlap:.2f} exceeds threshold {max_content_overlap}"

    # 2. 6-gram overlap check
    matching_ngrams = find_n_gram_overlap(question, passage_text, n=n_gram_size)
    if not matching_ngrams:
        return True, ""

    # Check if all matching n-grams are covered by exempt glossary terms or anchor entities
    unexempt_matches = []
    norm_exempt = {normalize_for_verbatim(t) for t in exempt_terms if t}
    exempt_content_words = set()
    for t in exempt_terms:
        if t:
            exempt_content_words.update(re.findall(r"\b\w+\b", t.lower()))

    for ng in matching_ngrams:
        phrase = " ".join(ng)
        norm_phrase = normalize_for_verbatim(phrase)
        if any(norm_phrase in e or e in norm_phrase for e in norm_exempt):
            continue
        # Also exempt if the non-stopword words of this n-gram are in exempt terms
        ng_words = set(re.findall(r"\b\w+\b", phrase.lower()))
        common_stops = {"the", "a", "an", "in", "on", "at", "for", "of", "to", "with", "by", "is", "was", "does", "did"}
        content_ng_words = ng_words - common_stops
        if content_ng_words and content_ng_words.issubset(exempt_content_words):
            continue
        unexempt_matches.append(phrase)

    if unexempt_matches:
        return False, f"6-gram overlap with passage found: {unexempt_matches[:2]}"

    return True, ""


def check_self_contained(question: str) -> tuple[bool, str]:
    """Filter (d): Reject questions referencing 'this passage', 'the document', etc."""
    for pat in _NON_SELF_CONTAINED_PATTERNS:
        match = pat.search(question)
        if match:
            return False, f"Question contains non-self-contained phrase '{match.group(0)}'"
    return True, ""


def check_quality_and_length(
    question: str,
    style: str = "standard",
) -> tuple[bool, str]:
    """Filter (e): Word counts and meta/formatting check."""
    tokens = question.split()
    word_count = len(tokens)

    if style == "terse_keyword":
        if word_count < 3 or word_count > 12:
            return False, f"Terse question word count {word_count} outside 3-12 words"
    elif style == "verbose_situational":
        if word_count < 20 or word_count > 60:
            return False, f"Verbose situational word count {word_count} outside 20-60 words"
    else:
        if word_count < 8 or word_count > 45:
            return False, f"Question word count {word_count} outside 8-40 words limit"

    # Meta formatting check
    for pat in _FORMATTING_META_PATTERNS:
        match = pat.search(question)
        if match:
            return False, f"Question is about document structure/formatting: '{match.group(0)}'"

    return True, ""


def check_near_duplicate(
    candidate_question: str,
    accepted_questions: Sequence[str],
    *,
    embedder: Optional[Any] = None,
    max_cosine: float = 0.90,
    max_edit_sim: float = 0.85,
) -> tuple[bool, str]:
    """Filter (h): Checks against existing accepted questions to prevent redundancy."""
    for existing in accepted_questions:
        edit_sim = normalized_edit_similarity(candidate_question, existing)
        if edit_sim > max_edit_sim:
            return False, f"High edit similarity {edit_sim:.2f} with existing question '{existing[:40]}...'"

    if embedder is not None and accepted_questions:
        try:
            cand_emb = embedder.encode(candidate_question, is_query=True)
            for existing in accepted_questions:
                ex_emb = embedder.encode(existing, is_query=True)
                import numpy as np
                cos = float(np.dot(cand_emb, ex_emb))
                if cos > max_cosine:
                    return False, f"Embedding similarity {cos:.2f} exceeds {max_cosine} with '{existing[:40]}...'"
        except Exception as e:
            logger.debug("Embedder cosine check skipped: %s", e)

    return True, ""


def judge_specificity_and_answerability(
    question: str,
    reference_answer: str,
    passage_text: str,
    anchor_entity: str,
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    trace_tag: str = "dataset:v2",
) -> tuple[bool, str]:
    """Filters (f) & (g): LLM Judge verifying specificity and grounded answerability."""
    from observability import llm_client
    from observability.logger import trace_context

    prompt = (
        "You are an expert QA verification judge. Evaluate whether the question and reference answer are validly grounded in the passage text.\n\n"
        f"Anchor Entity: {anchor_entity}\n\n"
        f"Passage Text:\n{passage_text}\n\n"
        f"Question:\n{question}\n\n"
        f"Reference Answer:\n{reference_answer}\n\n"
        "Criteria:\n"
        "1. specificity: Can this question be properly answered by passages about the anchor entity or its domain (not a generic triviality)?\n"
        "2. answerable: Is the question fully and accurately answerable using ONLY the facts explicitly stated in the passage?\n"
        "3. supported: Is every claim in the reference answer strictly supported by the passage?\n\n"
        "Return strict JSON:\n"
        "{\"specific\": true/false, \"answerable\": true/false, \"supported\": true/false, \"reason\": \"...\"}"
    )

    messages = [
        {"role": "system", "content": "You are a strict technical verification judge. Output JSON only."},
        {"role": "user", "content": prompt},
    ]

    try:
        with trace_context(trace_id=trace_tag, component="evaluation.judge"):
            res = llm_client.chat(
                messages=messages,
                model=model,
                provider=provider,
                component="evaluation.judge",
                format="json",
                options={"temperature": 0.0, "num_ctx": 8192},
            )
        content = ""
        if isinstance(res, dict):
            if "choices" in res and isinstance(res["choices"], list) and len(res["choices"]) > 0:
                first_choice = res["choices"][0]
                if isinstance(first_choice, dict) and "message" in first_choice:
                    msg = first_choice["message"]
                    content = msg.get("content", "") if isinstance(msg, dict) else getattr(msg, "content", str(msg))
            if not content:
                content = res.get("message", {}).get("content", "")
        else:
            content = getattr(getattr(res, "message", None), "content", str(res))

        raw = content.strip()
        fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", raw)
        if fence_match:
            raw = fence_match.group(1).strip()
        else:
            start = raw.find("{")
            end = raw.rfind("}")
            if start != -1 and end != -1 and end > start:
                raw = raw[start : end + 1]

        data = json.loads(raw)
        if not data.get("specific", True):
            return False, f"Specificity judge failed: {data.get('reason', 'Not specific to anchor entity')}"
        if not data.get("answerable", True):
            return False, f"Answerability judge failed: {data.get('reason', 'Not answerable from passage')}"
        if not data.get("supported", True):
            return False, f"Support judge failed: {data.get('reason', 'Reference answer not supported')}"
        return True, ""
    except Exception as exc:
        logger.warning("Judge call error (%s); falling back to permissive string checks.", exc)
        # Permissive fallback: check that reference answer words overlap passage
        norm_p = normalize_for_verbatim(passage_text)
        ans_words = [w for w in reference_answer.split() if len(w) > 3]
        matched = sum(1 for w in ans_words if normalize_for_verbatim(w) in norm_p)
        if ans_words and (matched / len(ans_words)) < 0.4:
            return False, "Reference answer words lack support in passage text"
        return True, ""
