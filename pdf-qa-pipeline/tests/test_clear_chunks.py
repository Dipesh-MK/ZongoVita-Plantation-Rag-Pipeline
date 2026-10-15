"""Tests for universal clear_all_chunks, restore_backup, data_change logging, and admin endpoints."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PIPELINE_ROOT.parent
WEBAPP_BACKEND_ROOT = REPO_ROOT / "pdf-qa-webapp" / "backend"

for p in (str(PIPELINE_ROOT), str(WEBAPP_BACKEND_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from ingestion.dedup.service import DedupService
from graph.store import SQLiteGraphStore, make_edge_id, make_node_id
from graph.viz import app as graph_viz_app
from maintenance.clear_chunks import (
    STORE_ORDER,
    IngestionInProgressError,
    _REGISTERED_DEDUP_SERVICES,
    _ensure_webapp_tables,
    clear_all_chunks,
    ingestion_job_lock,
    preview_clear_counts,
    register_dedup_service,
)
from maintenance.restore import restore_backup
from observability.log_server import app as log_server_app
from retrieval.vector_store import VectorStore, close_qdrant_client
from routes.admin import router as admin_router
from storage.models import Chunk, Document


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Sets up isolated SQLite DBs, Qdrant dir, images dir, uploads dir, and backups dir."""
    webapp_db = tmp_path / "webapp.db"
    graph_db = tmp_path / "graph.db"
    logs_db = tmp_path / "logs.db"
    qdrant_dir = tmp_path / "qdrant"
    images_dir = tmp_path / "images"
    uploads_dir = tmp_path / "uploads"
    backups_dir = tmp_path / "backups"
    lock_file = tmp_path / "ingestion.lock"

    images_dir.mkdir(parents=True, exist_ok=True)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    backups_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("WEBAPP_DB_PATH", str(webapp_db))
    monkeypatch.setenv("GRAPH_DB_PATH", str(graph_db))
    monkeypatch.setenv("OBSERVABILITY_DB_PATH", str(logs_db))
    monkeypatch.setenv("QDRANT_PATH", str(qdrant_dir))
    monkeypatch.setenv("IMAGES_DIR", str(images_dir))
    monkeypatch.setenv("UPLOADS_DIR", str(uploads_dir))
    monkeypatch.setenv("BACKUPS_DIR", str(backups_dir))
    monkeypatch.setenv("INGESTION_LOCK_PATH", str(lock_file))

    from ingestion.dedup.near_dup import NearDupDetector

    def _fast_init(self: NearDupDetector, model_name: str = "fast", threshold: float = 0.95) -> None:
        self.threshold = threshold
        self._doc_embeddings = {}

    def _fast_embed(self: NearDupDetector, text: str) -> np.ndarray:
        norm = self._normalize(text)
        rng = np.random.default_rng(abs(hash(norm)) % (2**32))
        v = rng.normal(size=(64,)).astype(np.float32)
        return v / (np.linalg.norm(v) or 1.0)

    monkeypatch.setattr(NearDupDetector, "__init__", _fast_init)
    monkeypatch.setattr(NearDupDetector, "embed", _fast_embed)

    _REGISTERED_DEDUP_SERVICES.clear()
    dedup = DedupService()
    register_dedup_service(dedup)

    yield {
        "tmp_path": tmp_path,
        "webapp_db": webapp_db,
        "graph_db": graph_db,
        "logs_db": logs_db,
        "qdrant_dir": qdrant_dir,
        "images_dir": images_dir,
        "uploads_dir": uploads_dir,
        "backups_dir": backups_dir,
        "lock_file": lock_file,
        "dedup": dedup,
    }

    close_qdrant_client(qdrant_dir)
    _REGISTERED_DEDUP_SERVICES.clear()


