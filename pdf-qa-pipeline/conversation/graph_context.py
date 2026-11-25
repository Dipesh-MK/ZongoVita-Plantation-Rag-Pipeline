"""Graph context provider: deterministic entity linking, BFS expansion, and cross-domain bridging.

NO LLM calls are made in this module.
Adheres to strict ground rules:
  - Graph is NEVER evidence for answers or citations; only chunk text is evidence.
  - Degrades gracefully if graph is disabled, missing, or empty.
  - Supports per-request graph enable/disable override.
"""

from __future__ import annotations

import difflib
import logging
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

from config.settings import (
    GRAPH_ENABLED,
    GRAPH_FUZZY_MIN,
    GRAPH_MAX_CHUNKS,
    GRAPH_MAX_EXPANSION_TERMS,
    GRAPH_MIN_EDGE_CONF,
)
from domains.term_index import TermIndex, get_shared_term_index, normalize_term
from graph.store import SQLiteGraphStore, get_graph_db_path

logger = logging.getLogger("conversation.graph_context")


@dataclass
class GraphContextResult:
    """Structured graph context returned to retrieval merger."""

    graph_used: bool = False
    reason: Optional[str] = None
    seed_nodes: list[dict[str, Any]] = field(default_factory=list)
    expansion_terms: list[str] = field(default_factory=list)
    graph_chunk_ids: list[str] = field(default_factory=list)
    bridge_terms: list[str] = field(default_factory=list)
    traversed_edges: list[dict[str, Any]] = field(default_factory=list)


