"""Stage 1 tests: Domain/Machinery-Aware Chunking, Technical Term Memory (TermIndex), and Retagging."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from domains.taxonomy import DomainTaxonomy, get_shared_taxonomy
from domains.term_index import TermIndex, normalize_term
from ingestion.hierarchy.domain_chunker import (
    calculate_ambiguity_groups,
    detect_chunk_role,
    detect_machinery_in_text,
    process_domain_chunks,
)
from maintenance.clear_chunks import clear_all_chunks
from storage.models import Chunk


def test_normalize_term() -> None:
    assert normalize_term("  Fluid Bed Dryer - ") == "fluid bed dryer"
    assert normalize_term("Air-Handling--Unit") == "air handling unit"
    assert normalize_term("AHU") == "ahu"


def test_term_index_crud(tmp_path: Path) -> None:
    db_path = tmp_path / "test_term_index.db"
    tindex = TermIndex(db_path=db_path)

    # Refresh builds from glossary + graph (or glossary alone if graph empty)
    stats = tindex.refresh()
    assert stats["terms_total"] > 0

    # Longest match first
    matches = tindex.match_terms("The centrifugal pump operates with high pressure.")
    assert len(matches) > 0
    # Centrifugal pump should match before pump
    match_texts = [m["matched_text"].lower() for m in matches]
    assert "centrifugal pump" in match_texts

    # Aliases
    canonical = tindex.aliases_to_canonical("rmg")
    assert canonical in ("Rapid Mixer Granulator", "Rapid Mixer Granulator (RMG)") or "rmg" in canonical.lower()

    # Known
    assert tindex.known("centrifugal pump") is True
    assert tindex.known("completely_unknown_gibberish_term_xyz") is False

    # Domain coverage
    cov = tindex.domain_coverage()
    assert isinstance(cov, dict)
    assert len(cov) > 0

    # Clear clears term_index
    tindex.clear()
    assert tindex.known("centrifugal pump") is False


def test_domain_chunker_rules() -> None:
    tax = get_shared_taxonomy()

    # Sample chunks from OSD MACHINES section
    osd_content = (
        "The Tablet Press compresses pharmaceutical granules into solid tablets under high tonnage. "
        "The upper and lower punches determine the tablet dimensions, hardness, and embossing details. "
        "Die table rotation speed and pre-compression rollers regulate weight variation and capping.\n\n"
        "The Capsule Filling Machine fills hard gelatin capsule shells with pre-metered powder formulations. "
        "Tamping pins consolidate powders into plugs before transferring them into capsule bodies. "
        "Vacuum pumps and sorting trays discard defective or unseparated capsule shells automatically."
    )

    c_osd = Chunk(
        chunk_id="chk_osd_01",
        doc_id="OSD_EQUIPMENTS",
        page=20,
        bbox=[0.0, 0.0, 100.0, 100.0],
        block_type="text",
        section_title="OSD MACHINES",
        content=osd_content,
    )

    c_maint_pump = Chunk(
        chunk_id="chk_pump_01",
        doc_id="OSD_EQUIPMENTS",
        page=5,
        bbox=[0.0, 0.0, 100.0, 100.0],
        block_type="text",
        section_title="PUMP – MAINTENANCE, TROUBLESHOOTING AND RELIABILITY",
        content="Routine maintenance for centrifugal pumps includes mechanical seal inspection, impeller balancing, and bearing lubrication to avoid cavitation and vibration.",
    )

    c_maint_motor = Chunk(
        chunk_id="chk_motor_01",
        doc_id="OSD_EQUIPMENTS",
        page=10,
        bbox=[0.0, 0.0, 100.0, 100.0],
        block_type="text",
        section_title="ELECTRIC MOTOR – MAINTENANCE AND RELIABILITY",
        content="Electric motor maintenance mandates regular winding insulation resistance testing, stator cleaning, and bearing replacement to prevent motor overheating.",
    )

    c_figure = Chunk(
        chunk_id="chk_fig_01",
        doc_id="OSD_EQUIPMENTS",
        page=11,
        bbox=[10.0, 10.0, 50.0, 50.0],
        block_type="figure",
        section_title="ELECTRIC MOTOR – MAINTENANCE AND RELIABILITY",
        content="Figure diagram showing motor stator and rotor assembly.",
    )

    chunks = [c_osd, c_maint_pump, c_maint_motor, c_figure]
    processed = process_domain_chunks(chunks, taxonomy=tax)

    # 1. Tags on 100% of non-figure chunks
    for ch in processed:
        assert ch.domain_ids is not None and len(ch.domain_ids) > 0
        # 'general' is NEVER produced as domain
        assert "general" not in ch.domain_ids
        if ch.block_type != "figure":
            assert ch.chunk_role is not None
            assert ch.equipment_class is not None
            assert ch.embed_text is not None
            assert ch.embed_text.startswith(f"[domain: {ch.domain_ids[0]}")

    # 2. Figure inherits domain and machinery from nearest text chunk
    fig_chunks = [ch for ch in processed if ch.block_type == "figure"]
    assert len(fig_chunks) == 1
    assert fig_chunks[0].domain_ids == ["electric_motors"]
    assert "Electric Motor" in fig_chunks[0].machinery

    # 3. OSD MACHINES split fires: paragraphs discussing different machinery split
    osd_subchunks = [ch for ch in processed if ch.section_title == "OSD MACHINES"]
    assert len(osd_subchunks) >= 2
    mach_found = {ch.machinery[0] for ch in osd_subchunks if ch.machinery}
    assert "Tablet Press" in mach_found
    assert "Capsule Filling Machine" in mach_found

    # 4. Ambiguity groups appear among maintenance chunks of different machinery
    maint_chunks = [ch for ch in processed if ch.chunk_role == "maintenance"]
    assert len(maint_chunks) >= 2
    grp_ids = {ch.ambiguity_group_id for ch in maint_chunks}
    assert None not in grp_ids
    assert len(grp_ids) == 1  # share the same ambiguity group for maintenance across pump and motor


def test_clear_all_chunks_removes_term_index_preserves_domains_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Set up isolated databases
    webapp_db = tmp_path / "webapp.db"
    graph_db = tmp_path / "graph.db"
    logs_db = tmp_path / "logs.db"
    qdrant_dir = tmp_path / "qdrant"
    images_dir = tmp_path / "images"
    uploads_dir = tmp_path / "uploads"
    backups_dir = tmp_path / "backups"
    term_index_db = tmp_path / "term_index.db"
    domains_file = tmp_path / "domains.json"

    images_dir.mkdir(parents=True, exist_ok=True)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    backups_dir.mkdir(parents=True, exist_ok=True)

    # Create dummy curated domains.json
    domains_file.write_text(json.dumps({"curated": True}), encoding="utf-8")

    monkeypatch.setenv("WEBAPP_DB_PATH", str(webapp_db))
    monkeypatch.setenv("GRAPH_DB_PATH", str(graph_db))
    monkeypatch.setenv("OBSERVABILITY_DB_PATH", str(logs_db))
    monkeypatch.setenv("QDRANT_PATH", str(qdrant_dir))
    monkeypatch.setenv("IMAGES_DIR", str(images_dir))
    monkeypatch.setenv("UPLOADS_DIR", str(uploads_dir))
    monkeypatch.setenv("BACKUPS_DIR", str(backups_dir))
    monkeypatch.setenv("TERM_INDEX_PATH", str(term_index_db))

    # Initialize term_index
    tindex = TermIndex(db_path=term_index_db)
    tindex.refresh()
    assert tindex.known("pump") is True

    # Execute clear_all_chunks
    report = clear_all_chunks(actor="test", reason="test_term_clear", backup=False, dry_run=False)
    assert report["status"] == "ok"

    # term_index.db should now be cleared
    tindex_after = TermIndex(db_path=term_index_db)
    assert tindex_after.known("pump") is False

    # domains.json remains untouched (curated)
    assert domains_file.is_file()
    assert json.loads(domains_file.read_text(encoding="utf-8")) == {"curated": True}
