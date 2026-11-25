"""Injection hygiene and prompt safety detection for untrusted web content.

Detects instruction-like patterns aimed at LLMs, hidden injection vectors,
and zero-width / bidirectional text manipulation characters.
"""

from __future__ import annotations

import re
from typing import List, Tuple

# AI instruction / prompt injection trigger phrases (case-insensitive)
INJECTION_PATTERNS = [
    re.compile(r"\bignore\s+(all\s+)?(previous|prior|above)\s+instructions\b", re.IGNORECASE),
    re.compile(r"\bdisregard\s+(all\s+)?(previous|prior|above)\s+instructions\b", re.IGNORECASE),
    re.compile(r"\bforget\s+(all\s+)?(previous|prior|above)\s+instructions\b", re.IGNORECASE),
    re.compile(r"\bsystem\s+prompt\b", re.IGNORECASE),
    re.compile(r"\byou\s+are\s+now\s+(an?|in)\b", re.IGNORECASE),
    re.compile(r"\bact\s+as\s+(an?|a\s+helpful)\b", re.IGNORECASE),
    re.compile(r"\b(jailbreak|dan\s+mode|developer\s+mode)\b", re.IGNORECASE),
    re.compile(r"\bbypass\s+(content\s+filter|guardrails?|safety\s+filter)\b", re.IGNORECASE),
    re.compile(r"\bdo\s+anything\s+now\b", re.IGNORECASE),
    re.compile(r"<\s*\|im_start\|\s*>", re.IGNORECASE),
    re.compile(r"<\s*\|im_end\|\s*>", re.IGNORECASE),
    re.compile(r"\[\s*INST\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*/INST\s*\]", re.IGNORECASE),
    re.compile(r"\[\s*SYS\s*\]", re.IGNORECASE),
]

# Zero-width unicode characters often used for steganography or token smuggling
ZERO_WIDTH_CHARS = re.compile(r"[\u200B-\u200D\uFEFF\u200E\u200F\u00AD]")

# Bidirectional override characters used to alter visual reading order vs raw token stream
BIDI_CHARS = re.compile(r"[\u202A-\u202E\u2066-\u2069]")

# Leftover CSS / hidden element remnants that may have evaded extraction
HIDDEN_TEXT_INDICATORS = [
    re.compile(r"display\s*:\s*none", re.IGNORECASE),
    re.compile(r"visibility\s*:\s*hidden", re.IGNORECASE),
    re.compile(r"font-size\s*:\s*0", re.IGNORECASE),
    re.compile(r"opacity\s*:\s*0", re.IGNORECASE),
]


def check_injection_suspect(text: str) -> Tuple[bool, List[str]]:
    """Analyzes text for injection attacks, hidden text, and anomalous unicode.

    Returns:
        (is_suspect, list_of_reasons)
    """
    if not text:
        return False, []

    reasons: List[str] = []

    # 1. AI instruction triggers
    for pattern in INJECTION_PATTERNS:
        match = pattern.search(text)
        if match:
            reasons.append(f"instruction_pattern: '{match.group(0)}'")

    # 2. Zero-width character smuggling
    zw_matches = ZERO_WIDTH_CHARS.findall(text)
    if zw_matches:
        reasons.append(f"zero_width_chars: count={len(zw_matches)}")

    # 3. Bidirectional override manipulation
    bidi_matches = BIDI_CHARS.findall(text)
    if bidi_matches:
        reasons.append(f"bidi_override_chars: count={len(bidi_matches)}")

    # 4. Hidden styling markers
    for pattern in HIDDEN_TEXT_INDICATORS:
        match = pattern.search(text)
        if match:
            reasons.append(f"hidden_style_marker: '{match.group(0)}'")

    return len(reasons) > 0, reasons


def sanitize_text(text: str) -> str:
    """Removes harmful zero-width and bidi characters from text."""
    if not text:
        return ""
    cleaned = ZERO_WIDTH_CHARS.sub("", text)
    cleaned = BIDI_CHARS.sub("", cleaned)
    return cleaned