class GraphContextProvider:
    """Deterministic graph traverser and entity expander."""

    def __init__(
        self,
        graph_store: Optional[SQLiteGraphStore] = None,
        term_index: Optional[TermIndex] = None,
        fuzzy_min: float = GRAPH_FUZZY_MIN,
        min_edge_conf: float = GRAPH_MIN_EDGE_CONF,
        max_expansion_terms: int = GRAPH_MAX_EXPANSION_TERMS,
        max_graph_chunks: int = GRAPH_MAX_CHUNKS,
    ) -> None:
        self.fuzzy_min = fuzzy_min
        self.min_edge_conf = min_edge_conf
        self.max_expansion_terms = max_expansion_terms
        self.max_graph_chunks = max_graph_chunks
        self._term_index = term_index
        self._graph_store = graph_store

    def _get_term_index(self) -> TermIndex:
        if self._term_index is None:
            self._term_index = get_shared_term_index()
        return self._term_index

    def _get_graph_store(self) -> Optional[SQLiteGraphStore]:
        if self._graph_store is None:
            db_p = get_graph_db_path()
            if db_p.is_file():
                self._graph_store = SQLiteGraphStore(db_path=db_p, readonly=True)
            else:
                return None
        return self._graph_store

    def link_entities(
        self,
        question: str,
        active_domains: Optional[Sequence[str]] = None,
        gs: Optional[SQLiteGraphStore] = None,
    ) -> list[dict[str, Any]]:
        """Links question text to graph nodes via exact, alias, and fuzzy matching."""
        if not gs:
            return []

        all_nodes = gs.list_nodes(active_only=True)
        if not all_nodes:
            return []

        q_norm = normalize_term(question)
        q_tokens = [w for w in q_norm.split() if len(w) >= 3]
        tindex = self._get_term_index()

        # Step 1: Match terms from TermIndex
        matched_terms = tindex.match_terms(question)
        matched_canonicals = {m["canonical"].lower(): m for m in matched_terms}

        seed_nodes: list[dict[str, Any]] = []
        seen_node_ids: set[str] = set()

        for node in all_nodes:
            nid = node["node_id"]
            c_name = node["canonical_name"]
            c_norm = normalize_term(c_name)
            node_type = node.get("type", "other")
            node_aliases = [normalize_term(a) for a in node.get("aliases", [])]

            matched = False

            # Exact match against question or TermIndex match
            if c_norm in q_norm or c_norm in matched_canonicals:
                matched = True
            elif any(a in q_norm for a in node_aliases if len(a) >= 3):
                matched = True
            else:
                # Fuzzy match on significant tokens
                for tok in q_tokens:
                    if len(tok) >= 4 and len(c_norm) >= 4:
                        ratio = difflib.SequenceMatcher(None, tok, c_norm).ratio()
                        if ratio >= self.fuzzy_min:
                            matched = True
                            break

            if matched and nid not in seen_node_ids:
                seen_node_ids.add(nid)
                seed_nodes.append(node)

        # Domain restriction if active_domains specified
        if active_domains:
            domain_set = set(active_domains)
            # Prioritize nodes associated with active domains
            filtered_seeds = []
            for node in seed_nodes:
                node_domains = set(node.get("domain_ids") or [])
                if not node_domains or (node_domains & domain_set):
                    filtered_seeds.append(node)
            return filtered_seeds if filtered_seeds else seed_nodes

        return seed_nodes

    def get_graph_context(
        self,
        question: str,
        active_domains: Optional[Sequence[str]] = None,
        *,
        enable_graph: Optional[bool] = None,
        max_hops: int = 1,
        known_chunk_domains: Optional[dict[str, list[str]]] = None,
    ) -> GraphContextResult:
        """Traverses graph using BFS hops from linked entities and extracts expansion context."""
        is_enabled = GRAPH_ENABLED if enable_graph is None else bool(enable_graph)
        if not is_enabled:
            return GraphContextResult(graph_used=False, reason="graph_disabled")

        gs = self._get_graph_store()
        if gs is None or gs.count_nodes() == 0:
            return GraphContextResult(graph_used=False, reason="graph_unavailable")

        seeds = self.link_entities(question, active_domains=active_domains, gs=gs)
        if not seeds:
            return GraphContextResult(
                graph_used=False,
                reason="no_entities_linked",
                seed_nodes=[],
            )

        tindex = self._get_term_index()
        active_domain_set = set(active_domains) if active_domains else set()

        # BFS expansion
        visited_nodes: set[str] = {s["node_id"] for s in seeds}
        expansion_terms: list[str] = []
        for s in seeds:
            canon = tindex.aliases_to_canonical(s["canonical_name"])
            if canon not in expansion_terms:
                expansion_terms.append(canon)

        candidate_chunk_ids: list[str] = []
        traversed_edges: list[dict[str, Any]] = []
        domain_to_terms: dict[str, set[str]] = {}

        queue: deque[tuple[str, int]] = deque([(s["node_id"], 0) for s in seeds])

        while queue:
            curr_node_id, curr_depth = queue.popleft()
            if curr_depth >= max_hops:
                continue

            edges = gs.list_edges(node_id=curr_node_id, active_only=True)
            for edge in edges:
                # Edge constraints
                if not edge.get("active", True):
                    continue
                if edge.get("verification_status") == "rejected":
                    continue
                if float(edge.get("confidence", 0.0)) < self.min_edge_conf:
                    continue

                cid = edge.get("chunk_id")
                if not cid:
                    continue

                # Domain filter check on provenance chunk if domains provided
                if active_domain_set and known_chunk_domains:
                    chk_doms = set(known_chunk_domains.get(cid) or [])
                    if chk_doms and not (chk_doms & active_domain_set):
                        continue

                traversed_edges.append(edge)
                if cid not in candidate_chunk_ids:
                    candidate_chunk_ids.append(cid)

                # Determine next node in BFS
                src_id = edge["src_node_id"]
                dst_id = edge["dst_node_id"]
                next_node_id = dst_id if src_id == curr_node_id else src_id
                next_name = edge.get("dst_name") if src_id == curr_node_id else edge.get("src_name")

                if next_name:
                    canon_term = tindex.aliases_to_canonical(next_name)
                    if canon_term not in expansion_terms:
                        expansion_terms.append(canon_term)

                if next_node_id not in visited_nodes:
                    visited_nodes.add(next_node_id)
                    queue.append((next_node_id, curr_depth + 1))

        # Cross-domain bridge terms: identify terms that link multiple active domains
        bridge_terms: list[str] = []
        if len(active_domain_set) >= 2:
            for edge in traversed_edges:
                cid = edge.get("chunk_id", "")
                chk_doms = set(known_chunk_domains.get(cid, []) if known_chunk_domains else [])
                src_n = tindex.aliases_to_canonical(edge.get("src_name", ""))
                dst_n = tindex.aliases_to_canonical(edge.get("dst_name", ""))
                for d in chk_doms:
                    domain_to_terms.setdefault(d, set()).update([src_n, dst_n])

            # Bridge terms appear in entities from multiple distinct domains
            for term in expansion_terms:
                count_domains = sum(1 for d, t_set in domain_to_terms.items() if term in t_set)
                if count_domains >= 2 and term not in bridge_terms:
                    bridge_terms.append(term)

        # Slice within limits
        final_expansion = expansion_terms[: self.max_expansion_terms]
        final_chunks = candidate_chunk_ids[: self.max_graph_chunks]

        return GraphContextResult(
            graph_used=True,
            reason="ok",
            seed_nodes=seeds,
            expansion_terms=final_expansion,
            graph_chunk_ids=final_chunks,
            bridge_terms=bridge_terms,
            traversed_edges=traversed_edges,
        )


_SHARED_GRAPH_CONTEXT_PROVIDER: Optional[GraphContextProvider] = None


def get_graph_context_provider() -> GraphContextProvider:
    global _SHARED_GRAPH_CONTEXT_PROVIDER
    if _SHARED_GRAPH_CONTEXT_PROVIDER is None:
        _SHARED_GRAPH_CONTEXT_PROVIDER = GraphContextProvider()
    return _SHARED_GRAPH_CONTEXT_PROVIDER
