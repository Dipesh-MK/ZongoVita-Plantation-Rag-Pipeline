"""Cross-Knowledge-Base Contradiction & Regulatory Precedence Conflict Detector.

Enforces Decision D4:
- Continuous scanning between the Web Rules Knowledge Base and PDF Knowledge Base.
- Detects regulatory discrepancies, updated thresholds, and outdated PDF statements.
- Creates exception items in the Admin Review Queue without halting automated sync.
- Flags conflicting PDF chunks with 'outdated_by_web_rule' and points to governing URL.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from observability.logger import log_data_change
from retrieval.vector_store import VectorStore
from review.db import ReviewDB
from review.models import ReviewItem
from storage.models import Chunk

logger = logging.getLogger("webingest.conflict_detector")

from datetime import datetime, timezone

REGULATORY_ASSERTION_KEYWORDS = re.compile(
    r"\b(must|shall|prohibited|forbidden|mandatory|required|threshold|limit|ppm|maximum|minimum|not\s+permitted|banned|contraindicated|revoked)\b",
    re.IGNORECASE,
)


def extract_numerical_thresholds(text: str) -> List[str]:
    """Finds key numbers associated with units (e.g. 50 ppm, 10 mg, 5%, 6 months, 500 CFM)."""
    matches = re.findall(
        r"\b\d+(?:\.\d+)?\s*(?:ppm|ppb|ppt|mg|ml|%|g|kg|psi|bar|celsius|°C|days|hours|months|weeks|years|minutes|seconds|cfm|mm|cm|m|dba|db|micrograms?|mcg|cfu(?:/[a-z0-9]+)?|changes|hz|nm|pa|khz|l/min|ms)\b",
        text,
        re.IGNORECASE,
    )
    return [m.lower() for m in matches]


class ConflictDetector:
    """Evaluates regulatory web rules against PDF knowledge base chunks."""

    def __init__(
        self,
        pdf_store: Optional[VectorStore] = None,
        web_store: Optional[VectorStore] = None,
        review_db: Optional[ReviewDB] = None,
    ) -> None:
        self.pdf_store = pdf_store or VectorStore(collection_name="pdf_chunks")
        self.web_store = web_store or VectorStore(collection_name="web_rules_knowledge_base")
        self.review_db = review_db or ReviewDB()

    def check_page_against_pdf_kb(
        self,
        web_url: str,
        web_title: str,
        web_chunks: List[Chunk],
    ) -> List[Dict[str, Any]]:
        """Scans web chunks against the PDF collection to detect contradictory guidance."""
        conflicts_found: List[Dict[str, Any]] = []

        for w_chunk in web_chunks:
            w_text = w_chunk.content or ""
            if not REGULATORY_ASSERTION_KEYWORDS.search(w_text):
                continue

            w_thresholds = extract_numerical_thresholds(w_text)

            # Search PDF store for top matching chunks on this topic
            try:
                hits = self.pdf_store.search(
                    query_text=w_text[:200],
                    k=4,
                )
            except Exception as e:
                logger.debug("PDF search skipped during conflict detection: %s", e)
                continue

            for hit in hits:
                pdf_content = hit.get("content", "")
                pdf_chunk_id = hit.get("chunk_id", "")
                pdf_doc_title = hit.get("doc_title", "Ingested PDF Document")
                score = hit.get("score", 0.0)

                # Skip completely unrelated documents (require high topical similarity)
                if score < 0.70:
                    continue

                # If both mention thresholds on the same topic but with differing values
                pdf_thresholds = extract_numerical_thresholds(pdf_content)
                w_units = {re.sub(r"[\d\.\s]+", "", t).strip().lower() for t in w_thresholds}
                pdf_units = {re.sub(r"[\d\.\s]+", "", t).strip().lower() for t in pdf_thresholds}
                shared_units = w_units.intersection(pdf_units)

                differing_thresholds = set(w_thresholds).symmetric_difference(set(pdf_thresholds))

                is_contradiction = False
                reason = ""

                if shared_units and differing_thresholds:
                    is_contradiction = True
                    reason = (
                        f"Threshold divergence on {web_url}: Web rule specifies {w_thresholds}, "
                        f"whereas PDF chunk '{pdf_chunk_id}' specifies {pdf_thresholds}."
                    )
                else:
                    has_web_ban = bool(re.search(r"\b(prohibited|banned|forbidden|not\s+permitted|shall\s+not|contraindicated)\b", w_text, re.I))
                    has_pdf_allow = bool(re.search(r"\b(permitted|allowed|acceptable|authorized|recommended|may\s+use)\b", pdf_content, re.I))
                    if has_web_ban and has_pdf_allow:
                        is_contradiction = True
                        reason = f"Prohibition or restriction added on {web_url} directly contradicts permitted usage in PDF chunk '{pdf_chunk_id}'."

                if is_contradiction:
                    conflict_record = {
                        "web_url": web_url,
                        "web_title": web_title,
                        "web_chunk_id": w_chunk.chunk_id,
                        "pdf_chunk_id": pdf_chunk_id,
                        "pdf_doc_title": pdf_doc_title,
                        "reason": reason,
                        "summary": reason,
                        "web_rule_excerpt": w_text[:300],
                        "pdf_chunk_excerpt": pdf_content[:300],
                    }
                    conflicts_found.append(conflict_record)

                    # Stage exception item in Review Queue with actual staged chunk
                    try:
                        item_id = f"conflict_{pdf_chunk_id}_{w_chunk.chunk_id[:8]}"
                        self.review_db.save_item(
                            ReviewItem(
                                item_id=item_id,
                                kind="contradiction_conflict",
                                source_id=web_url,
                                url_or_page=pdf_doc_title,
                                version=1,
                                status="pending",
                                flags=["regulatory_conflict", "outdated_by_web_rule"],
                                created_at=datetime.now(timezone.utc),
                                page_title=f"Conflict: {web_title}",
                                diff_summary=reason,
                                raw_content_preview=f"PDF CHUNK:\n{pdf_content}\n\nWEB RULE:\n{w_text}",
                                cleaned_markdown=w_text,
                            ),
                            chunks=[w_chunk],
                        )
                        log_data_change(
                            entity_type="regulatory_conflict",
                            entity_id=item_id,
                            action="conflict_flagged",
                            actor="conflict_detector",
                            details={"pdf_chunk_id": pdf_chunk_id, "web_url": web_url},
                        )
                    except Exception as exc:
                        logger.warning("Failed to record conflict item: %s", exc)

        return conflicts_found
