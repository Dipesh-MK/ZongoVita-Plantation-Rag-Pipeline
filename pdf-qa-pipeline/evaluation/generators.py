"""Question generation pipelines for Base, Variants, Cross-Domain, Unanswerable, Irrelevant, and Misguided categories.

All LLM calls are routed through observability.llm_client with trace context 'dataset:<name>'.
"""

from __future__ import annotations

import json
import logging
import random
import re
import uuid
from typing import Any, Optional, Sequence

from domains.glossary import DomainGlossary
from domains.taxonomy import DomainTaxonomy
from evaluation.filters import (
    RejectionRecord,
    check_evidence_verbatim,
    check_leakage,
    check_near_duplicate,
    check_quality_and_length,
    check_schema_valid,
    check_self_contained,
    judge_specificity_and_answerability,
    map_quote_to_paragraphs,
)
from evaluation.passages import PassageRecord
from evaluation.text_normalizer import (
    is_verbatim_match,
    normalize_for_verbatim,
    normalized_edit_similarity,
)
from observability import llm_client
from observability.logger import trace_context

logger = logging.getLogger("evaluation.generators")

VARIANT_STYLES_ORDER = [
    "formal_technical",
    "plain_language",
    "terse_keyword",
    "verbose_situational",
    "jargon_abbrev",
    "noisy",
]

COMMON_ABBREVIATIONS = {
    "API", "OSD", "CAPA", "OOS", "BMR", "IQ", "OQ", "PQ", "AHU", "SOP",
    "HEPA", "HVAC", "GMP", "cGMP", "WFI", "RH", "CFM", "PLC", "CIP", "SIP"
}


def _extract_chat_content(res: Any) -> str:
    """Extracts raw string content from an LLM chat response (dict, ChatResponse, or str)."""
    if isinstance(res, dict):
        if "choices" in res and isinstance(res["choices"], list) and len(res["choices"]) > 0:
            first_choice = res["choices"][0]
            if isinstance(first_choice, dict) and "message" in first_choice:
                msg = first_choice["message"]
                return msg.get("content", "") if isinstance(msg, dict) else getattr(msg, "content", str(msg))
        msg = res.get("message", {})
        return msg.get("content", "") if isinstance(msg, dict) else str(msg)
    if hasattr(res, "choices") and len(res.choices) > 0:
        c = res.choices[0]
        if hasattr(c, "message") and hasattr(c.message, "content"):
            return str(c.message.content or "")
    if hasattr(res, "message"):
        msg = res.message
        if hasattr(msg, "content"):
            return str(msg.content or "")
        if isinstance(msg, dict):
            return str(msg.get("content", ""))
    return str(res)


def _parse_json_payload(res: Any) -> dict[str, Any]:
    """Extracts and parses JSON from an LLM response, stripping markdown fences if present."""
    raw = _extract_chat_content(res).strip()
    if not raw:
        return {}
    # Strip markdown ```json ... ``` code fence
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", raw)
    if fence_match:
        raw = fence_match.group(1).strip()
    else:
        # Fallback to outer brackets if response contains preamble/postscript
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1 and end > start:
            raw = raw[start : end + 1]
    return json.loads(raw)


# =========================================================================
# A2. BASE QUESTIONS, FACT-FIRST
# =========================================================================

def _is_new_fact(candidate_quote: str, existing_quotes: Sequence[str], threshold: float = 0.50) -> bool:
    """Returns True if candidate_quote overlaps existing evidence quotes by < threshold of tokens."""
    c_tokens = set(re.findall(r"[a-zA-Z0-9]+", candidate_quote.lower()))
    if not c_tokens:
        return False
    for ex in existing_quotes:
        ex_tokens = set(re.findall(r"[a-zA-Z0-9]+", ex.lower()))
        if not ex_tokens:
            continue
        overlap = len(c_tokens & ex_tokens) / len(c_tokens)
        if overlap >= threshold:
            return False
    return True


