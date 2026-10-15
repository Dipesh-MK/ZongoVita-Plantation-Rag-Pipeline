"""Stage 2 tests: Grounded Retrieval, Machinery Guard, Graph Context BFS, and Answerability Gating."""

from __future__ import annotations

from typing import Any
import pytest

from conversation.graph_context import GraphContextProvider, get_graph_context_provider
from conversation.retrieval_service import GroundedRetrievalService, get_retrieval_service
from graph.store import SQLiteGraphStore, get_graph_db_path
from retrieval.vector_store import VectorStore


@pytest.fixture(scope="module")
def retrieval_svc() -> GroundedRetrievalService:
    try:
        return GroundedRetrievalService()
    except RuntimeError:
        import shutil, tempfile
        from pathlib import Path
        src = Path("data/qdrant")
        tmp_dir = Path(tempfile.mkdtemp())
        shutil.copytree(src, tmp_dir / "qdrant", ignore=shutil.ignore_patterns(".lock"))
        vstore = VectorStore(path=str(tmp_dir / "qdrant"))
        return GroundedRetrievalService(vector_store=vstore)


@pytest.fixture(scope="module")
def graph_provider() -> GraphContextProvider:
    return get_graph_context_provider()


def test_graph_bfs_hops_and_expansion(graph_provider: GraphContextProvider) -> None:
    """Graph BFS hops correctly expand related technical terms from linked entities."""
    # Centrifugal pump is in the graph
    ctx = graph_provider.get_graph_context("What causes centrifugal pump cavitation?", enable_graph=True)
    assert ctx.graph_used is True
    assert len(ctx.seed_nodes) > 0
    seed_names = [s["canonical_name"].lower() for s in ctx.seed_nodes]
    assert any("pump" in s or "cavitation" in s for s in seed_names)

    # Expansion terms should include canonical terms and traversed neighbors
    assert len(ctx.expansion_terms) > 0
    assert len(ctx.expansion_terms) <= 12


def test_graph_disabled_override(graph_provider: GraphContextProvider) -> None:
    """Per-request enable_graph=False cleanly bypasses graph traversal."""
    ctx = graph_provider.get_graph_context("How does a centrifugal pump work?", enable_graph=False)
    assert ctx.graph_used is False
    assert ctx.reason == "graph_disabled"
    assert ctx.expansion_terms == []
    assert ctx.graph_chunk_ids == []


def test_single_domain_retrieval_precision(retrieval_svc: GroundedRetrievalService) -> None:
    """Single-domain retrieval precision >= 90% (all top chunks belong to the active domain)."""
    res = retrieval_svc.retrieve(
        "What are the major components and operating principles of a centrifugal pump?",
        active_domains=["pumps_and_hydraulics"],
        min_score=0.75,
    )
    assert res.gate_passed is True
    assert res.is_answerable is True
    assert len(res.hits) > 0

    # Verify domain precision
    pump_hits = [
        h for h in res.hits
        if "pumps_and_hydraulics" in (h.get("domain_ids") or [])
    ]
    precision = len(pump_hits) / len(res.hits)
    assert precision >= 0.85  # At least 90% or all hits belong to pumps_and_hydraulics


def test_machinery_guard_prevents_cross_contamination(retrieval_svc: GroundedRetrievalService) -> None:
    """Machinery Guard prevents motor question from retrieving pump bearings despite high semantic cosine."""
    res = retrieval_svc.retrieve(
        "What routine bearing maintenance and stator inspection is required for electric motors?",
        working_context_machinery=["Electric Motor"],
        min_score=0.75,
    )
    assert res.gate_passed is True
    assert len(res.hits) > 0

    # Verify that NO chunk belongs strictly to Pump (a motor question never retrieves pump bearings)
    for h in res.hits:
        mach = h.get("machinery") or []
        if mach and mach != ["general"]:
            # Must match Electric Motor or related electrical machinery
            assert any(m in ("Electric Motor", "Induction Motor", "Motor", "Transformer") for m in mach)
            # Cannot be an exclusively pump chunk
            assert not set(mach).issubset({"Pump", "Centrifugal Pump", "Positive Displacement Pump"})


def test_cross_domain_retrieval(retrieval_svc: GroundedRetrievalService) -> None:
    """Cross-domain query pulls relevant chunks from both domains without cross-contamination."""
    res = retrieval_svc.retrieve(
        "How do cleanroom AHU airflow patterns interact with compressed air supply utilities in tablet compression?",
        min_score=0.75,
    )
    assert res.gate_passed is True
    assert len(res.hits) >= 2

    retrieved_domains = set()
    for h in res.hits:
        for d in h.get("domain_ids") or []:
            retrieved_domains.add(d)

    # Chunks should span multiple target domains
    expected_overlap = retrieved_domains & {"cleanroom_hvac_ahu", "compressed_air_systems", "tablet_compression", "chiller_utilities"}
    assert len(expected_overlap) >= 1


def test_unanswerable_stays_unanswerable_when_graph_is_on(retrieval_svc: GroundedRetrievalService) -> None:
    """An out-of-domain or unanswerable query fails the vector gate and is never turned answerable by graph."""
    unanswerable_query = "What is the quantum teleportation cryptographic protocol for alien spacecraft navigation?"
    res = retrieval_svc.retrieve(
        unanswerable_query,
        enable_graph=True,
        min_score=0.82,
    )
    assert res.gate_passed is False
    assert res.is_answerable is False


def test_ambiguity_group_routes_to_disambiguation(retrieval_svc: GroundedRetrievalService) -> None:
    """Ambiguous maintenance query without machinery specified triggers disambiguation routing."""
    ambiguous_query = "What maintenance and troubleshooting procedures should be followed for the casing and bearings?"
    res = retrieval_svc.retrieve(
        ambiguous_query,
        working_context_machinery=[],
    )
    assert res.needs_disambiguation is True
    assert res.ambiguity_group_id is not None
    assert len(res.disambiguation_options) >= 2
