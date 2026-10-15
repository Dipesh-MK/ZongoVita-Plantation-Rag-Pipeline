"""Text normalization utilities for verbatim checks, fuzzy string comparison, and corpus cleaning."""

from __future__ import annotations

import re
import unicodedata
from typing import Sequence

# Regex matching all Unicode whitespace, hyphens, and dashes
_STRIP_CHARS_PATTERN = re.compile(r"[\s\-\u2010-\u2015\u2212\uFE58\uFE63\uFF0D_]+")
_PUNCT_PATTERN = re.compile(r"[^\w\s]")


def normalize_for_verbatim(text: str | None) -> str:
    """Normalizes text for verbatim quote matching and overlap checks.

    Lowercase, with ALL whitespace, hyphens, and dashes removed on both sides.
    This resolves corpus line-break hyphenation loss where spaces/hyphens disappeared
    (e.g., 'condenserwater' vs 'condenser water', 'heattransfer' vs 'heat transfer',
    'particlesize' vs 'particle size', 'Inprocess' vs 'In-process').
    """
    if not text:
        return ""
    # Normalize unicode forms (NFKD)
    normalized = unicodedata.normalize("NFKD", str(text)).lower()
    # Strip all whitespace, hyphens, dashes, and underscores
    return _STRIP_CHARS_PATTERN.sub("", normalized)


def is_verbatim_match(candidate_quote: str, source_text: str) -> bool:
    """Checks if candidate_quote appears verbatim within source_text in normalized form."""
    norm_quote = normalize_for_verbatim(candidate_quote)
    if not norm_quote:
        return False
    norm_source = normalize_for_verbatim(source_text)
    return norm_quote in norm_source


def extract_content_words(text: str) -> list[str]:
    """Extracts non-stopword alphanumeric content tokens in lowercase."""
    words = re.findall(r"\b[a-zA-Z0-9]{3,}\b", text.lower())
    common_stops = {
        "the", "and", "for", "with", "that", "this", "from", "are", "was",
        "were", "which", "into", "their", "have", "has", "had", "can", "could",
        "may", "must", "shall", "should", "will", "would", "about", "above",
        "under", "such", "than", "then", "per", "via", "used", "also"
    }
    return [w for w in words if w not in common_stops]


def calculate_content_word_overlap(text_a: str, text_b: str) -> float:
    """Calculates Jaccard overlap of content words between two texts."""
    words_a = set(extract_content_words(text_a))
    words_b = set(extract_content_words(text_b))
    if not words_a or not words_b:
        return 0.0
    intersection = words_a & words_b
    union = words_a | words_b
    return len(intersection) / len(union)


def find_n_gram_overlap(text_a: str, text_b: str, n: int = 6) -> set[tuple[str, ...]]:
    """Returns matching n-grams of words between two texts in lowercase."""
    tokens_a = re.findall(r"\b\w+\b", text_a.lower())
    tokens_b = re.findall(r"\b\w+\b", text_b.lower())
    if len(tokens_a) < n or len(tokens_b) < n:
        return set()

    ngrams_a = {tuple(tokens_a[i : i + n]) for i in range(len(tokens_a) - n + 1)}
    ngrams_b = {tuple(tokens_b[i : i + n]) for i in range(len(tokens_b) - n + 1)}
    return ngrams_a & ngrams_b


def normalized_edit_similarity(s1: str, s2: str) -> float:
    """Calculates Levenshtein edit similarity (0.0 to 1.0) on normalized text."""
    n1 = normalize_for_verbatim(s1)
    n2 = normalize_for_verbatim(s2)
    if not n1 and not n2:
        return 1.0
    if not n1 or not n2:
        return 0.0
    if n1 == n2:
        return 1.0

    len1, len2 = len(n1), len(n2)
    if abs(len1 - len2) > max(len1, len2) * 0.8:
        return 0.0

    # Dynamic programming Levenshtein distance with 2 rows
    prev = list(range(len2 + 1))
    for i, c1 in enumerate(n1, 1):
        curr = [i] * (len2 + 1)
        for j, c2 in enumerate(n2, 1):
            cost = 0 if c1 == c2 else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr

    distance = prev[len2]
    max_len = max(len1, len2)
    return max(0.0, 1.0 - (distance / max_len))


def clean_passage_lines(text: str) -> str:
    """Cleans passage text by dropping stray 1-character lines and stripping whitespace.

    The equipment PDF text has stray single-character lines ('v', 'l', 'e', '2', 'd').
    """
    cleaned_lines = []
    for line in text.splitlines():
        stripped = line.strip()
        # Drop stray single-character lines
        if len(stripped) <= 1 and stripped != "":
            continue
        cleaned_lines.append(stripped)

    # Reassemble and collapse excess blank lines
    assembled = "\n".join(cleaned_lines)
    return re.sub(r"\n{3,}", "\n\n", assembled).strip()