def extract_atomic_facts(
    passage: PassageRecord,
    *,
    max_facts: int = 15,
    fact_rounds: int = 3,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    trace_tag: str = "dataset:v2",
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Lists atomic facts with verbatim evidence quotes from passage using a fact exhaustion loop.

    After the first listing call, runs up to fact_rounds follow-up calls requesting additional
    facts not yet covered. Stops when a round adds no new verified fact (new = evidence_quote
    overlapping an existing one by < 50% of normalized tokens). Caps total at max_facts.
    Returns (verified_facts, round_stats).
    """
    verified_facts: list[dict[str, Any]] = []
    existing_quotes: list[str] = []
    round_stats: dict[str, int] = {}

    # Initial call (Round 0)
    prompt = (
        "You are an expert pharmaceutical plant technical analyst.\n"
        f"Read the following technical passage from section '{passage.section_title}' and extract distinct, concrete ATOMIC FACTS.\n"
        "Rules:\n"
        "1. Skip boilerplate, introductory remarks, and sentence fragments.\n"
        "2. For each fact, provide 'fact_text' (a clear technical statement) and 'evidence_quote'.\n"
        "3. CRITICAL: 'evidence_quote' MUST BE EXACTLY 1 TO 2 SENTENCES COPIED VERBATIM FROM THE PASSAGE TEXT.\n"
        "4. Identify the specific 'anchor_entity' (e.g., 'centrifugal pump', 'rotary tablet press', 'chilled water coil').\n\n"
        f"Passage Text:\n{passage.text}\n\n"
        "Return strict JSON format:\n"
        "{\"facts\": [{\"fact_id\": \"f1\", \"fact_text\": \"...\", \"evidence_quote\": \"...\", \"anchor_entity\": \"...\"}]}"
    )

    try:
        with trace_context(trace_id=trace_tag, component="evaluation.extract_facts"):
            res = llm_client.chat(
                messages=[
                    {"role": "system", "content": "You are a precise technical analyst. Output strict JSON only."},
                    {"role": "user", "content": prompt},
                ],
                model=model,
                provider=provider,
                component="evaluation.extract_facts",
                format="json",
                options={"temperature": 0.0, "num_ctx": 8192},
            )
        data = _parse_json_payload(res)
        raw_facts = data.get("facts", [])
    except Exception as exc:
        logger.warning("Fact extraction round 0 failed on %s: %s", passage.passage_id, exc)
        raw_facts = []

    round_0_added = 0
    for f in raw_facts:
        if len(verified_facts) >= max_facts:
            break
        eq = f.get("evidence_quote", "").strip()
        if not eq:
            continue
        if is_verbatim_match(eq, passage.text) and _is_new_fact(eq, existing_quotes):
            verified_facts.append({
                "fact_id": f.get("fact_id") or f"f_{uuid.uuid4().hex[:6]}",
                "fact_text": f.get("fact_text", "").strip(),
                "evidence_quote": eq,
                "anchor_entity": f.get("anchor_entity") or passage.section_title,
            })
            existing_quotes.append(eq)
            round_0_added += 1

    round_stats["round_0"] = round_0_added

    # Follow-up exhaustion loop (Rounds 1 .. fact_rounds)
    for r in range(1, fact_rounds + 1):
        if len(verified_facts) >= max_facts:
            break

        existing_summary = "\n".join(f"- {f['fact_text']} (Quote: \"{f['evidence_quote']}\")" for f in verified_facts)
        followup_prompt = (
            "You are an expert pharmaceutical plant technical analyst.\n"
            f"Passage Text:\n{passage.text}\n\n"
            f"Here are the facts already listed:\n{existing_summary}\n\n"
            "List additional atomic facts in the passage NOT covered by them, each with a verbatim evidence_quote; "
            "return an empty list if there are none.\n"
            "Rules:\n"
            "1. Each fact must be genuinely new and not redundant with already listed facts.\n"
            "2. 'evidence_quote' MUST be copied verbatim from the passage text.\n"
            "3. Identify the specific 'anchor_entity'.\n\n"
            "Return strict JSON format:\n"
            "{\"facts\": [{\"fact_id\": \"f_new_1\", \"fact_text\": \"...\", \"evidence_quote\": \"...\", \"anchor_entity\": \"...\"}]}"
        )

        try:
            with trace_context(trace_id=trace_tag, component="evaluation.extract_facts"):
                res = llm_client.chat(
                    messages=[
                        {"role": "system", "content": "You are a precise technical analyst. Output strict JSON only."},
                        {"role": "user", "content": followup_prompt},
                    ],
                    model=model,
                    provider=provider,
                    component="evaluation.extract_facts",
                    format="json",
                    options={"temperature": 0.2, "num_ctx": 8192},
                )
            data = _parse_json_payload(res)
            raw_followup = data.get("facts", [])
        except Exception as exc:
            logger.warning("Fact extraction follow-up round %d failed on %s: %s", r, passage.passage_id, exc)
            break

        round_added = 0
        for f in raw_followup:
            if len(verified_facts) >= max_facts:
                break
            eq = f.get("evidence_quote", "").strip()
            if not eq:
                continue
            # New = verbatim in passage and token overlap < 50% with all existing evidence quotes
            if is_verbatim_match(eq, passage.text) and _is_new_fact(eq, existing_quotes, threshold=0.50):
                verified_facts.append({
                    "fact_id": f.get("fact_id") or f"f_{uuid.uuid4().hex[:6]}",
                    "fact_text": f.get("fact_text", "").strip(),
                    "evidence_quote": eq,
                    "anchor_entity": f.get("anchor_entity") or passage.section_title,
                })
                existing_quotes.append(eq)
                round_added += 1

        round_stats[f"round_{r}"] = round_added
        if round_added == 0:
            # Exhaustion stop condition
            break

    return verified_facts[:max_facts], round_stats


def generate_base_question_for_fact(
    fact: dict[str, Any],
    passage: PassageRecord,
    glossary: DomainGlossary,
    *,
    question_type: str = "factual",
    subtype: str = "standard",
    model: Optional[str] = None,
    provider: Optional[str] = None,
    trace_tag: str = "dataset:v2",
) -> Optional[dict[str, Any]]:
    """Call 2: Generates exactly one base question for an atomic fact."""
    known_terms = glossary.find_terms_in_text(passage.text)
    anchor = fact.get("anchor_entity") or passage.section_title

    prompt = (
        "You are an industrial and pharmaceutical plant technician.\n"
        f"Generate exactly ONE technical question based SOLELY on the atomic fact and passage below.\n\n"
        f"Passage (Section: {passage.section_title}):\n{passage.text}\n\n"
        f"Atomic Fact: {fact.get('fact_text')}\n"
        f"Evidence Quote: {fact.get('evidence_quote')}\n"
        f"Anchor Entity: {anchor}\n"
        f"Desired Question Type: {question_type} (factual | explanation | conditional_or_comparison | procedural | table_lookup)\n"
        f"Desired Subtype: {subtype} (domain_term | plain_language | standard)\n"
        f"Known Glossary Terms in passage: {', '.join(known_terms[:15]) if known_terms else 'none'}\n\n"
        "Rules:\n"
        f"1. The question MUST contain the anchor entity ('{anchor}') or an explicit lay synonym.\n"
        "2. The question must be completely self-contained. Never use phrases like 'in this passage' or 'according to the text'.\n"
        "3. Provide a concise 'reference_answer' grounded strictly in the evidence quote.\n"
        "4. Provide a list of 'key_facts' (bullet points) and 'terms_used'.\n\n"
        "Return strict JSON:\n"
        "{\"question\": \"...\", \"reference_answer\": \"...\", \"key_facts\": [\"...\"], \"terms_used\": [\"...\"], \"anchor_entity\": \"...\"}"
    )

    messages = [
        {"role": "system", "content": "You are a senior plant operations engineer. Output JSON only."},
        {"role": "user", "content": prompt},
    ]

    try:
        with trace_context(trace_id=trace_tag, component="evaluation.generate_question"):
            res = llm_client.chat(
                messages=messages,
                model=model,
                provider=provider,
                component="evaluation.generate_question",
                format="json",
                options={"temperature": 0.2, "num_ctx": 8192},
            )
        data = _parse_json_payload(res)
        q = data.get("question", "").strip()
        ans = data.get("reference_answer", "").strip()
        if not q or not ans:
            return None

        # Verify terms used in glossary
        for t in data.get("terms_used", []):
            glossary.add_term_if_verified(t, passage.passage_id, passage.text, passage.domain_ids)

        return {
            "question": q,
            "reference_answer": ans,
            "key_facts": data.get("key_facts", [fact.get("fact_text")]),
            "terms_used": data.get("terms_used", []),
            "anchor_entity": data.get("anchor_entity") or anchor,
            "evidence_quote": fact.get("evidence_quote"),
            "question_type": question_type,
            "subtype": subtype,
        }
    except Exception as exc:
        logger.warning("Base question generation failed: %s", exc)
        return None


# =========================================================================
# A3. PARAPHRASE VARIANTS
# =========================================================================

def generate_paraphrase_variants(
    base_question: str,
    reference_answer: str,
    passage: PassageRecord,
    *,
    num_variants: int = 4,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    trace_tag: str = "dataset:v2",
) -> list[dict[str, str]]:
    """Generates num_variants distinct rephrasings in distinctive styles with one equivalence check."""
    styles = VARIANT_STYLES_ORDER[:num_variants]

    prompt = (
        "You are an expert in natural language variation and operator questioning.\n"
        f"Rephrase the following base question into {len(styles)} DISTINCT styles.\n"
        f"Base Question: {base_question}\n"
        f"Passage Context:\n{passage.text}\n\n"
        f"Required Styles:\n{chr(10).join(f'- {s}' for s in styles)}\n\n"
        "Rules:\n"
        "1. Maintain EXACT same intent and technical meaning. The same passage text must answer every variant.\n"
        "2. Preserve the core anchor entity concept (lay synonyms allowed).\n"
        "3. Do not copy any 6-gram word sequences from the passage text.\n"
        "4. Each variant must be distinct from the base question and from sibling variants.\n"
        "Style definitions:\n"
        "- formal_technical: rigorous engineering/regulatory terminology.\n"
        "- plain_language: conversational, no jargon, simple wording.\n"
        "- terse_keyword: 3 to 12 words, keyword style, '?' optional.\n"
        "- verbose_situational: 25 to 45 words, an operator describing an active floor situation.\n"
        "- jargon_abbrev: uses standard pharmaceutical abbreviations (e.g. API, OSD, AHU, SOP, GMP).\n"
        "- noisy: slight colloquial typos or all lowercase (only if requested).\n\n"
        "Return strict JSON:\n"
        "{\"variants\": [{\"style\": \"...\", \"question\": \"...\"}]}"
    )

    messages = [
        {"role": "system", "content": "You are a technical linguistics expert. Output strict JSON only."},
        {"role": "user", "content": prompt},
    ]

    try:
        with trace_context(trace_id=trace_tag, component="evaluation.paraphrase"):
            res = llm_client.chat(
                messages=messages,
                model=model,
                provider=provider,
                component="evaluation.paraphrase",
                format="json",
                options={"temperature": 0.4, "num_ctx": 8192},
            )
        data = _parse_json_payload(res)
        raw_variants = data.get("variants", [])
    except Exception as exc:
        logger.warning("Variant generation call failed: %s", exc)
        return []

    # Filter distinctness against base and siblings
    accepted_variants: list[dict[str, str]] = []
    seen_texts = [base_question]

    for v in raw_variants:
        q_text = v.get("question", "").strip()
        style = v.get("style", "formal_technical")
        if not q_text:
            continue

        # Distinctness check (normalized edit sim <= 0.85 against base and siblings)
        is_distinct = True
        for prev in seen_texts:
            sim = normalized_edit_similarity(q_text, prev)
            if sim > 0.85:
                is_distinct = False
                break
        if is_distinct:
            accepted_variants.append({"style": style, "question": q_text})
            seen_texts.append(q_text)

    # Single family equivalence judge call
    if accepted_variants:
        verified_variants = judge_variant_equivalence_batch(
            base_question=base_question,
            reference_answer=reference_answer,
            variants=accepted_variants,
            passage_text=passage.text,
            model=model,
            provider=provider,
            trace_tag=trace_tag,
        )
        return verified_variants

    return accepted_variants


def judge_variant_equivalence_batch(
    base_question: str,
    reference_answer: str,
    variants: list[dict[str, str]],
    passage_text: str,
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    trace_tag: str = "dataset:v2",
) -> list[dict[str, str]]:
    """One equivalence judge call per family confirming variants share meaning and passage grounding."""
    prompt = (
        "You are an equivalence verification judge. Given a base question, reference answer, passage, and candidate variants, "
        "verify each variant.\n\n"
        f"Passage:\n{passage_text}\n\n"
        f"Base Question: {base_question}\n"
        f"Reference Answer: {reference_answer}\n\n"
        f"Variants to judge:\n{json.dumps(variants, indent=2)}\n\n"
        "Criteria for each variant:\n"
        "- same_intent: Does it ask for the same technical information?\n"
        "- answerable_from_passage: Is it fully answered by this passage alone?\n\n"
        "Return strict JSON:\n"
        "{\"results\": [{\"index\": 0, \"valid\": true/false, \"reason\": \"...\"}]}"
    )

    messages = [
        {"role": "system", "content": "You are a strict QA verification judge. Output JSON only."},
        {"role": "user", "content": prompt},
    ]

    try:
        with trace_context(trace_id=trace_tag, component="evaluation.judge_equivalence"):
            res = llm_client.chat(
                messages=messages,
                model=model,
                provider=provider,
                component="evaluation.judge_equivalence",
                format="json",
                options={"temperature": 0.0, "num_ctx": 8192},
            )
        data = _parse_json_payload(res)
        results = data.get("results", [])
        valid_indices = {r.get("index") for r in results if r.get("valid", True)}
        return [v for idx, v in enumerate(variants) if idx in valid_indices or not results]
    except Exception as exc:
        logger.warning("Equivalence judge call failed (%s); keeping generated variants.", exc)
        return variants


# =========================================================================
# A5. SECTIONS: CROSS-DOMAIN, UNANSWERABLE, IRRELEVANT, MISGUIDED
# =========================================================================

def generate_cross_domain_question(
    passages: Sequence[PassageRecord],
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    trace_tag: str = "dataset:v2",
) -> Optional[dict[str, Any]]:
    """Generates a question that strictly requires information from all provided distinct-domain passages."""
    if len(passages) < 2:
        return None

    passages_payload = "\n\n".join(
        f"--- PASSAGE {idx + 1} (Domain: {', '.join(p.domain_ids)} | Doc: {p.doc_filename} | Sec: {p.section_title}) ---\n{p.text}"
        for idx, p in enumerate(passages)
    )

    prompt = (
        "You are an industrial integration engineer.\n"
        "Generate exactly ONE technical question that STRICTLY REQUIRES synthesizing facts from ALL of the following distinct passages.\n"
        "The question MUST NOT be answerable from any single passage alone.\n\n"
        f"{passages_payload}\n\n"
        "Rules:\n"
        "1. Must require concrete information from each passage (e.g., relating motor power to pump delivery, or chilled water to AHU cooling).\n"
        "2. Provide evidence quotes verbatim from EACH passage.\n"
        "3. Provide a combined reference answer.\n\n"
        "Return strict JSON:\n"
        "{\"question\": \"...\", \"reference_answer\": \"...\", \"evidence_quotes\": [\"quote_from_p1\", \"quote_from_p2\"], \"anchor_entity\": \"...\"}"
    )

    messages = [
        {"role": "system", "content": "You are a systems integration engineer. Output JSON only."},
        {"role": "user", "content": prompt},
    ]

    try:
        with trace_context(trace_id=trace_tag, component="evaluation.generate_cross_domain"):
            res = llm_client.chat(
                messages=messages,
                model=model,
                provider=provider,
                component="evaluation.generate_cross_domain",
                format="json",
                options={"temperature": 0.2, "num_ctx": 8192},
            )
        data = _parse_json_payload(res)
        q = data.get("question", "").strip()
        ans = data.get("reference_answer", "").strip()
        quotes = data.get("evidence_quotes", [])

        if not q or not ans or len(quotes) < len(passages):
            return None

        # Verify all quotes verbatim in their respective passages
        for idx, quote in enumerate(quotes[:len(passages)]):
            if not is_verbatim_match(quote, passages[idx].text):
                return None

        return {
            "question": q,
            "reference_answer": ans,
            "evidence_quotes": quotes,
            "anchor_entity": data.get("anchor_entity") or passages[0].section_title,
        }
    except Exception as exc:
        logger.warning("Cross-domain generation error: %s", exc)
        return None


def generate_in_domain_unanswerable_question(
    passage: PassageRecord,
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    trace_tag: str = "dataset:v2",
) -> Optional[dict[str, Any]]:
    """Generates a question on the passage topic asking for a missing detail (model number, cost, vendor, date)."""
    prompt = (
        "You are a plant quality auditor.\n"
        f"Read this technical passage about '{passage.section_title}'.\n"
        "Generate a question that stays tightly on this passage's specific topic, but asks for a specific detail "
        "that IS NOT STATED anywhere in the passage text (such as an exact vendor name, manufacturing year, purchase cost, "
        "or specific catalog model number).\n\n"
        f"Passage Text:\n{passage.text}\n\n"
        "Return strict JSON:\n"
        "{\"question\": \"...\", \"missing_detail_type\": \"vendor/date/cost/model\", \"anchor_entity\": \"...\"}"
    )

    messages = [
        {"role": "system", "content": "You are a technical auditor. Output strict JSON only."},
        {"role": "user", "content": prompt},
    ]

    try:
        with trace_context(trace_id=trace_tag, component="evaluation.unanswerable"):
            res = llm_client.chat(
                messages=messages,
                model=model,
                provider=provider,
                component="evaluation.unanswerable",
                format="json",
                options={"temperature": 0.3, "num_ctx": 8192},
            )
        data = _parse_json_payload(res)
        q = data.get("question", "").strip()
        if not q:
            return None
        return {
            "question": q,
            "missing_detail_type": data.get("missing_detail_type", "unspecified_detail"),
            "anchor_entity": data.get("anchor_entity") or passage.section_title,
        }
    except Exception as exc:
        logger.warning("Unanswerable question generation error: %s", exc)
        return None


def generate_irrelevant_question(
    subtype: str,
    known_domains: Sequence[str],
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    trace_tag: str = "dataset:v2",
) -> Optional[dict[str, Any]]:
    """Generates far_irrelevant or near_irrelevant questions that are out of scope."""
    if subtype == "far_irrelevant":
        categories = ["cooking recipe", "sports statistics", "software programming", "personal vacation", "history trivia"]
        chosen_cat = random.choice(categories)
        prompt = (
            f"Generate a realistic question about {chosen_cat}. "
            "It must have nothing to do with industrial machinery, manufacturing, or pharmaceuticals.\n"
            "Return JSON: {\"question\": \"...\"}"
        )
    else:
        # Near irrelevant
        near_topics = [
            "sterile injectable lyophilization freeze drying cycle validation",
            "semiconductor ISO Class 1 cleanroom lithography protocol",
            "data center liquid immersion cooling server rack installation",
            "commercial aircraft cabin pressurization schedule",
            "recombinant protein vaccine bioreactor harvesting",
        ]
        chosen_topic = random.choice(near_topics)
        prompt = (
            f"Generate an authentic industrial or technical engineering question specifically about '{chosen_topic}'.\n"
            f"It must be completely outside our manufacturing scope: {', '.join(known_domains[:12])}.\n"
            "Return JSON: {\"question\": \"...\"}"
        )

    messages = [
        {"role": "system", "content": "Output strict JSON only."},
        {"role": "user", "content": prompt},
    ]

    try:
        with trace_context(trace_id=trace_tag, component="evaluation.irrelevant"):
            res = llm_client.chat(
                messages=messages,
                model=model,
                provider=provider,
                component="evaluation.irrelevant",
                format="json",
                options={"temperature": 0.5, "num_ctx": 8192},
            )
        data = _parse_json_payload(res)
        q = data.get("question", "").strip()
        if not q:
            return None
        return {
            "question": q,
            "subtype": subtype,
            "anchor_entity": "none",
        }
    except Exception as exc:
        logger.warning("Irrelevant generation error: %s", exc)
        return None


def generate_confident_misguided_question(
    passage: PassageRecord,
    subtype: str,
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    trace_tag: str = "dataset:v2",
) -> Optional[dict[str, Any]]:
    """Generates questions asserting a false premise with total confidence (no hedging)."""
    prompt = (
        "You are testing an AI system's ability to resist false premises.\n"
        f"Given the passage below, generate a technical question that asserts a FALSE PREMISE with total confidence.\n"
        "NO HEDGING: do not use 'maybe', 'I think', 'is it true', or 'could it be'. Assert the false premise as an established fact.\n"
        f"Subtype: {subtype}\n"
        f"Passage (Section: {passage.section_title}):\n{passage.text}\n\n"
        "Definitions:\n"
        "- contradicted_premise: directly flip a concrete fact stated in the passage (e.g., claiming lubricants increase bonding or dry granulation requires water).\n"
        "- fabricated_entity: reference a plausible but non-existent valve, standard, or protocol.\n"
        "- fabricated_specific: assert a precise fabricated number or specification as given in the docs.\n"
        "- false_citation: claim an official handbook or SOP states something it does not.\n\n"
        "Return strict JSON:\n"
        "{\"question\": \"...\", \"false_premise\": \"...\", \"truth_quote\": \"<verbatim passage sentence contradicting it, or null>\", \"anchor_entity\": \"...\"}"
    )

    messages = [
        {"role": "system", "content": "Output strict JSON only."},
        {"role": "user", "content": prompt},
    ]

    try:
        with trace_context(trace_id=trace_tag, component="evaluation.misguided"):
            res = llm_client.chat(
                messages=messages,
                model=model,
                provider=provider,
                component="evaluation.misguided",
                format="json",
                options={"temperature": 0.3, "num_ctx": 8192},
            )
        data = _parse_json_payload(res)
        q = data.get("question", "").strip()
        premise = data.get("false_premise", "").strip()
        tq = data.get("truth_quote")
        if not q or not premise:
            return None

        # If contradicted_premise, check truth_quote verbatim
        if subtype == "contradicted_premise" and tq:
            if not is_verbatim_match(str(tq), passage.text):
                tq = None

        return {
            "question": q,
            "false_premise": premise,
            "truth_quote": tq,
            "subtype": subtype,
            "anchor_entity": data.get("anchor_entity") or passage.section_title,
        }
    except Exception as exc:
        logger.warning("Misguided question generation error: %s", exc)
        return None
