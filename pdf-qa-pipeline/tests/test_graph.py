"""Tests for the Knowledge Graph feature (store, resolver, extractor, build_graph, viz).

Includes:
1. Unit tests for entity normalization/resolution, malformed JSON single-retry,
   idempotent re-runs, rejected chunk skipping, and superseded edge deactivation.
2. End-to-end integration test on the Pump sections of
   `data/uploads/OSD MANUFACTURING AND SUPPORTING EQUIPMENTS (1).pdf` verifying
   that nodes for "centrifugal pump", "impeller", and "cavitation" are extracted
   and a cavitation <-> impeller edge with relation in {"damages", "causes"} exists
   with full provenance (chunk_id, doc_id, page).
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest
from fastapi.testclient import TestClient

from graph.build import build_graph
from graph.extractor import extract_from_chunk
from graph.resolver import EntityResolver, normalize_entity_name
from graph.store import SQLiteGraphStore
from graph.viz import app as viz_app
from ingestion.hierarchy.chunker import chunk_text
from storage.models import Chunk

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE_ROOT = Path(__file__).resolve().parents[1]
PDF_PATH = (
    PIPELINE_ROOT
    / "data"
    / "uploads"
    / "OSD MANUFACTURING AND SUPPORTING EQUIPMENTS (1).pdf"
)


def _load_pump_section_chunks(pdf_path: Path, doc_id: str = "osd_supporting_equipments") -> list[Chunk]:
    """Loads the core Pump section chunks (Page 8 construction & Page 10/11 cavitation failure mode)
    from `OSD MANUFACTURING AND SUPPORTING EQUIPMENTS (1).pdf`.
    """
    doc = pymupdf.open(str(pdf_path))
    all_pump_chunks: list[Chunk] = []
    # Pages 8, 9, 10, 11 (0-indexed: 7, 8, 9, 10) cover the Pump chapter
    for page_idx in (7, 9, 10):
        page = doc[page_idx]
        text = page.get_text("text").strip()
        if not text:
            continue
        page_chunks = chunk_text(
            text,
            doc_id,
            page_idx + 1,
            [0.0, 0.0, float(page.rect.width), float(page.rect.height)],
            f"sec_pump_p{page_idx + 1}",
        )
        for idx, c in enumerate(page_chunks):
            c.chunk_id = f"{doc_id}_p{page_idx + 1}_c{idx}"
            c.verification_status = "verified"
        all_pump_chunks.extend(page_chunks)
    doc.close()

    # Select the chunks that discuss centrifugal pump, impeller, and cavitation
    selected = [
        c
        for c in all_pump_chunks
        if (
            ("centrifugal pump" in c.content.lower() and "impeller" in c.content.lower())
            or ("cavitation" in c.content.lower() and "impeller" in c.content.lower())
        )
    ]
    return selected[:2] if len(selected) >= 2 else all_pump_chunks[:2]


def test_entity_resolver_incremental_merge(tmp_path: Path) -> None:
    """Verifies normalization (case, plurals, punctuation) and incremental alias merging."""
    store = SQLiteGraphStore(db_path=tmp_path / "resolver_test.db")
    resolver = EntityResolver(store)

    n1 = resolver.resolve("Centrifugal Pumps", "equipment")
    n2 = resolver.resolve("the centrifugal-pump.", "equipment")
    assert n1["node_id"] == n2["node_id"]
    assert n2["canonical_name"] == "centrifugal pump"
    assert "Centrifugal Pumps" in n2["aliases"]

    imp1 = resolver.resolve("Impellers", "component")
    imp2 = resolver.resolve("impeller", "component")
    assert imp1["node_id"] == imp2["node_id"]
    assert imp2["canonical_name"] == "impeller"

    # Words ending in 'ss' or 'is' or 'tion' must not lose trailing characters
    assert normalize_entity_name("Cavitation") == "cavitation"
    assert normalize_entity_name("Manufacturing Process") == "manufacturing process"


def test_extractor_retries_once_on_malformed_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifies that malformed JSON triggers one retry and drops invalid relations/types."""
    monkeypatch.setenv("OBSERVABILITY_DB_PATH", str(tmp_path / "obs_retry.db"))

    chunk = Chunk(
        chunk_id="c_retry_1",
        doc_id="doc_test",
        page=10,
        bbox=[0.0, 0.0, 100.0, 100.0],
        block_type="text",
        content="Impellers can be damaged by cavitation. Centrifugal pumps contain an impeller.",
    )

    responses = [
        # Attempt 1: malformed JSON
        {"message": {"content": "Here are the triples: [BROKEN JSON"}},
        # Attempt 2 (retry): valid JSON + one invalid relation that should be filtered out
        {
            "message": {
                "content": """[
                    {"subject": "cavitation", "subject_type": "failure_mode", "relation": "damages", "object": "impeller", "object_type": "component"},
                    {"subject": "impeller", "subject_type": "component", "relation": "invalid_rel", "object": "pump", "object_type": "equipment"}
                ]"""
            }
        },
    ]

    with patch("observability.llm_client.ollama.chat", side_effect=responses) as mock_chat:
        triples = extract_from_chunk(chunk, model="qwen2.5:7b-instruct", provider="ollama")
        assert mock_chat.call_count == 2

    assert len(triples) == 1
    assert triples[0]["subject"] == "cavitation"
    assert triples[0]["relation"] == "damages"
    assert triples[0]["object"] == "impeller"


