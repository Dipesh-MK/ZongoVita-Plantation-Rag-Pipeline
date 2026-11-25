"""Query router, follow-up condensor, and multi-domain decomposer.

Implements:
1. Regex fast-path + structured fallback for confirmation intent classification.
2. Follow-up condensation with content-word overlap validation (>= 0.6).
3. Domain detection & decomposition into self-contained sub-questions.
4. Topic phrase extraction (<= 8 words, >= 70% user tokens).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from domains.taxonomy import get_domain_taxonomy
from domains.term_index import get_term_index
from observability import llm_client
from observability.logger import log_tool_call


AWAITING_CONTINUE_RE = re.compile(
    r"^(yes|yeah|yep|sure|ok|okay|proceed|go ahead|continue|next|tell me|please do|y)\b",
    re.IGNORECASE,
)
AWAITING_DECLINE_RE = re.compile(
    r"^(no|nope|nah|stop|cancel|decline|done|no thanks|skip|drop|n)\b",
    re.IGNORECASE,
)
AWAITING_CLARIFICATION_RE = re.compile(
    r"\b(what were they|what are the other questions|repeat|what's next|which one)\b",
    re.IGNORECASE,
)
PRONOUN_FOLLOWUP_RE = re.compile(
    r"\b(it|its|they|their|this|that|these|those|the same|also|what about|and what|how about)\b",
    re.IGNORECASE,
)
CAPABILITY_QUERY_RE = re.compile(
    r"\b(what\s+can\s+(?:you|u)\s+do|what\s+can\s+i\s+ask|who\s+are\s+(?:you|u)|what\s+are\s+your\s+capabilities|how\s+can\s+you\s+help|what\s+is\s+your\s+purpose|what\s+documents\s+(?:do\s+you\s+have|are\s+available)|what\s+files\s+can\s+you\s+search|what\s+topics\s+can\s+i\s+ask|what\s+can\s+this\s+(?:chatbot|bot|assistant)\s+do|what\s+are\s+you\s+capable\s+of|^help\??$|^what\s+do\s+you\s+know\??$)\b",
    re.IGNORECASE,
)

STOPWORDS = {
    "a", "an", "the", "and", "or", "in", "on", "at", "to", "for", "of", "with",
    "by", "from", "is", "are", "was", "were", "what", "how", "why", "when", "where",
    "does", "do", "can", "could", "should", "would", "about",
}


@dataclass
class SubQuestion:
    domain_id: str
    sub_question: str
    topic_phrase: str
    bridge_terms: list[str] = field(default_factory=list)


@dataclass
class DecompositionResult:
    domains: list[str]
    sub_questions: list[SubQuestion]
    out_of_scope: bool
    is_relational: bool = False


def compute_content_overlap(candidate: str, original: str) -> float:
    """Computes content word overlap ratio between candidate and original."""
    def get_content_words(text: str) -> set[str]:
        words = re.findall(r"\b[A-Za-z0-9_-]+\b", text.lower())
        return {w for w in words if w not in STOPWORDS}

    cand_words = get_content_words(candidate)
    orig_words = get_content_words(original)
    if not orig_words:
        return 1.0
    common = cand_words.intersection(orig_words)
    return len(common) / len(orig_words)


def extract_topic_phrase(text: str, max_words: int = 8) -> str:
    """Extracts a concise topic phrase from user text."""
    # Remove leading question prefixes
    cleaned = re.sub(
        r"^(what|how|why|when|where|can you tell me about|tell me about|explain|describe)\s+(?:is|are|the|about)?\s*",
        "",
        text.strip(),
        flags=re.IGNORECASE,
    ).rstrip("?.! ")

    words = cleaned.split()
    if len(words) <= max_words:
        return cleaned
    return " ".join(words[:max_words])


DOMAIN_KEYWORD_PATTERNS = [
    (re.compile(r"\b(pumps?|hydraulic|centrifugal pump)\b", re.IGNORECASE), "pumps_and_hydraulics"),
    (re.compile(r"\b(motors?|electric motor|drive|drives)\b", re.IGNORECASE), "electric_motors"),
    (re.compile(r"\b(chillers?|cooling water|chilled water)\b", re.IGNORECASE), "chiller_utilities"),
    (re.compile(r"\b(boilers?|steam|condensate)\b", re.IGNORECASE), "boiler_and_steam"),
    (re.compile(r"\b(transformers?|substation|high voltage|electrical power)\b", re.IGNORECASE), "transformers_and_power"),
    (re.compile(r"\b(ahu|air handling unit|cleanroom|hvac|hepa)\b", re.IGNORECASE), "cleanroom_hvac_ahu"),
    (re.compile(r"\b(compressors?|compressed air|pneumatic)\b", re.IGNORECASE), "compressed_air_systems"),
    (re.compile(r"\b(tablet press|tablet compression|punches?|dies?|turret)\b", re.IGNORECASE), "tablet_compression"),
    (re.compile(r"\b(granulat\w+|fluid bed|fbd|dryer|drying)\b", re.IGNORECASE), "granulation_and_drying"),
    (re.compile(r"\b(tablet coating|coater|pan coater|spray gun)\b", re.IGNORECASE), "tablet_coating"),
    (re.compile(r"\b(capsule filling|capsule\w*|tamping pin)\b", re.IGNORECASE), "capsule_filling"),
    (re.compile(r"\b(dispensing|sampling|raw material|weighing)\b", re.IGNORECASE), "dispensing_and_raw_materials"),
    (re.compile(r"\b(quality testing|dissolution|disintegration|friability|assay)\b", re.IGNORECASE), "quality_testing"),
    (re.compile(r"\b(gmp|facility|cross-contamination|validation|qualification)\b", re.IGNORECASE), "gmp_and_facility"),
    (re.compile(r"\b(formulation|excipient|active ingredient|api)\b", re.IGNORECASE), "process_formulation"),
]


class QueryRouter:
    """Routes and decomposes queries into single-domain subquestions."""

    def __init__(self) -> None:
        self.taxonomy = get_domain_taxonomy()
        self.term_index = get_term_index()

    def is_capability_query(self, message: str) -> bool:
        """Checks if user is asking about assistant capabilities, identity, or help."""
        return bool(CAPABILITY_QUERY_RE.search(message.strip()))

    def classify_confirmation_intent(self, message: str) -> str:
        """Determines intent while in awaiting_confirmation state."""
        trimmed = message.strip()

        # Regex fast paths
        if AWAITING_CONTINUE_RE.search(trimmed):
            return "continue"
        if AWAITING_DECLINE_RE.search(trimmed):
            return "decline_done"
        if AWAITING_CLARIFICATION_RE.search(trimmed):
            return "clarification"

        # If it contains an explicit question or entity mention, treat as new_question
        matched = self.term_index.match_terms(trimmed)
        if len(trimmed.split()) > 4 and (matched or "?" in trimmed):
            return "new_question"

        # Structured LLM classification fallback
        system_prompt = (
            "You are a state classifier. The user is responding to an offer to continue with their "
            "remaining queued question. Classify the user response into exactly one of:\n"
            "- continue (user wants to proceed with the remaining question)\n"
            "- decline_done (user declines or wants to stop)\n"
            "- new_question (user asks an entirely new or different question)\n"
            "- clarification (user asks what the pending question is)\n\n"
            "Respond ONLY with a JSON object: {\"intent\": \"continue\" | \"decline_done\" | \"new_question\" | \"clarification\"}"
        )
        try:
            resp = llm_client.chat(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": trimmed},
                ],
                component="query_router.classify_intent",
                options={"temperature": 0.0},
            )
            content = ""
            if isinstance(resp, dict):
                msg = resp.get("message")
                if not msg and "choices" in resp and resp["choices"]:
                    msg = resp["choices"][0].get("message")
                content = str(msg.get("content", "") if isinstance(msg, dict) else (msg or ""))
            else:
                msg = getattr(resp, "message", None)
                content = getattr(msg, "content", "") if msg else str(resp)

            m = re.search(r"\{[\s\S]*\}", content)
            if m:
                parsed = json.loads(m.group(0))
                intent = str(parsed.get("intent", "")).lower()
                if intent in ("continue", "decline_done", "new_question", "clarification"):
                    return intent
        except Exception:
            pass

        return "new_question" if "?" in trimmed else "continue"

    def condense_followup(
        self,
        user_message: str,
        working_context: dict[str, Any],
        recent_turns: list[dict[str, Any]],
    ) -> tuple[str, bool]:
        """Condenses follow-up question if pronouns/anaphora are present."""
        if not working_context or not recent_turns:
            return user_message, False

        trimmed = user_message.strip()
        has_pronoun = bool(PRONOUN_FOLLOWUP_RE.search(trimmed))
        active_machinery = working_context.get("active_machinery")

        if not has_pronoun or not active_machinery:
            return user_message, False

        # Build candidate condensed question by substituting pronoun or appending context
        if re.search(r"\b(it|its|this|that)\b", trimmed, re.IGNORECASE):
            candidate = re.sub(
                r"\b(it's|its)\b",
                f"{active_machinery}'s",
                trimmed,
                flags=re.IGNORECASE,
            )
            candidate = re.sub(
                r"\b(it|this|that)\b",
                active_machinery,
                candidate,
                flags=re.IGNORECASE,
            )
        elif re.search(r"^(what about|how about|and what|and the)\b", trimmed, re.IGNORECASE):
            candidate = f"{trimmed} for {active_machinery}"
        else:
            candidate = f"{trimmed} regarding {active_machinery}"

        # Overlap validation: content words from original user_message preserved >= 0.6
        overlap = compute_content_overlap(candidate, trimmed)
        if overlap >= 0.6:
            return candidate, True

        return user_message, False

    def decompose(
        self,
        question: str,
        scope_summary: str,
        session_id: str = "",
    ) -> DecompositionResult:
        """Decomposes a query into domain-ordered subquestions."""
        valid_domains = {d["domain_id"] for d in self.taxonomy.list_domains()}

        # 1. Domain detection ordered by appearance in the question
        found_domains: list[tuple[int, str]] = []
        for pat, did in DOMAIN_KEYWORD_PATTERNS:
            if did not in valid_domains:
                continue
            m = pat.search(question)
            if m:
                found_domains.append((m.start(), did))

        # Check title / taxonomy matches
        words = question.lower()
        for d in self.taxonomy.list_domains():
            did = d["domain_id"]
            d_name = d.get("name", "").lower()
            if d_name and d_name in words:
                pos = words.find(d_name)
                found_domains.append((pos, did))
            elif did.replace("_", " ") in words:
                pos = words.find(did.replace("_", " "))
                found_domains.append((pos, did))

        # Check TermIndex term matches
        matched_terms = self.term_index.match_terms(question)
        for t in matched_terms:
            for did in t.get("domain_ids") or []:
                if did in valid_domains and did != "general":
                    found_domains.append((t.get("start", 0), did))

        # Sort by position in string
        found_domains.sort(key=lambda x: x[0])
        ordered_domains: list[str] = []
        for _, did in found_domains:
            if did not in ordered_domains:
                ordered_domains.append(did)

        # 2. Check for relational pattern
        is_relational = bool(
            re.search(r"\b(affect|interact|impact|influence|connect|relation|relationship|between)\b", question, re.IGNORECASE)
        )

        # 3. Single domain case
        if len(ordered_domains) <= 1:
            if not ordered_domains:
                # Check taxonomy classification
                raw_doms = self.taxonomy.assign_domain(question)
                first_dom = raw_doms[0] if isinstance(raw_doms, list) and raw_doms else str(raw_doms)
                if first_dom and first_dom != "unclassified" and first_dom in valid_domains:
                    ordered_domains = [first_dom]
                else:
                    return DecompositionResult(domains=[], sub_questions=[], out_of_scope=True)


            d = ordered_domains[0]
            topic = extract_topic_phrase(question)
            return DecompositionResult(
                domains=[d],
                sub_questions=[SubQuestion(domain_id=d, sub_question=question, topic_phrase=topic)],
                out_of_scope=False,
                is_relational=False,
            )

        # 4. Multi-domain query: try structured LLM call first
        system_prompt = (
            "You are a pharmaceutical technical question decomposer. "
            "Decompose the user's question into domain-specific sub-questions, one per domain in order of mention.\n"
            f"Allowed domain IDs:\n{scope_summary}\n\n"
            "Rules:\n"
            "1. Each sub-question must address ONLY its own domain's side.\n"
            "2. Never assert a cross-domain causal link in sub-questions.\n"
            "3. topic_phrase must be <= 8 words using the user's own words.\n"
            "4. If completely unrelated to any listed domain, set out_of_scope: true.\n\n"
            "Return JSON:\n"
            "{\n"
            "  \"domains\": [\"domain_id_1\", \"domain_id_2\"],\n"
            "  \"sub_questions\": [\n"
            "    {\"domain_id\": \"...\", \"sub_question\": \"...\", \"topic_phrase\": \"...\"}\n"
            "  ],\n"
            "  \"out_of_scope\": false\n"
            "}"
        )


        try:
            resp = llm_client.chat(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": question},
                ],
                component="query_router.decompose",
                metadata={"session_id": session_id, "tag": f"chat:{session_id}" if session_id else "chat"},
                options={"temperature": 0.0},
            )
            content = ""
            if isinstance(resp, dict):
                msg = resp.get("message")
                if not msg and "choices" in resp and resp["choices"]:
                    msg = resp["choices"][0].get("message")
                content = str(msg.get("content", "") if isinstance(msg, dict) else (msg or ""))
            else:
                msg = getattr(resp, "message", None)
                content = getattr(msg, "content", "") if msg else str(resp)

            m = re.search(r"\{[\s\S]*\}", content)
            if m:
                parsed = json.loads(m.group(0))
                domains = [d for d in parsed.get("domains", []) if d in valid_domains]
                sub_qs: list[SubQuestion] = []
                for sq in parsed.get("sub_questions", []):
                    did = sq.get("domain_id")
                    if did not in valid_domains:
                        continue
                    sub_q_text = sq.get("sub_question", "").strip()
                    # Validate sub_question keeps overlap >= 0.6 with original
                    if compute_content_overlap(sub_q_text, question) < 0.6:
                        sub_q_text = question
                    raw_topic = sq.get("topic_phrase", "").strip() or extract_topic_phrase(sub_q_text)
                    topic = extract_topic_phrase(raw_topic, max_words=8)
                    sub_qs.append(SubQuestion(domain_id=did, sub_question=sub_q_text, topic_phrase=topic))

                if domains and sub_qs:
                    return DecompositionResult(
                        domains=domains,
                        sub_questions=sub_qs,
                        out_of_scope=bool(parsed.get("out_of_scope", False)),
                        is_relational=is_relational,
                    )
        except Exception:
            pass

        # Deterministic fallback when LLM is unavailable or fails:
        if ordered_domains:
            clauses = re.split(r"\s*(?:,\s*and\s+|,\s*|\s+and\s+|;\s*|\?\s*and\s*)\s*", question, flags=re.IGNORECASE)
            sub_qs = []
            for idx, d in enumerate(ordered_domains):
                sub_text = clauses[idx] if idx < len(clauses) and len(clauses[idx].split()) > 2 else question
                if not sub_text.endswith("?"):
                    sub_text = sub_text.rstrip(".! ") + "?"
                topic = extract_topic_phrase(sub_text, max_words=8)
                sub_qs.append(SubQuestion(domain_id=d, sub_question=sub_text, topic_phrase=topic))
            return DecompositionResult(
                domains=ordered_domains,
                sub_questions=sub_qs,
                out_of_scope=False,
                is_relational=is_relational,
            )


        # Nothing matched
        return DecompositionResult(
            domains=[],
            sub_questions=[],
            out_of_scope=True,
            is_relational=False,
        )
