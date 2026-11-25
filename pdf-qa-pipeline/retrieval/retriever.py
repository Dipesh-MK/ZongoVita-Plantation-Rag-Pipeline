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


def format_citation(chunk: Any) -> str:
    """Formats chunk attribution according to Section E.

    Title, clickable URL (+ #anchor), retrieved date and doc_status badge.
    """
    if hasattr(chunk, "get"):
        c_dict = chunk
    elif hasattr(chunk, "model_dump"):
        c_dict = chunk.model_dump()
    else:
        c_dict = vars(chunk)

    title = c_dict.get("page_title") or c_dict.get("doc_title") or c_dict.get("section_title") or "Document"
    url = c_dict.get("canonical_url") or c_dict.get("source_url") or c_dict.get("source_id") or ""
    anchor = c_dict.get("heading_anchor") or ""
    link = f"{url}#{anchor}" if anchor and url else url
    retrieved_at = c_dict.get("retrieved_at") or c_dict.get("uploaded_at") or ""
    doc_status = c_dict.get("doc_status") or "current"
    kb_type = c_dict.get("kb_type") or c_dict.get("source_type") or ("web" if str(url).startswith("http") else "pdf")

    date_str = f" ({str(retrieved_at)[:10]})" if retrieved_at else ""
    badge = f" [{doc_status.upper()}]" if doc_status != "current" else ""
    type_badge = " [WEB REGULATION]" if kb_type == "web" else " [PDF MANUAL]"

    if link.startswith(("http://", "https://")):
        return f"[{title}]({link}){date_str}{type_badge}{badge}"
    return f"**{title}**{date_str}{type_badge}{badge}"


def retrieve(
    query: str,
    k: int = 8,
    domain_ids: Optional[Sequence[str]] = None,
    doc_ids: Optional[Sequence[str]] = None,
    min_score: Optional[float] = None,
    expand_neighbors: bool = False,
    user_roles: Optional[Sequence[str]] = None,
    include_web_rules: bool = True,
    *,
    vector_store: Optional[VectorStore] = None,
    embedder: Optional[Embedder] = None,
) -> list[dict[str, Any]]:
    """Retrieves top-k chunks for `query` enforcing regulatory web rules precedence.

    Searches web_rules_knowledge_base first (highest precedence for FDA regulations),
    followed by the PDF knowledge base.
    """
    start = time.perf_counter()
    threshold = get_default_min_score() if min_score is None else float(min_score)
    pdf_store = vector_store or VectorStore(collection_name="pdf_chunks")
    web_store = VectorStore(collection_name="web_rules_knowledge_base") if include_web_rules else None
    emb = embedder or get_embedder()

    filters_logged = {
        "k": k,
        "domain_ids": list(domain_ids) if domain_ids else None,
        "doc_ids": list(doc_ids) if doc_ids else None,
        "user_roles": list(user_roles) if user_roles else None,
        "min_score": threshold,
        "expand_neighbors": expand_neighbors,
        "status": "active",
        "exclude_verification_status": "rejected",
    }

    try:
        query_vec = emb.encode_query(query)

        # 1. Search Web Rules KB if enabled (precedence tier)
        web_hits = []
        if web_store:
            try:
                raw_web = web_store.search(
                    query_vector=query_vec,
                    k=min(k, 5),
                    user_roles=user_roles,
                )
                for h in raw_web:
                    if h.get("score", 0) >= (threshold - 0.05):  # Slight boost to authoritative rules
                        h["kb_type"] = "web"
                        h["is_authoritative_rule"] = True
                        web_hits.append(h)
            except Exception as e:
                pass  # Collection may be empty initially

        # 2. Search PDF KB
        raw_hits = pdf_store.search(
            query_vector=query_vec,
            k=k,
            domain_ids=domain_ids,
            doc_ids=doc_ids,
            user_roles=user_roles,
        )

        for h in raw_hits:
            h["kb_type"] = "pdf"
            h["is_authoritative_rule"] = False

        filtered_pdf = [h for h in raw_hits if h["score"] >= threshold]

        # 3. Combine with Regulatory Precedence: Web rules take priority
        combined_hits = list(web_hits)
        for h in filtered_pdf:
            if h["chunk_id"] not in [w["chunk_id"] for w in combined_hits]:
                combined_hits.append(h)
                if len(combined_hits) >= k:
                    break

        filtered_hits = combined_hits[:k]

        if expand_neighbors and filtered_hits:
            for hit in filtered_hits:
                store_to_use = web_store if hit.get("kb_type") == "web" and web_store else pdf_store
                neighbor_texts: list[str] = []
                prev_id = hit.get("prev_chunk_id")
                next_id = hit.get("next_chunk_id")
                prev_chunk = store_to_use.get_chunk_by_id(prev_id) if prev_id else None
                next_chunk = store_to_use.get_chunk_by_id(next_id) if next_id else None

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
        return [Hit(h) for h in filtered_hits]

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


class Hit(dict):
    """Dictionary supporting attribute-style dot access for retrieved chunks."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


class DualKnowledgeRetriever:
    """Class wrapper for dual knowledge-base retrieval with regulatory precedence."""

    def __init__(
        self,
        web_store: Optional[VectorStore] = None,
        pdf_store: Optional[VectorStore] = None,
        embedder: Optional[Embedder] = None,
    ) -> None:
        self.web_store = web_store or VectorStore(collection_name="web_rules_knowledge_base")
        self.pdf_store = pdf_store or VectorStore(collection_name="pdf_chunks")
        self.embedder = embedder or get_embedder()

    def retrieve(
        self,
        query: str,
        top_k: int = 5,
        min_score: float = 0.0,
    ) -> list[Hit]:
        query_vec = self.embedder.encode_query(query)
        web_hits: list[Hit] = []
        try:
            raw_web = self.web_store.search(
                query_vector=query_vec,
                k=top_k,
            )
            for h in raw_web:
                if h.get("score", 0) >= min_score:
                    h["kb_type"] = "web"
                    h["source_type"] = "web"
                    h["is_authoritative_rule"] = True
                    web_hits.append(Hit(h))
        except Exception:
            pass

        pdf_hits: list[Hit] = []
        try:
            raw_pdf = self.pdf_store.search(
                query_vector=query_vec,
                k=top_k,
            )
            for h in raw_pdf:
                if h.get("score", 0) >= min_score:
                    h["kb_type"] = "pdf"
                    h["source_type"] = "pdf"
                    h["is_authoritative_rule"] = False
                    pdf_hits.append(Hit(h))
        except Exception:
            pass

        combined = list(web_hits)
        existing_ids = {w.get("chunk_id") for w in web_hits}
        for p in pdf_hits:
            if p.get("chunk_id") not in existing_ids:
                combined.append(p)
                if len(combined) >= top_k:
                    break

        return combined
