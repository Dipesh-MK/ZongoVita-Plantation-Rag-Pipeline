"""Smoke test runner for Stage 2 Grounded Retrieval: prints retrieval traces for 3 challenging cases.

Challenging cases:
  1. Multi-domain query: cleanroom AHU airflow patterns + compressed air utilities in tablet compression.
  2. Ambiguous machinery query: maintenance and inspection of casing and bearings without specifying machine.
  3. Unanswerable query: completely out-of-domain query tested with graph ON to verify answerability gate.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

from conversation.retrieval_service import GroundedRetrievalService


def print_case_trace(case_name: str, query: str, res: Any) -> None:
    print("=" * 90)
    print(f"CASE: {case_name}")
    print(f"QUERY: {query}")
    print("-" * 90)
    print(f"Gate Passed             : {res.gate_passed}")
    print(f"Is Answerable           : {res.is_answerable}")
    print(f"Top Score               : {res.top_score:.4f}")
    print(f"Active Domains          : {res.active_domains}")
    print(f"Question Machinery      : {res.question_machinery}")
    print(f"Machinery Filter Relaxed: {res.machinery_filter_relaxed}")
    print(f"Needs Disambiguation    : {res.needs_disambiguation}")
    if res.needs_disambiguation:
        print(f"Ambiguity Group ID      : {res.ambiguity_group_id}")
        print(f"Disambiguation Options  : {res.disambiguation_options}")
    print(f"Graph Used              : {res.graph_used}")
    if res.graph_context:
        print(f"  Graph Reason          : {res.graph_context.reason}")
        print(f"  Expansion Terms ({len(res.graph_context.expansion_terms)}): {res.graph_context.expansion_terms}")
        print(f"  Bridge Terms ({len(res.graph_context.bridge_terms)})   : {res.graph_context.bridge_terms}")
        print(f"  Graph Chunk IDs ({len(res.graph_context.graph_chunk_ids)}): {res.graph_context.graph_chunk_ids}")
    print(f"Latency                 : {res.latency_ms:.2f} ms")
    print(f"Total Hits Returned     : {len(res.hits)}")

    if res.hits:
        print("\nRETRIEVED CHUNKS:")
        for idx, h in enumerate(res.hits, 1):
            src = h.get("source", "unknown")
            score = h.get("score")
            rrf = h.get("rrf_score")
            cid = h.get("chunk_id")
            doms = h.get("domain_ids")
            mach = h.get("machinery")
            role = h.get("chunk_role")
            sec = h.get("section_title")
            content_snippet = (h.get("content") or "").replace("\n", " ")[:120]
            print(f"  [{idx}] source={src:<8} score={score if score is not None else 'N/A':<7} rrf={rrf if rrf is not None else 'N/A':<7} id={cid}")
            print(f"      domain={doms} | machinery={mach} | role={role} | section={sec}")
            print(f"      text=\"{content_snippet}...\"")
    print("=" * 90)
    print()


def main() -> int:
    svc = GroundedRetrievalService()

    # Case 1: Multi-domain
    q1 = "How do cleanroom AHU airflow patterns interact with compressed air supply utilities in tablet compression?"
    res1 = svc.retrieve(q1, enable_graph=True)
    print_case_trace("1. MULTI-DOMAIN RETRIEVAL", q1, res1)

    # Case 2: Ambiguous Machinery
    q2 = "What routine maintenance and inspection procedures should be followed for the casing and bearings?"
    res2 = svc.retrieve(q2, enable_graph=True)
    print_case_trace("2. AMBIGUOUS MACHINERY (ROUTED TO DISAMBIGUATION)", q2, res2)

    # Case 3: Unanswerable (Graph cannot turn unanswerable into answerable)
    q3 = "What is the quantum teleportation cryptographic protocol for alien spacecraft navigation?"
    res3 = svc.retrieve(q3, enable_graph=True)
    print_case_trace("3. UNANSWERABLE QUERY (GATE FAILED, GRAPH CANNOT OVERRIDE)", q3, res3)

    return 0


if __name__ == "__main__":
    sys.exit(main())