def _populate_all_stores(env: dict[str, Any]) -> dict[str, Any]:
    """Populates all 8 ingestion-derived stores plus preserved stores (uploads, chat, llm_config)."""
    webapp_db: Path = env["webapp_db"]
    graph_db: Path = env["graph_db"]
    qdrant_dir: Path = env["qdrant_dir"]
    images_dir: Path = env["images_dir"]
    uploads_dir: Path = env["uploads_dir"]
    dedup: DedupService = env["dedup"]

    # 1. Source PDF in uploads_dir (must be KEPT)
    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
    extracted_text = "Chiller uses R-134a refrigerant and compressor schematic diagram."
    source_pdf = uploads_dir / "chiller_manual.pdf"
    source_pdf.write_bytes(pdf_bytes)

    # 2. Register in dedup service
    dedup_res = dedup.check(pdf_bytes, extracted_text)
    doc_id = dedup_res.doc_id
    file_hash = dedup.hasher.compute(pdf_bytes)

    # 3. Populate webapp.db (documents, chunks, review_queue + chat_sessions, chat_messages, llm_config)
    _ensure_webapp_tables(webapp_db)
    with sqlite3.connect(str(webapp_db)) as conn:
        conn.execute(
            "INSERT INTO chat_sessions VALUES ('sess_1', 'Chiller QA', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            """
            INSERT INTO chat_messages (message_id, session_id, role, content, timestamp, citations_json)
            VALUES ('msg_1', 'sess_1', 'assistant', 'The chiller uses R-134a [1].', '2026-01-01T00:01:00Z', ?)
            """,
            (json.dumps([{"chunk_id": "chk_1", "doc_id": doc_id, "page": 1, "quote": "Uses R-134a"}]),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO llm_config VALUES (1, 'ollama', 'qwen2.5:7b', NULL, 'http://localhost:11434', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            """
            INSERT INTO documents (doc_id, filename, file_hash, version, status, uploaded_at, chunk_count, doc_type)
            VALUES (?, 'chiller_manual.pdf', ?, 1, 'active', '2026-01-01T00:00:00Z', 3, 'SOP')
            """,
            (doc_id, file_hash),
        )
        # 3 chunks: 1 verified, 1 pending, 1 unverified (so review_queue count = 2)
        conn.execute(
            """
            INSERT INTO chunks (chunk_id, doc_id, page, bbox, block_type, verification_status, ocr_confidence, content, image_path, status)
            VALUES ('chk_1', ?, 1, '[]', 'text', 'verified', 0.99, 'Chiller uses R-134a refrigerant.', NULL, 'active')
            """,
            (doc_id,),
        )
        conn.execute(
            """
            INSERT INTO chunks (chunk_id, doc_id, page, bbox, block_type, verification_status, ocr_confidence, content, image_path, status)
            VALUES ('chk_2', ?, 2, '[]', 'table', 'pending', 0.75, '| Temp | 5C |', NULL, 'active')
            """,
            (doc_id,),
        )
        conn.execute(
            """
            INSERT INTO chunks (chunk_id, doc_id, page, bbox, block_type, verification_status, ocr_confidence, content, image_path, status)
            VALUES ('chk_3', ?, 3, '[]', 'figure', 'unverified', 0.65, 'Compressor schematic diagram.', 'fig_1.png', 'active')
            """,
            (doc_id,),
        )

    # 4. Populate Qdrant vector store
    chunks = [
        Chunk(
            chunk_id="chk_1",
            doc_id=doc_id,
            page=1,
            bbox=[0.0, 0.0, 100.0, 100.0],
            block_type="text",
            content="Chiller uses R-134a refrigerant.",
            verification_status="verified",
        ),
        Chunk(
            chunk_id="chk_2",
            doc_id=doc_id,
            page=2,
            bbox=[0.0, 0.0, 100.0, 100.0],
            block_type="table",
            content="| Temp | 5C |",
            verification_status="pending",
        ),
        Chunk(
            chunk_id="chk_3",
            doc_id=doc_id,
            page=3,
            bbox=[0.0, 0.0, 100.0, 100.0],
            block_type="figure",
            content="Compressor schematic diagram.",
            verification_status="unverified",
            is_ai_generated=True,
        ),
    ]
    vecs = np.random.default_rng(42).normal(size=(3, 1024)).astype(np.float32)
    vs = VectorStore(path=qdrant_dir)
    vs.upsert_chunks(chunks, vecs)
    close_qdrant_client(qdrant_dir)

    # 5. Populate Knowledge Graph (2 nodes, 1 edge)
    gstore = SQLiteGraphStore(db_path=graph_db)
    nid_1 = make_node_id("chiller", "equipment")
    nid_2 = make_node_id("compressor", "component")
    gstore.upsert_node(node_id=nid_1, canonical_name="chiller", node_type="equipment", aliases=["water chiller"])
    gstore.upsert_node(node_id=nid_2, canonical_name="compressor", node_type="component", aliases=[])
    eid_1 = make_edge_id(nid_2, "part_of", nid_1, "chk_1", doc_id, 1)
    gstore.upsert_edge(
        edge_id=eid_1,
        src_node_id=nid_2,
        relation="part_of",
        dst_node_id=nid_1,
        chunk_id="chk_1",
        doc_id=doc_id,
        page=1,
        verification_status="verified",
        confidence=0.95,
    )

    # 6. Populate extracted images in images_dir
    img_1 = images_dir / "fig_1.png"
    img_2 = images_dir / "fig_2.jpg"
    img_1.write_bytes(b"\x89PNG\r\n\x1a\nfake_image_1")
    img_2.write_bytes(b"\xff\xd8\xff\xe0fake_image_2")

    return {
        "pdf_bytes": pdf_bytes,
        "extracted_text": extracted_text,
        "source_pdf": source_pdf,
        "file_hash": file_hash,
        "doc_id": doc_id,
    }


def _read_data_change_events(logs_db: Path, trace_id: str | None = None) -> list[dict[str, Any]]:
    with sqlite3.connect(str(logs_db)) as conn:
        conn.row_factory = sqlite3.Row
        if trace_id:
            rows = conn.execute(
                "SELECT * FROM events WHERE event_type = 'data_change' AND trace_id = ? ORDER BY rowid ASC",
                (trace_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM events WHERE event_type = 'data_change' ORDER BY rowid ASC"
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["metadata"] = json.loads(d.get("metadata_json") or "{}")
            out.append(d)
        return out


def test_1_clear_populated_fixtures_empties_every_store_and_logs_events(isolated_env: dict[str, Any]) -> None:
    """1. Clearing populated fixtures empties every store and logs one data_change event per store with accurate counts."""
    _populate_all_stores(isolated_env)

    preview_before = preview_clear_counts()
    assert preview_before["stores"] == {
        "chunks": 3,
        "vector_store": 3,
        "graph_nodes": 2,
        "graph_edges": 1,
        "review_queue": 2,
        "documents": 1,
        "dedup_registry": 1,
        "image_files": 2,
    }

    report = clear_all_chunks(actor="cli", reason="unit_test_clear", backup=True, dry_run=False)
    assert report["status"] == "ok"
    assert report["backup_path"] is not None
    assert Path(report["backup_path"]).is_dir()

    # Verify every store is now 0
    for st in STORE_ORDER:
        assert report["stores"][st]["count_after"] == 0
        assert report["stores"][st]["status"] == "ok"

    assert report["stores"]["chunks"]["count_before"] == 3
    assert report["stores"]["vector_store"]["count_before"] == 3
    assert report["stores"]["graph_nodes"]["count_before"] == 2
    assert report["stores"]["graph_edges"]["count_before"] == 1
    assert report["stores"]["review_queue"]["count_before"] == 2
    assert report["stores"]["documents"]["count_before"] == 1
    assert report["stores"]["dedup_registry"]["count_before"] == 1
    assert report["stores"]["image_files"]["count_before"] == 2

    preview_after = preview_clear_counts()
    for st in STORE_ORDER:
        assert preview_after["stores"][st] == 0

    # Verify one data_change event per store was logged in this trace
    dc_events = _read_data_change_events(isolated_env["logs_db"], trace_id=report["trace_id"])
    assert len(dc_events) == len(STORE_ORDER)
    logged_stores = [ev["metadata"]["store"] for ev in dc_events]
    assert set(logged_stores) == set(STORE_ORDER)

    by_store = {ev["metadata"]["store"]: ev["metadata"] for ev in dc_events}
    assert by_store["chunks"]["count_before"] == 3
    assert by_store["chunks"]["count_after"] == 0
    assert by_store["chunks"]["delta"] == -3
    assert by_store["chunks"]["operation"] == "clear"
    assert by_store["chunks"]["actor"] == "cli"
    assert by_store["vector_store"]["count_before"] == 3
    assert by_store["vector_store"]["count_after"] == 0
    assert by_store["graph_nodes"]["count_before"] == 2
    assert by_store["graph_nodes"]["count_after"] == 0
    assert by_store["graph_edges"]["count_before"] == 1
    assert by_store["graph_edges"]["count_after"] == 0
    assert by_store["review_queue"]["count_before"] == 2
    assert by_store["review_queue"]["count_after"] == 0
    assert by_store["documents"]["count_before"] == 1
    assert by_store["documents"]["count_after"] == 0
    assert by_store["dedup_registry"]["count_before"] == 1
    assert by_store["dedup_registry"]["count_after"] == 0
    assert by_store["image_files"]["count_before"] == 2
    assert by_store["image_files"]["count_after"] == 0


def test_2_refuses_with_409_when_ingestion_lock_active(isolated_env: dict[str, Any]) -> None:
    """2. Refuses with 409 when an ingestion job lock is active."""
    _populate_all_stores(isolated_env)

    app = FastAPI()
    app.include_router(admin_router, prefix="/admin")
    client = TestClient(app)

    with ingestion_job_lock("test_ing_job"):
        with pytest.raises(IngestionInProgressError):
            clear_all_chunks(actor="cli", reason="should_fail")

        resp = client.post("/admin/clear-chunks", json={"confirm": "CLEAR"})
        assert resp.status_code == 409
        assert "ingestion job is currently running" in resp.json()["detail"].lower()

    # Verify nothing was deleted while lock was held
    preview = preview_clear_counts()
    assert preview["stores"]["chunks"] == 3
    assert preview["stores"]["documents"] == 1


def test_3_wrong_or_missing_confirm_token_returns_400_and_changes_nothing(isolated_env: dict[str, Any]) -> None:
    """3. Wrong/missing confirm token returns 400 and changes nothing."""
    _populate_all_stores(isolated_env)

    app = FastAPI()
    app.include_router(admin_router, prefix="/admin")
    client = TestClient(app)

    for bad_body in ({}, {"confirm": ""}, {"confirm": "clear"}, {"confirm": "DELETE"}):
        resp = client.post("/admin/clear-chunks", json=bad_body)
        assert resp.status_code == 400

    # Counts remain untouched
    preview = client.get("/admin/clear-chunks/preview").json()
    assert preview["stores"]["chunks"] == 3
    assert preview["stores"]["vector_store"] == 3
    assert preview["stores"]["graph_nodes"] == 2
    assert preview["stores"]["documents"] == 1


def test_4_backup_and_restore_round_trip(isolated_env: dict[str, Any]) -> None:
    """4. Backup + restore round trip restores the counts across all stores."""
    _populate_all_stores(isolated_env)

    clear_report = clear_all_chunks(actor="ui", reason="pre_restore_test", backup=True)
    backup_path = clear_report["backup_path"]
    assert backup_path is not None

    # Confirm empty after clear
    empty_counts = preview_clear_counts()["stores"]
    assert all(v == 0 for v in empty_counts.values())

    # Restore from backup
    restore_report = restore_backup(backup_path, actor="cli", reason="round_trip_restore")
    assert restore_report["status"] == "ok"

    restored_counts = preview_clear_counts()["stores"]
    assert restored_counts == {
        "chunks": 3,
        "vector_store": 3,
        "graph_nodes": 2,
        "graph_edges": 1,
        "review_queue": 2,
        "documents": 1,
        "dedup_registry": 1,
        "image_files": 2,
    }
    assert len(VectorStore(path=isolated_env["qdrant_dir"]).list_active_chunk_ids()) == 3

    # Verify restore logged data_change events with operation="restore"
    restore_events = _read_data_change_events(isolated_env["logs_db"], trace_id=restore_report["trace_id"])
    assert len(restore_events) == len(STORE_ORDER)
    for ev in restore_events:
        assert ev["metadata"]["operation"] == "restore"


def test_5_source_pdfs_and_chat_and_logs_untouched_after_clear(isolated_env: dict[str, Any]) -> None:
    """5. Source PDFs in data/uploads (plus chat DB, logs.db, LLM settings) are untouched."""
    pop = _populate_all_stores(isolated_env)
    source_pdf: Path = pop["source_pdf"]

    clear_all_chunks(actor="ui", reason="check_preserved_data", backup=False)

    # Source PDF still exists with identical bytes
    assert source_pdf.is_file()
    assert source_pdf.read_bytes() == pop["pdf_bytes"]

    # Extracted images in data/images were removed
    assert list(isolated_env["images_dir"].glob("*.png")) == []
    assert list(isolated_env["images_dir"].glob("*.jpg")) == []

    # Chat sessions, messages (with stored citation text), and llm_config are untouched
    with sqlite3.connect(str(isolated_env["webapp_db"])) as conn:
        sess_cnt = conn.execute("SELECT COUNT(*) FROM chat_sessions").fetchone()[0]
        msg_row = conn.execute("SELECT content, citations_json FROM chat_messages WHERE message_id = 'msg_1'").fetchone()
        llm_cnt = conn.execute("SELECT COUNT(*) FROM llm_config").fetchone()[0]

    assert sess_cnt == 1
    assert msg_row is not None
    assert "R-134a" in msg_row[0]
    citations = json.loads(msg_row[1])
    assert citations[0]["chunk_id"] == "chk_1"
    assert citations[0]["quote"] == "Uses R-134a"
    assert llm_cnt == 1
    assert isolated_env["logs_db"].is_file()


def test_6_reuploading_same_pdf_after_clear_ingests_as_new(isolated_env: dict[str, Any]) -> None:
    """6. Re-uploading the same PDF after a clear ingests it instead of rejecting it as a duplicate."""
    pop = _populate_all_stores(isolated_env)
    dedup: DedupService = isolated_env["dedup"]

    # Before clear: uploading the exact same PDF is rejected as an exact duplicate
    res_before = dedup.check(pop["pdf_bytes"], pop["extracted_text"])
    assert res_before.action == "reject_exact"

    # Run universal clear_all_chunks
    clear_all_chunks(actor="ui", reason="reset_for_reupload", backup=False)

    # After clear: uploading the exact same PDF is accepted as a new document
    res_after = dedup.check(pop["pdf_bytes"], pop["extracted_text"])
    assert res_after.action == "new"
    assert res_after.doc_id is not None


def test_7_idempotent_on_empty_system_and_viewer_endpoints(isolated_env: dict[str, Any]) -> None:
    """7. Idempotent on an empty system (succeeds and logs counts of 0) and viewer endpoints expose data_change history."""
    report = clear_all_chunks(actor="cli", reason="empty_system_clear", backup=False)
    assert report["status"] == "ok"
    for st in STORE_ORDER:
        assert report["stores"][st]["count_before"] == 0
        assert report["stores"][st]["count_after"] == 0
        assert report["stores"][st]["affected_count"] == 0

    dc_events = _read_data_change_events(isolated_env["logs_db"], trace_id=report["trace_id"])
    assert len(dc_events) == len(STORE_ORDER)
    for ev in dc_events:
        assert ev["metadata"]["count_before"] == 0
        assert ev["metadata"]["count_after"] == 0
        assert ev["metadata"]["delta"] == 0

    # Verify observability/log_server.py GET /data-changes endpoint
    log_client = TestClient(log_server_app)
    dc_resp = log_client.get("/data-changes", params={"operation": "clear", "actor": "cli"})
    assert dc_resp.status_code == 200
    dc_data = dc_resp.json()
    assert dc_data["total"] >= len(STORE_ORDER)

    # Verify graph/viz.py GET /graph returns last_cleared and change_history
    viz_client = TestClient(graph_viz_app)
    g_resp = viz_client.get("/graph")
    assert g_resp.status_code == 200
    g_data = g_resp.json()
    assert g_data["nodes"] == []
    assert g_data["edges"] == []
    assert g_data["last_cleared"] is not None
    assert g_data["last_cleared"]["actor"] == "cli"
    assert len(g_data["change_history"]) > 0
