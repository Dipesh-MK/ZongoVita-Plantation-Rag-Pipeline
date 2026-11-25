"""Risk flag computation for web content and staged review items.

Flags:
- low_text: main extracted content is under 100 words
- many_removed_blocks: more than 30% of blocks were removed by boilerplate detector
- has_tables: document contains tabular data
- ocr_low_conf: OCR confidence < 0.8 in any region/chunk
- injection_suspect: prompt injection patterns or zero-width/bidi manipulation detected
- doc_status_not_current: document status is draft, archived, withdrawn, superseded, or unknown
- low_relevance: discovery / candidate relevance score < 0.35
- new_domain_proposed: domain is unclassified or not in recognized taxonomy
- date_missing: last-updated or effective date could not be found
- large_page: content exceeds 2500 tokens or produces more than 15 chunks
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence
from storage.models import Chunk
from webingest.extractor import ExtractedPage


def compute_risk_flags(
    page: Optional[ExtractedPage] = None,
    chunks: Optional[Sequence[Chunk]] = None,
    raw_blocks_count: int = 0,
    filtered_blocks_count: int = 0,
    relevance_score: float = 1.0,
    known_domains: Optional[Sequence[str]] = None,
) -> List[str]:
    """Calculates all 10 risk flags for a page and its chunks."""
    flags: List[str] = []

    # 1. low_text
    text = page.markdown_content if page else ""
    word_count = len(text.split())
    if word_count < 100:
        flags.append("low_text")

    # 2. many_removed_blocks
    if raw_blocks_count > 0:
        removed = raw_blocks_count - filtered_blocks_count
        ratio = removed / raw_blocks_count
        if ratio > 0.3:
            flags.append("many_removed_blocks")

    # 3. has_tables
    has_tbls = bool(page and len(page.tables) > 0)
    if not has_tbls and chunks:
        has_tbls = any(c.block_type == "table" for c in chunks)
    if has_tbls:
        flags.append("has_tables")

    # 4. ocr_low_conf
    if chunks:
        for c in chunks:
            if c.ocr_confidence is not None and c.ocr_confidence < 0.8:
                flags.append("ocr_low_conf")
                break

    # 5. injection_suspect
    if (page and page.injection_suspect) or (chunks and any(c.injection_suspect for c in chunks)):
        flags.append("injection_suspect")

    # 6. doc_status_not_current
    doc_status = (page.doc_status if page else "current").lower()
    if doc_status != "current":
        flags.append("doc_status_not_current")

    # 7. low_relevance
    if relevance_score < 0.35:
        flags.append("low_relevance")

    # 8. new_domain_proposed
    assigned_domains = set()
    if chunks:
        for c in chunks:
            if c.domain_ids:
                assigned_domains.update(c.domain_ids)
    if not assigned_domains or "unclassified" in assigned_domains:
        flags.append("new_domain_proposed")
    elif known_domains:
        known_set = set(known_domains)
        if any(d not in known_set for d in assigned_domains):
            flags.append("new_domain_proposed")

    # 9. date_missing
    if page and not page.last_updated:
        flags.append("date_missing")

    # 10. large_page
    total_chunks = len(chunks) if chunks else 0
    token_est = int(word_count * 1.15)
    if token_est > 2500 or total_chunks > 15:
        flags.append("large_page")

    return flags
