"""Relevance evaluation for discovered pages.

Combines keyword matching with semantic embedding similarity to technical domain terms.
"""

from __future__ import annotations

import logging
import math
import re
from typing import List, Optional, Tuple

logger = logging.getLogger("webingest.relevance")


class RelevanceScorer:
    """Evaluates candidate page relevance against keywords and domain vocabulary."""

    def __init__(self, embedder: Optional[Any] = None) -> None:
        self.embedder = embedder

    def compute_keyword_score(
        self,
        text: str,
        keywords: List[str],
        domain_terms: Optional[List[str]] = None,
    ) -> float:
        """Calculates normalized keyword match density with title/heading weighting."""
        all_targets = [k.strip().lower() for k in (keywords or []) if k.strip()]
        if domain_terms:
            all_targets.extend([t.strip().lower() for t in domain_terms if t.strip()])

        if not all_targets:
            return 1.0  # If no keywords or domain terms specified, neutral relevance

        norm_text = text.lower()
        matched_count = 0
        for kw in set(all_targets):
            # Check exact match or root match for common plurals/suffixes
            root = re.sub(r"(?:es|s|ing|ed)$", "", kw)
            pattern = rf"\b{re.escape(kw)}\b" if len(root) < 3 else rf"\b{re.escape(root)}[a-z]*\b"
            if re.search(pattern, norm_text):
                matched_count += 1

        if matched_count == 0:
            return 0.0

        # Saturating curve: 1 match gives ~0.33, 3 matches give ~0.70, 5+ matches approach 1.0
        return min(1.0, 1.0 - math.exp(-0.4 * matched_count))

    def compute_embedding_similarity(
        self,
        candidate_text: str,
        query_text: str,
    ) -> Optional[float]:
        """Calculates cosine similarity using retrieval.embedder if available."""
        if not self.embedder or not candidate_text.strip() or not query_text.strip():
            return None

        try:
            import numpy as np

            q_vec = self.embedder.encode_query(query_text)
            c_vec = self.embedder.encode_query(candidate_text)

            norm_q = np.linalg.norm(q_vec)
            norm_c = np.linalg.norm(c_vec)
            if norm_q > 0 and norm_c > 0:
                sim = float(np.dot(q_vec, c_vec) / (norm_q * norm_c))
                return max(0.0, min(1.0, sim))
        except Exception as e:
            logger.debug("Embedding similarity computation bypassed: %s", e)

        return None

    def score(
        self,
        title: str,
        headings: List[str],
        meta_description: str,
        keywords: List[str],
        domain_terms: Optional[List[str]] = None,
        min_score: float = 0.0,
    ) -> Tuple[float, bool]:
        """Calculates overall relevance score and whether it clears min_score."""
        weighted_text = (
            f"{title} {title}\n"
            f"{' '.join(headings)}\n"
            f"{meta_description}"
        )

        kw_score = self.compute_keyword_score(
            weighted_text, keywords=keywords, domain_terms=domain_terms
        )

        # Build query text for embedding check
        query_tokens = list(keywords or [])
        if domain_terms:
            query_tokens.extend(domain_terms[:10])
        query_text = " ".join(query_tokens)

        emb_sim = self.compute_embedding_similarity(weighted_text, query_text)

        if emb_sim is not None:
            final_score = round(0.5 * kw_score + 0.5 * emb_sim, 4)
        else:
            final_score = round(kw_score, 4)

        is_relevant = final_score >= min_score
        return final_score, is_relevant
