"""Vector retrieval with score thresholding, neighbor expansion, and observability logging."""

from __future__ import annotations

import os
import time
from typing import Any, Optional, Sequence

from observability.logger import log_retrieval
from retrieval.embedder import Embedder, get_embedder
from retrieval.vector_store import VectorStore

# Default minimum cosine similarity threshold for multilingual-e5-large
DEFAULT_MIN_SCORE = float(os.environ.get("MIN_RETRIEVAL_SCORE", "0.805"))


def get_default_min_score() -> float:
    return float(os.environ.get("MIN_RETRIEVAL_SCORE", str(DEFAULT_MIN_SCORE)))


def retrieve(
    query: str,
    k: int = 8,
    domain_ids: Optional[Sequence[str]] = None,
    doc_ids: Optional[Sequence[str]] = None,
    min_score: Optional[float] = None,
    expand_neighbors: bool = False,
    *,
    vector_store: Optional[VectorStore] = None,
    embedder: Optional[Embedder] = None,
) -> list[dict[str, Any]]:
    """Retrieves top-k chunks for `query`, drops hits below `min_score`, and logs via `log_retrieval()`.

    Returns:
        List of hit dicts ordered by descending score, each containing chunk payload fields + `score`.
    """
    start = time.perf_counter()
    threshold = get_default_min_score() if min_score is None else float(min_score)
    store = vector_store or VectorStore()
    emb = embedder or get_embedder()

    filters_logged = {
        "k": k,
        "domain_ids": list(domain_ids) if domain_ids else None,
        "doc_ids": list(doc_ids) if doc_ids else None,
        "min_score": threshold,
        "expand_neighbors": expand_neighbors,
        "status": "active",
        "exclude_verification_status": "rejected",
    }

    try:
        query_vec = emb.encode_query(query)
        raw_hits = store.search(
            query_vector=query_vec,
            k=k,
            domain_ids=domain_ids,
            doc_ids=doc_ids,
        )

        top_raw_score = raw_hits[0]["score"] if raw_hits else None
        filtered_hits = [h for h in raw_hits if h["score"] >= threshold]

        if expand_neighbors and filtered_hits:
            for hit in filtered_hits:
                neighbor_texts: list[str] = []
                prev_id = hit.get("prev_chunk_id")
                next_id = hit.get("next_chunk_id")
                prev_chunk = store.get_chunk_by_id(prev_id) if prev_id else None
                next_chunk = store.get_chunk_by_id(next_id) if next_id else None

                if (
                    prev_chunk
                    and prev_chunk.get("status") == "active"
                    and prev_chunk.get("verification_status") != "rejected"
                ):
                    neighbor_texts.append(prev_chunk.get("content", ""))
                neighbor_texts.append(hit.get("content", ""))
                if (
                    next_chunk
                    and next_chunk.get("status") == "active"
                    and next_chunk.get("verification_status") != "rejected"
                ):
                    neighbor_texts.append(next_chunk.get("content", ""))

                hit["expanded_content"] = "\n\n".join(
                    t for t in neighbor_texts if t
                )

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        returned_ids = [h["chunk_id"] for h in filtered_hits]
        returned_scores = [round(float(h["score"]), 4) for h in filtered_hits]

        log_retrieval(
            query=query,
            filters=filters_logged,
            returned_chunk_ids=returned_ids,
            scores=returned_scores,
            component="retrieval.retriever",
            latency_ms=elapsed_ms,
            status="ok",
            metadata={
                "raw_hit_count": len(raw_hits),
                "filtered_hit_count": len(filtered_hits),
                "top_raw_score": round(float(top_raw_score), 4)
                if top_raw_score is not None
                else None,
            },
        )
        return filtered_hits

    except Exception as exc:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        log_retrieval(
            query=query,
            filters=filters_logged,
            returned_chunk_ids=[],
            scores=[],
            component="retrieval.retriever",
            latency_ms=elapsed_ms,
            status="error",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
