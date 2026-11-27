"""Grounded retrieval service with Machinery Guard, Answerability Gate, Graph Context, and RRF Fusion.

Rules implemented:
  2.1 Minimal e5 embeddings with 'passage: ' and 'query: ' prefixes, status=active, verification_status != rejected.
  2.3 Merge: Base vector top-k decides the ANSWERABILITY GATE ONLY; graph cannot turn unanswerable into answerable.
      Second pass on question + expansion_terms, fused by RRF (k=60).
      Graph-only chunks must reach graph.min_cosine (0.78).
      k_total=6, at most 3 graph-only. Every chunk tagged source = 'vector' | 'expanded' | 'graph'.
  2.4 Machinery Guard:
      - question_machinery = question linked machinery UNION context carryover.
      - Hard-filter to chunks whose machinery intersects it or is empty/generic.
      - If nothing clears gate, relax to domain-only and flag machinery_filter_relaxed.
      - Ambiguity group check: if question matches ambiguity group and machinery is ambiguous, route to disambiguate.
"""

from __future__ import annotations

import logging
import math
import os
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Optional, Sequence

import numpy as np

from config.settings import (
    DEFAULT_K_TOTAL,
    DEFAULT_MIN_SCORE,
    DEFAULT_RRF_K,
    GRAPH_MIN_COSINE,
)
from conversation.graph_context import GraphContextResult, get_graph_context_provider
from domains.taxonomy import DomainTaxonomy, get_shared_taxonomy
from domains.term_index import TermIndex, get_shared_term_index
from observability.logger import log_retrieval, log_step
from retrieval.embedder import Embedder, get_embedder
from retrieval.vector_store import VectorStore, _point_id_from_chunk_id

logger = logging.getLogger("conversation.retrieval_service")


@dataclass
class RetrievalChunk:
    chunk_id: str
    text: str
    score: float = 0.0
    source: str = "vector"
    domain_ids: list[str] = field(default_factory=list)
    machinery: list[str] = field(default_factory=list)
    chunk_role: str = "other"
    doc_id: str = ""
    doc_title: str = ""
    section_title: str = ""
    page_numbers: list[int] = field(default_factory=list)
    rrf_score: Optional[float] = None
    source_type: str = "pdf"
    source_url: Optional[str] = None
    canonical_url: Optional[str] = None
    page_title: Optional[str] = None
    heading_anchor: Optional[str] = None
    retrieved_at: Optional[str] = None

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