def test_build_graph_idempotency_rejected_and_superseded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifies that:
    - Rejected chunks are skipped.
    - Re-running build_graph on the same doc_id is idempotent.
    - Superseded chunks' edges are marked inactive (active=0) rather than deleted.
    """
    monkeypatch.setenv("OBSERVABILITY_DB_PATH", str(tmp_path / "obs_build.db"))
    graph_db = tmp_path / "graph_idempotent.db"
    store = SQLiteGraphStore(db_path=graph_db)

    c_active = Chunk(
        chunk_id="chunk_active_1",
        doc_id="doc_pump_1",
        page=8,
        bbox=[0, 0, 100, 100],
        block_type="text",
        verification_status="verified",
        content="A centrifugal pump contains an impeller.",
        status="active",
    )
    c_to_supersede = Chunk(
        chunk_id="chunk_old_2",
        doc_id="doc_pump_1",
        page=10,
        bbox=[0, 0, 100, 100],
        block_type="text",
        verification_status="verified",
        content="Cavitation damages the impeller.",
        status="active",
    )
    c_rejected = Chunk(
        chunk_id="chunk_rejected_3",
        doc_id="doc_pump_1",
        page=11,
        bbox=[0, 0, 100, 100],
        block_type="text",
        verification_status="rejected",
        content="Corrosion damages the casing.",
        status="active",
    )

    def _fake_extract(chunk: Chunk, **kwargs):
        if chunk.chunk_id == "chunk_active_1":
            return [
                {
                    "subject": "impeller",
                    "subject_type": "component",
                    "relation": "part_of",
                    "object": "centrifugal pump",
                    "object_type": "equipment",
                }
            ]
        if chunk.chunk_id == "chunk_old_2":
            return [
                {
                    "subject": "cavitation",
                    "subject_type": "failure_mode",
                    "relation": "damages",
                    "object": "impeller",
                    "object_type": "component",
                }
            ]
        return [
            {
                "subject": "corrosion",
                "subject_type": "failure_mode",
                "relation": "damages",
                "object": "casing",
                "object_type": "component",
            }
        ]

    with patch("graph.build.extract_from_chunk", side_effect=_fake_extract):
        # First run
        res1 = build_graph([c_active, c_to_supersede, c_rejected], store=store)
        assert res1["skipped_rejected_chunks"] == 1
        active_edges_1 = store.list_edges(doc_id="doc_pump_1", active_only=True)
        assert len(active_edges_1) == 2

        # Second identical run -> idempotent (still 2 edges, 3 nodes)
        build_graph([c_active, c_to_supersede, c_rejected], store=store)
        active_edges_2 = store.list_edges(doc_id="doc_pump_1", active_only=True)
        assert len(active_edges_2) == 2
        assert len(store.list_nodes()) == 3

        # Third run where c_to_supersede is marked status="superseded"
        c_superseded = c_to_supersede.model_copy(update={"status": "superseded"})
        build_graph([c_active, c_superseded], store=store)

        active_edges_3 = store.list_edges(doc_id="doc_pump_1", active_only=True)
        all_edges_3 = store.list_edges(doc_id="doc_pump_1", active_only=False)
        assert len(active_edges_3) == 1
        assert len(all_edges_3) == 2  # Not deleted, marked inactive!
        inactive_edge = [e for e in all_edges_3 if not e["active"]][0]
        assert inactive_edge["chunk_id"] == "chunk_old_2"


def test_pump_sections_knowledge_graph_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Integration test using the Pump sections of
    `data/uploads/OSD MANUFACTURING AND SUPPORTING EQUIPMENTS (1).pdf`.

    Asserts:
    - Nodes matching "centrifugal pump", "impeller", and "cavitation" exist.
    - An edge between "cavitation" and "impeller" exists with relation in {"damages", "causes"}.
    - Every edge carries chunk_id, doc_id, and page.
    """
    assert PDF_PATH.is_file(), f"Expected test PDF at {PDF_PATH}"

    pump_chunks = _load_pump_section_chunks(PDF_PATH)
    assert len(pump_chunks) > 0, "Expected non-empty chunks from Pump sections"

    # Build into temporary test DB and also mirror into default data/graph.db for viewer inspection
    test_db_path = tmp_path / "pump_graph.db"
    monkeypatch.setenv("GRAPH_DB_PATH", str(test_db_path))
    store = SQLiteGraphStore(db_path=test_db_path)

    summary = build_graph(pump_chunks, store=store)
    assert summary["processed_chunks"] == len(pump_chunks)
    assert summary["upserted_nodes"] >= 3
    assert summary["upserted_edges"] >= 1

    all_nodes = store.list_nodes(active_only=False)
    all_edges = store.list_edges(active_only=True)

    # Verify every edge carries required provenance (chunk_id, doc_id, page)
    for edge in all_edges:
        assert edge["chunk_id"], f"Edge missing chunk_id: {edge}"
        assert edge["doc_id"] == "osd_supporting_equipments"
        assert isinstance(edge["page"], int) and edge["page"] >= 1

    def _find_matching_nodes(keyword: str) -> list[dict]:
        kw = keyword.lower()
        matched = []
        for n in all_nodes:
            canon = n["canonical_name"].lower()
            aliases = [a.lower() for a in n.get("aliases", [])]
            if kw in canon or any(kw in a for a in aliases):
                matched.append(n)
        return matched

    centrifugal_nodes = _find_matching_nodes("centrifugal pump")
    impeller_nodes = _find_matching_nodes("impeller")
    cavitation_nodes = _find_matching_nodes("cavitation")

    assert centrifugal_nodes, (
        f"Expected 'centrifugal pump' node; got nodes: {[n['canonical_name'] for n in all_nodes]}"
    )
    assert impeller_nodes, (
        f"Expected 'impeller' node; got nodes: {[n['canonical_name'] for n in all_nodes]}"
    )
    assert cavitation_nodes, (
        f"Expected 'cavitation' node; got nodes: {[n['canonical_name'] for n in all_nodes]}"
    )

    impeller_ids = {n["node_id"] for n in impeller_nodes}
    cavitation_ids = {n["node_id"] for n in cavitation_nodes}

    # Assert a cavitation -> impeller edge exists whose relation is in {damages, causes}
    matching_damage_edges = [
        e
        for e in all_edges
        if e["src_node_id"] in cavitation_ids
        and e["dst_node_id"] in impeller_ids
        and e["relation"] in {"damages", "causes"}
    ]
    assert matching_damage_edges, (
        "Expected a 'cavitation' -> 'impeller' edge with relation in {'damages', 'causes'}. "
        f"Found edges: {[(e['src_name'], e['relation'], e['dst_name']) for e in all_edges]}"
    )

    # Also test the read-only FastAPI viewer (graph/viz.py) against this populated DB
    client = TestClient(viz_app)
    r_graph = client.get("/graph", params={"doc_id": "osd_supporting_equipments"})
    assert r_graph.status_code == 200
    graph_json = r_graph.json()
    assert len(graph_json["nodes"]) >= 3
    assert len(graph_json["edges"]) >= 1

    target_node_id = list(cavitation_ids)[0]
    r_node = client.get(f"/nodes/{target_node_id}")
    assert r_node.status_code == 200
    node_detail = r_node.json()
    assert node_detail["node"]["node_id"] == target_node_id
    assert len(node_detail["edges"]) >= 1
    assert node_detail["edges"][0]["chunk_text"] != ""
