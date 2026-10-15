"""Deterministic premise guard for extracting and verifying specific mentions.

No LLM calls. Extracts alphanumeric codes, number+unit, capitalized multi-word phrases,
and quoted phrases from the user question, and checks if they exist in TermIndex,
glossary, graph aliases, or chunk texts.
"""

from __future__ import annotations

import re
from typing import Optional, Sequence

from domains.term_index import get_term_index


# Regex patterns for specific-looking mentions
ALPHANUMERIC_CODE_RE = re.compile(
    r"\b(?=[A-Za-z0-9\-_]*[0-9])(?=[A-Za-z0-9\-_]*[A-Za-z])[A-Za-z0-9\-_]{3,20}\b"
)
NUMBER_UNIT_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:rpm|bar|psi|kpa|mpa|kw|mw|volts?|v|amps?|a|hz|khz|mhz|°c|celsius|°f|fahrenheit|mm|cm|meters?|m|kg|g|mg|ml|liters?|l|cfm|m3/h|tons?)\b",
    re.IGNORECASE,
)
QUOTED_PHRASE_RE = re.compile(r"[\"']([^\"']{2,40})[\"']")
CAPITALIZED_PHRASE_RE = re.compile(r"(?<!^)(?<![.!?]\s)\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\b")

# Plain words/phrases to ignore (never flag plain lay terms)
COMMON_WORDS_TO_IGNORE = {
    "air handling unit",
    "tablet press",
    "fluid bed",
    "clean room",
    "pharmaceutical",
    "rotary press",
    "tablets",
    "capsules",
    "gmp",
    "ahu",
    "sop",
}


def extract_specific_mentions(text: str) -> list[str]:
    """Extracts specific-looking technical mentions from user question."""
    candidates: list[str] = []

    # 1. Quoted phrases
    for match in QUOTED_PHRASE_RE.finditer(text):
        cand = match.group(1).strip()
        if cand and cand.lower() not in COMMON_WORDS_TO_IGNORE:
            candidates.append(cand)

    # 2. Number + unit
    for match in NUMBER_UNIT_RE.finditer(text):
        candidates.append(match.group(0).strip())

    # 3. Alphanumeric codes
    for match in ALPHANUMERIC_CODE_RE.finditer(text):
        candidates.append(match.group(0).strip())

    # 4. Capitalized multi-word phrases not at sentence start
    for match in CAPITALIZED_PHRASE_RE.finditer(text):
        cand = match.group(1).strip()
        if cand.lower() not in COMMON_WORDS_TO_IGNORE:
            candidates.append(cand)

    # Deduplicate preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for c in candidates:
        norm = c.lower()
        if norm not in seen:
            seen.add(norm)
            unique.append(c)
    return unique


class PremiseGuard:
    """Checks whether specific-looking mentions exist in ingested corpus/terms."""

    def __init__(self) -> None:
        self.term_index = get_term_index()

    def check_mentions(
        self,
        question: str,
        active_chunk_texts: Optional[Sequence[str]] = None,
    ) -> list[str]:
        """Returns list of specific mentions NOT found in documents/memory."""
        mentions = extract_specific_mentions(question)
        if not mentions:
            return []

        unknown: list[str] = []
        for mention in mentions:
            # 1. TermIndex check
            if self.term_index.known(mention):
                continue

            # 2. Substring search in active chunks (if provided)
            found_in_chunks = False
            norm_mention = mention.lower()
            if active_chunk_texts:
                for chunk_text in active_chunk_texts:
                    if norm_mention in chunk_text.lower():
                        found_in_chunks = True
                        break
            if found_in_chunks:
                continue

            # 3. If not found anywhere, record as unknown
            unknown.append(mention)

        return unknown

    def format_premise_note(self, unknown_mentions: Sequence[str]) -> str:
        """Formats the prompt injection note required by rule 4."""
        if not unknown_mentions:
            return ""
        return f"NOT FOUND IN DOCUMENTS (checked by search): {', '.join(unknown_mentions)}"