@dataclass(init=False)
class RetrievalResult:
    """Complete retrieval result containing fused hits, gating, and diagnostic flags."""

    query: str
    hits: list[dict[str, Any]]
    gate_passed: bool
    is_answerable: bool
    top_score: float
    active_domains: list[str]
    question_machinery: list[str]
    machinery_filter_relaxed: bool
    needs_disambiguation: bool
    ambiguity_group_id: Optional[str]
    disambiguation_options: list[str]
    graph_context: Optional[GraphContextResult]
    graph_used: bool
    latency_ms: float

    def __init__(
        self,
        query: str = "",
        hits: Optional[list[dict[str, Any]]] = None,
        chunks: Optional[list[Any]] = None,
        gate_passed: bool = False,
        is_answerable: bool = False,
        top_score: float = 0.0,
        active_domains: Optional[list[str]] = None,
        question_machinery: Optional[list[str]] = None,
        machinery_filter_relaxed: bool = False,
        needs_disambiguation: bool = False,
        ambiguity_group_id: Optional[str] = None,
        disambiguation_options: Optional[list[str]] = None,
        graph_context: Optional[GraphContextResult] = None,
        graph_used: bool = False,
        latency_ms: float = 0.0,
        **kwargs: Any,
    ):
        self.query = query
        self.gate_passed = gate_passed
        self.is_answerable = is_answerable
        self.top_score = top_score
        self.active_domains = list(active_domains or [])
        self.question_machinery = list(question_machinery or [])
        self.machinery_filter_relaxed = machinery_filter_relaxed
        self.needs_disambiguation = needs_disambiguation
        self.ambiguity_group_id = ambiguity_group_id
        self.disambiguation_options = list(disambiguation_options or [])
        self.graph_context = graph_context
        self.graph_used = graph_used
        self.latency_ms = latency_ms

        if chunks is not None:
            self._chunks_cache = [
                c if isinstance(c, RetrievalChunk) else RetrievalChunk(**(c if isinstance(c, dict) else asdict(c)))
                for c in chunks
            ]
            self.hits = [
                c.to_dict() if hasattr(c, "to_dict") else (c if isinstance(c, dict) else asdict(c))
                for c in chunks
            ]
        else:
            self.hits = list(hits or [])
            self._chunks_cache = None

    @property
    def chunks(self) -> list[RetrievalChunk]:
        if getattr(self, "_chunks_cache", None) is not None:
            return self._chunks_cache
        res: list[RetrievalChunk] = []
        for h in self.hits:
            p_val = h.get("page")
            p_end_val = h.get("page_end", p_val)
            pgs = list(h.get("page_numbers") or [])
            if not pgs and p_val is not None:
                pgs = list(range(int(p_val), int(p_end_val) + 1 if p_end_val is not None else int(p_val) + 1))
            res.append(
                RetrievalChunk(
                    chunk_id=h.get("chunk_id", ""),
                    text=h.get("text") or h.get("content") or "",
                    score=float(h.get("score", 0.0)),
                    source=h.get("source", "vector"),
                    domain_ids=list(h.get("domain_ids") or []),
                    machinery=list(h.get("machinery") or []),
                    chunk_role=h.get("chunk_role", "other"),
                    doc_id=h.get("doc_id", ""),
                    doc_title=h.get("doc_title", ""),
                    section_title=h.get("section_title", ""),
                    page_numbers=pgs,
                    rrf_score=h.get("rrf_score"),
                    source_type=h.get("source_type") or "pdf",
                    source_url=h.get("source_url"),
                    canonical_url=h.get("canonical_url"),
                    page_title=h.get("page_title"),
                    heading_anchor=h.get("heading_anchor"),
                    retrieved_at=h.get("retrieved_at"),
                )
            )
        self._chunks_cache = res
        return self._chunks_cache

    @property
    def graph_reason(self) -> str:
        return self.graph_context.reason if self.graph_context else ""

    @property
    def graph_expansion_terms(self) -> list[str]:
        return self.graph_context.expansion_terms if self.graph_context else []




def _cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    a = np.array(vec_a, dtype=np.float32)
    b = np.array(vec_b, dtype=np.float32)
    norm_a = np.linalg.norm(a)
    norm_b = np.linalg.norm(b)
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return float(np.dot(a, b) / (norm_a * norm_b))


def _matches_machinery_guard(chunk_mach: Sequence[str], target_machinery: Sequence[str]) -> bool:
    """Chunk clears machinery guard if it intersects target machinery or has no specific machinery."""
    if not target_machinery:
        return True
    if not chunk_mach or chunk_mach == ["general"]:
        return True
    target_set = {m.lower() for m in target_machinery}
    chunk_set = {m.lower() for m in chunk_mach}
    return bool(target_set & chunk_set)


class GroundedRetrievalService:
    """Coordinates multi-pass retrieval with Answerability Gate and RRF Fusion."""

    def __init__(
        self,
        vector_store: Optional[VectorStore] = None,
        embedder: Optional[Embedder] = None,
        taxonomy: Optional[DomainTaxonomy] = None,
        term_index: Optional[TermIndex] = None,
        min_score: float = DEFAULT_MIN_SCORE,
        min_graph_cosine: float = GRAPH_MIN_COSINE,
        k_total: int = DEFAULT_K_TOTAL,
        rrf_k: int = DEFAULT_RRF_K,
    ) -> None:
        self.vector_store = vector_store or VectorStore()
        try:
            self.web_vector_store = VectorStore(collection_name="web_rules_knowledge_base")
        except Exception as ex:
            self.web_vector_store = None
        self.embedder = embedder or get_embedder()
        self.taxonomy = taxonomy or get_shared_taxonomy()
        self.term_index = term_index or get_shared_term_index()
        self.min_score = min_score
        self.min_graph_cosine = min_graph_cosine
        self.k_total = k_total
        self.rrf_k = rrf_k
        self.graph_provider = get_graph_context_provider()

    def identify_question_domains_and_machinery(
        self,
        question: str,
        working_context_domains: Optional[Sequence[str]] = None,
        working_context_machinery: Optional[Sequence[str]] = None,
    ) -> tuple[list[str], list[str]]:
        """Identifies active domains and canonical machinery from question and context."""
        machinery_found: list[str] = self.term_index.machinery_candidates(question)
        if working_context_machinery:
            for m in working_context_machinery:
                canon = self.term_index.aliases_to_canonical(m)
                if canon not in machinery_found:
                    machinery_found.append(canon)

        # Detect domains
        domains_found: list[str] = []
        if working_context_domains:
            domains_found.extend(working_context_domains)

        # Search question keywords against domain aliases
        all_domains = self.taxonomy.list_domains()
        q_lower = question.lower()
        for d in all_domains:
            did = d["domain_id"]
            if did in domains_found:
                continue
            for alias in d.get("aliases", []):
                if len(alias) >= 4 and alias.lower() in q_lower:
                    domains_found.append(did)
                    break

        # Also map identified machinery to domain
        from ingestion.hierarchy.domain_chunker import MACHINERY_TO_DOMAIN

        for m in machinery_found:
            m_dom = MACHINERY_TO_DOMAIN.get(m)
            if m_dom and m_dom not in domains_found:
                domains_found.append(m_dom)

        return domains_found, machinery_found

    def check_ambiguity_group(
        self,
        question: str,
        question_machinery: Sequence[str],
    ) -> tuple[bool, Optional[str], list[str]]:
        """Checks if question matches an ambiguity group without specified machinery."""
        if question_machinery:
            return False, None, []

        from ingestion.hierarchy.domain_chunker import ROLE_PATTERNS

        q_lower = question.lower()
        # Bypass machinery ambiguity if question asks about regulatory standards, chemicals, HR, finance, or agronomy
        if re.search(r"\b(osha|sds|safety data sheet|hazard communication|chemical|container|label|handbook|policy|hiring|desk|ledger|10-k|sec|financial|crop|fertilizer|soil|plantation)\b", q_lower):
            return False, None, []

        matched_role: Optional[str] = None
        for role, pat in ROLE_PATTERNS:
            if role in ("maintenance", "safety", "operation", "construction") and pat.search(q_lower):
                matched_role = role
                break

        if not matched_role:
            return False, None, []

        # Find ambiguity groups for this role in Qdrant chunks
        all_active = self.vector_store.scroll_all_active_chunks(limit=500)
        group_id: Optional[str] = None

        # Distinctive query keywords (excluding generic question scaffolding words)
        distinctive_terms = [
            w for w in re.findall(r"\b[a-zA-Z0-9_-]{3,}\b", q_lower)
            if w not in (
                "what", "when", "where", "which", "should", "would", "could", "have",
                "with", "from", "about", "steps", "procedures", "procedure", "maintenance",
                "safety", "operation", "manual", "protocol", "the", "for", "and", "are",
                "tell", "how", "many", "must", "they", "this", "that"
            )
        ]

        matching_machinery: set[str] = set()
        for ch in all_active:
            if ch.get("chunk_role") == matched_role and ch.get("ambiguity_group_id"):
                group_id = ch.get("ambiguity_group_id")
                c_text = (ch.get("text") or "").lower()
                # If distinctive terms exist, chunk must match at least one distinctive term
                if distinctive_terms:
                    if any(t in c_text for t in distinctive_terms):
                        for m in ch.get("machinery") or []:
                            matching_machinery.add(m)
                else:
                    for m in ch.get("machinery") or []:
                        matching_machinery.add(m)

        if matching_machinery and len(matching_machinery) >= 2:
            return True, group_id, sorted(list(matching_machinery))

        return False, None, []

    def retrieve(
        self,
        question: str,
        active_domains: Optional[Sequence[str]] = None,
        working_context_machinery: Optional[Sequence[str]] = None,
        enable_graph: Optional[bool] = None,
        min_score: Optional[float] = None,
        trace_tag: str = "chat:default",
        user_roles: Optional[Sequence[str]] = None,
        **kwargs: Any,
    ) -> RetrievalResult:
        """Executes full multi-pass retrieval with Answerability Gate, Machinery Guard, and RRF Fusion."""
        if active_domains is None and "active_domain" in kwargs:
            ad = kwargs["active_domain"]
            active_domains = [ad] if isinstance(ad, str) else list(ad or [])
        if enable_graph is None and "graph_enabled" in kwargs:
            enable_graph = kwargs["graph_enabled"]
        if user_roles is None and "user_roles" in kwargs:
            user_roles = kwargs["user_roles"]

        start_time = time.perf_counter()
        effective_min_score = self.min_score if min_score is None else float(min_score)


        # 1. Domain and Machinery Detection
        domains, q_machinery = self.identify_question_domains_and_machinery(
            question,
            working_context_domains=active_domains,
            working_context_machinery=working_context_machinery,
        )

        # 2. Ambiguity Group Check
        is_ambiguous, amb_grp_id, amb_options = self.check_ambiguity_group(question, q_machinery)
        if is_ambiguous:
            latency = (time.perf_counter() - start_time) * 1000.0
            log_retrieval(
                query=question,
                filters={"status": "active", "ambiguity_group": amb_grp_id},
                returned_chunk_ids=[],
                scores=[],
                component="conversation.retrieval_service",
                latency_ms=latency,
                status="disambiguation_required",
            )
            return RetrievalResult(
                query=question,
                hits=[],
                gate_passed=False,
                is_answerable=False,
                active_domains=domains,
                question_machinery=q_machinery,
                needs_disambiguation=True,
                ambiguity_group_id=amb_grp_id,
                disambiguation_options=amb_options,
                latency_ms=latency,
            )

        # 3. Base Vector Search (The Answerability Gate)
        query_vec = self.embedder.encode_query(question)
        raw_base_hits = self.vector_store.search(
            query_vector=query_vec,
            k=15,
            domain_ids=domains if domains else None,
            user_roles=user_roles,
        )

        # Also search web rules knowledge base (web rules have higher precedence)
        if self.web_vector_store:
            try:
                web_hits = self.web_vector_store.search(
                    query_vector=query_vec,
                    k=10,
                    user_roles=user_roles,
                )
                if web_hits:
                    for wh in web_hits:
                        wh["source_type"] = "web_rule"
                        wh["is_web_rule"] = True
                    raw_base_hits = web_hits + raw_base_hits
            except Exception as ex:
                logger.debug("Web rules vector search error: %s", ex)

        # If domain-restricted search yielded no hits (e.g. unclassified new documents), fall back to all authorized documents
        if domains and not raw_base_hits:
            raw_base_hits = self.vector_store.search(
                query_vector=query_vec,
                k=15,
                domain_ids=None,
                user_roles=user_roles,
            )
            if self.web_vector_store:
                try:
                    web_hits = self.web_vector_store.search(
                        query_vector=query_vec,
                        k=10,
                        user_roles=user_roles,
                    )
                    if web_hits:
                        for wh in web_hits:
                            wh["source_type"] = "web_rule"
                            wh["is_web_rule"] = True
                        raw_base_hits = web_hits + raw_base_hits
                except Exception:
                    pass

        # Sort combined hits by score descending so the best matching evidence is at index 0
        raw_base_hits.sort(key=lambda x: float(x.get("score", 0.0)), reverse=True)

        # Apply Machinery Guard to base hits
        machinery_relaxed = False
        guarded_base_hits = [
            h for h in raw_base_hits
            if _matches_machinery_guard(h.get("machinery") or [], q_machinery)
        ]

        if q_machinery and not guarded_base_hits and raw_base_hits:
            # Relax to domain-only if no machinery match cleared the gate
            guarded_base_hits = raw_base_hits
            machinery_relaxed = True

        guarded_base_hits.sort(key=lambda x: float(x.get("score", 0.0)), reverse=True)

        # For unclassified / general queries (such as uploaded PDFs outside the 5 pharma domains),
        # use an adaptive threshold (default 0.68) so that non-pharma documents with good semantic match pass the gate.
        if not domains:
            general_min_score = float(os.environ.get("MIN_RETRIEVAL_SCORE_GENERAL", "0.78"))
            effective_min_score = min(effective_min_score, general_min_score)

        # Check Answerability Gate
        top_base_score = float(guarded_base_hits[0]["score"]) if guarded_base_hits else 0.0
        gate_passed = bool(guarded_base_hits and top_base_score >= effective_min_score)

        if not gate_passed:
            # GATE FAILED: The question is unanswerable from grounded evidence.
            # The graph is NEVER allowed to make an unanswerable question answerable.
            latency = (time.perf_counter() - start_time) * 1000.0
            log_retrieval(
                query=question,
                filters={"domains": domains, "machinery": q_machinery, "min_score": effective_min_score},
                returned_chunk_ids=[h["chunk_id"] for h in guarded_base_hits[:3]],
                scores=[round(float(h["score"]), 4) for h in guarded_base_hits[:3]],
                component="conversation.retrieval_service",
                latency_ms=latency,
                status="gate_failed_unanswerable",
            )
            return RetrievalResult(
                query=question,
                hits=guarded_base_hits[:3],
                gate_passed=False,
                is_answerable=False,
                top_score=top_base_score,
                active_domains=domains,
                question_machinery=q_machinery,
                machinery_filter_relaxed=machinery_relaxed,
                latency_ms=latency,
            )

        # 4. Gate Passed: Extract Graph Context (Expansion Terms + Provenance Chunks)
        # Build mapping of chunk_id -> domain_ids for domain filtering in graph
        known_chunk_domains = {h["chunk_id"]: h.get("domain_ids", []) for h in raw_base_hits}

        graph_ctx = self.graph_provider.get_graph_context(
            question=question,
            active_domains=domains,
            enable_graph=enable_graph,
            max_hops=1,
            known_chunk_domains=known_chunk_domains,
        )

        # 5. Second Pass Vector Retrieval (if expansion terms exist)
        expanded_hits: list[dict[str, Any]] = []
        if graph_ctx.graph_used and graph_ctx.expansion_terms:
            expanded_query = f"{question} {' '.join(graph_ctx.expansion_terms[:6])}"
            exp_vec = self.embedder.encode_query(expanded_query)
            raw_exp = self.vector_store.search(
                query_vector=exp_vec,
                k=15,
                domain_ids=domains if domains else None,
                user_roles=user_roles,
            )
            if domains and not raw_exp:
                raw_exp = self.vector_store.search(
                    query_vector=exp_vec,
                    k=15,
                    domain_ids=None,
                    user_roles=user_roles,
                )
            expanded_hits = [
                h for h in raw_exp
                if _matches_machinery_guard(h.get("machinery") or [], q_machinery)
            ]

        # 6. Graph-Only Provenance Chunks (must satisfy graph.min_cosine)
        graph_chunk_hits: list[dict[str, Any]] = []
        if graph_ctx.graph_used and graph_ctx.graph_chunk_ids:
            for g_cid in graph_ctx.graph_chunk_ids:
                pid = _point_id_from_chunk_id(g_cid)
                try:
                    pts = self.vector_store.client.retrieve(
                        collection_name=self.vector_store.collection_name,
                        ids=[pid],
                        with_payload=True,
                        with_vectors=True,
                    )
                    if pts:
                        p = pts[0]
                        payload = dict(p.payload or {})
                        if payload.get("status") != "active" or payload.get("verification_status") == "rejected":
                            continue

                        # Check machinery guard
                        if not _matches_machinery_guard(payload.get("machinery") or [], q_machinery):
                            continue

                        # Check domain filter
                        if domains:
                            chk_doms = set(payload.get("domain_ids") or [])
                            if chk_doms and not (chk_doms & set(domains)):
                                continue

                        # Check role filter
                        if user_roles is not None:
                            chk_roles = set(payload.get("allowed_roles") or ["all"])
                            if "admin" not in [str(r).lower() for r in user_roles]:
                                if not (chk_roles & (set(user_roles) | {"all"})):
                                    continue

                        # Verify cosine similarity against question vector
                        if p.vector is not None:
                            cos_sim = _cosine_similarity(query_vec, p.vector)
                        else:
                            cos_sim = 0.0

                        if cos_sim >= self.min_graph_cosine:
                            payload["score"] = cos_sim
                            payload["source"] = "graph"
                            graph_chunk_hits.append(payload)
                except Exception:
                    pass

        # 7. Reciprocal Rank Fusion (RRF with k=60)
        # RRF formula: RRF_score(d) = sum_{ranker} (1 / (rrf_k + rank))
        rrf_scores: dict[str, float] = {}
        chunks_by_id: dict[str, dict[str, Any]] = {}
        source_by_id: dict[str, str] = {}

        # Ranker 1: Base vector pass
        for rank, hit in enumerate(guarded_base_hits, start=1):
            cid = hit["chunk_id"]
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.0 / (self.rrf_k + rank))
            chunks_by_id[cid] = hit
            source_by_id[cid] = "vector"

        # Ranker 2: Expanded query pass
        for rank, hit in enumerate(expanded_hits, start=1):
            cid = hit["chunk_id"]
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.0 / (self.rrf_k + rank))
            if cid not in chunks_by_id:
                chunks_by_id[cid] = hit
            if cid not in source_by_id:
                source_by_id[cid] = "expanded"

        # Ranker 3: Graph provenance chunks
        for rank, hit in enumerate(graph_chunk_hits, start=1):
            cid = hit["chunk_id"]
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.0 / (self.rrf_k + rank))
            if cid not in chunks_by_id:
                chunks_by_id[cid] = hit
            if cid not in source_by_id:
                source_by_id[cid] = "graph"

        # Sort all chunks by descending RRF score
        sorted_cids = sorted(rrf_scores.keys(), key=lambda cid: -rrf_scores[cid])

        # Enforce budget: k_total = 6, at most 3 graph-only chunks
        final_hits: list[dict[str, Any]] = []
        graph_only_count = 0

        for cid in sorted_cids:
            chunk = dict(chunks_by_id[cid])
            src = source_by_id[cid]
            chunk["source"] = src
            chunk["rrf_score"] = round(rrf_scores[cid], 5)

            if src == "graph":
                if graph_only_count >= 3:
                    continue
                graph_only_count += 1

            final_hits.append(chunk)
            if len(final_hits) >= self.k_total:
                break

        latency = (time.perf_counter() - start_time) * 1000.0

        # Log retrieval observability event
        log_retrieval(
            query=question,
            filters={
                "domains": domains,
                "machinery": q_machinery,
                "min_score": effective_min_score,
                "graph_enabled": graph_ctx.graph_used,
                "machinery_filter_relaxed": machinery_relaxed,
            },
            returned_chunk_ids=[h["chunk_id"] for h in final_hits],
            scores=[round(float(h.get("score", 0.0)), 4) for h in final_hits],
            component="conversation.retrieval_service",
            latency_ms=latency,
            status="ok",
            metadata={
                "top_score": round(top_base_score, 4),
                "graph_used": graph_ctx.graph_used,
                "expansion_terms": graph_ctx.expansion_terms,
                "bridge_terms": graph_ctx.bridge_terms,
                "sources": [h.get("source") for h in final_hits],
            },
        )

        return RetrievalResult(
            query=question,
            hits=final_hits,
            gate_passed=True,
            is_answerable=True,
            top_score=top_base_score,
            active_domains=domains,
            question_machinery=q_machinery,
            machinery_filter_relaxed=machinery_relaxed,
            graph_context=graph_ctx,
            graph_used=graph_ctx.graph_used,
            latency_ms=latency,
        )


_SHARED_RETRIEVAL_SERVICE: Optional[GroundedRetrievalService] = None


def get_retrieval_service() -> GroundedRetrievalService:
    global _SHARED_RETRIEVAL_SERVICE
    if _SHARED_RETRIEVAL_SERVICE is None:
        _SHARED_RETRIEVAL_SERVICE = GroundedRetrievalService()
    return _SHARED_RETRIEVAL_SERVICE
