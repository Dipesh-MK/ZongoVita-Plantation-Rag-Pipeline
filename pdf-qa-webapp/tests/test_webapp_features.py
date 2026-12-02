"""Comprehensive feature & API integration tests for the ZongoVita FastAPI webapp."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "pdf-qa-webapp" / "backend"
PIPELINE_DIR = REPO_ROOT / "pdf-qa-pipeline"

if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from chat_store import ChatStore
import main as webapp_main
from routes import admin as admin_routes
from routes import auth as auth_routes
from routes import chat as chat_routes
from routes import documents as doc_routes
from routes import llm as llm_routes
from review.db import ReviewDB
from review.models import ReviewItem


@pytest.fixture()
def webapp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provides an isolated TestClient backed by temporary SQLite DBs and storage folders."""
    db_path = tmp_path / "test_webapp.db"
    isolated_store = ChatStore(db_path=str(db_path))

    upload_dir = tmp_path / "uploads"
    staging_dir = tmp_path / "staging"
    upload_dir.mkdir(parents=True)
    staging_dir.mkdir(parents=True)

    review_db = ReviewDB(db_path=tmp_path / "review.db")

    # Patch chat_store and filesystem directories across backend modules
    for mod in (webapp_main, admin_routes, auth_routes, chat_routes, doc_routes, llm_routes):
        if hasattr(mod, "chat_store"):
            monkeypatch.setattr(mod, "chat_store", isolated_store)

    monkeypatch.setattr(doc_routes, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(doc_routes, "STAGING_DIR", staging_dir)
    monkeypatch.setattr(admin_routes, "ReviewDB", lambda *a, **kw: review_db)

    with TestClient(webapp_main.app) as client:
        yield {
            "client": client,
            "store": isolated_store,
            "upload_dir": upload_dir,
            "review_db": review_db,
        }


# ---------------------------------------------------------------------------
# System Health & Path Resolution
# ---------------------------------------------------------------------------

def test_health_and_pipeline_paths(webapp_env) -> None:
    client: TestClient = webapp_env["client"]
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["database"] == "connected"
    assert Path(body["pipeline_library_path"]).resolve() == PIPELINE_DIR.resolve()
    assert admin_routes.PIPELINE_ROOT.resolve() == PIPELINE_DIR.resolve()
    assert Path(doc_routes.PIPELINE_ROOT).resolve() == PIPELINE_DIR.resolve()


# ---------------------------------------------------------------------------
# Auth & RBAC Management
# ---------------------------------------------------------------------------

def test_auth_signup_login_and_rbac_roles(webapp_env) -> None:
    client: TestClient = webapp_env["client"]

    # Default admin login works
    login_ok = client.post("/auth/login", json={"username": "admin", "password": "admin"})
    assert login_ok.status_code == 200
    admin_user = login_ok.json()["user"]
    assert "Admin" in admin_user["roles"]

    # Wrong password rejected
    login_bad = client.post("/auth/login", json={"username": "admin", "password": "wrong"})
    assert login_bad.status_code == 401

    # Sign up a new user
    signup = client.post(
        "/auth/signup",
        json={
            "username": "qa_auditor",
            "full_name": "QA Compliance Officer",
            "password": "securepass",
            "email": "qa@zongovita.local",
            "roles": ["Accountant"],
        },
    )
    assert signup.status_code == 201
    created_user = signup.json()["user"]
    uid = created_user["id"]

    # Fetch /auth/me via header
    me = client.get("/auth/me", headers={"X-User-ID": uid})
    assert me.status_code == 200
    assert me.json()["user"]["username"] == "qa_auditor"

    # Admin RBAC role creation, assignment & deletion
    role_create = client.post(
        "/admin/roles",
        json={"name": "Safety Auditor", "description": "Audits safety standards"},
    )
    assert role_create.status_code == 200

    roles_list = client.get("/admin/roles")
    assert roles_list.status_code == 200
    assert any(r["name"] == "Safety Auditor" for r in roles_list.json())

    patch_user_roles = client.patch(
        f"/admin/users/{uid}/roles",
        json={"roles": ["Safety Auditor", "Accountant"]},
    )
    assert patch_user_roles.status_code == 200
    assert "Safety Auditor" in patch_user_roles.json()["user"]["roles"]

    del_role = client.delete("/admin/roles/Safety Auditor")
    assert del_role.status_code == 200

    del_user = client.delete(f"/admin/users/{uid}")
    assert del_user.status_code == 200


# ---------------------------------------------------------------------------
# Document Management, RBAC Document Tagging & Deletion
# ---------------------------------------------------------------------------

def test_documents_rbac_file_view_and_deletion(webapp_env) -> None:
    client: TestClient = webapp_env["client"]
    store: ChatStore = webapp_env["store"]
    upload_dir: Path = webapp_env["upload_dir"]

    doc_id = "doc_test_123"
    pdf_file = upload_dir / f"{doc_id}_safety_manual.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((50, 50), "Plantation Boiler Safety SOP")
    pdf.save(str(pdf_file))
    pdf.close()

    store.save_document(
        doc_id=doc_id,
        filename="safety_manual.pdf",
        file_hash="hash_safety_123",
        chunk_count=1,
        status="active",
        allowed_roles=["Admin"],
    )

    # List documents
    listed = client.get("/documents")
    assert listed.status_code == 200
    assert any(d["doc_id"] == doc_id for d in listed.json()["documents"])

    # Update document RBAC roles
    patched = client.patch(f"/documents/{doc_id}/roles", json={"roles": ["Admin", "Maintenance Engineer"]})
    assert patched.status_code == 200
    assert patched.json()["allowed_roles"] == ["Admin", "Maintenance Engineer"]

    # Stream PDF file
    pdf_resp = client.get(f"/documents/{doc_id}/file")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"

    # Delete document cleanly removes SQLite row and disk file (with mocked VectorStore/GraphStore)
    with patch("retrieval.vector_store.VectorStore") as mock_vs, patch(
        "graph.store.SQLiteGraphStore"
    ):
        mock_vs.return_value.client.scroll.return_value = ([], None)
        deleted = client.delete(f"/documents/{doc_id}")
        assert deleted.status_code == 200
        assert deleted.json()["status"] == "deleted"

    assert store.get_document(doc_id) is None
    assert not pdf_file.exists()


# ---------------------------------------------------------------------------
# Unified Dual Review Queue (Web + PDF Chunks) & Admin Security Guard
# ---------------------------------------------------------------------------

def test_admin_security_guard_and_dual_review_queue(
    webapp_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    client: TestClient = webapp_env["client"]
    store: ChatStore = webapp_env["store"]
    review_db: ReviewDB = webapp_env["review_db"]

    # Stage 1 PDF document + pending PDF chunk in ChatStore
    store.save_document(
        doc_id="pdf_doc_1",
        filename="pump_sop.pdf",
        file_hash="hash_pump_1",
        chunk_count=1,
        status="active",
        allowed_roles=["all"],
    )
    created_chunk = store.create_chunk(
        doc_id="pdf_doc_1",
        content="Inspect mechanical seal leakage every 24 hours.",
        block_type="text",
        page=0,
        verification_status="pending",
    )
    chunk_id = created_chunk["chunk_id"]

    from datetime import datetime, timezone

    # Stage 1 Web review item in ReviewDB
    review_db.insert_review_item(
        ReviewItem(
            item_id="web_rev_1",
            kind="web",
            source_id="mock_agency",
            url_or_page="http://localhost:8088/sterile",
            version=1,
            status="pending",
            flags=[],
            created_at=datetime.now(timezone.utc),
        )
    )

    # Admin token enforcement (Decision D3)
    monkeypatch.setenv("ADMIN_TOKEN", "secret-admin-token")
    unauth = client.get("/admin/review/items")
    assert unauth.status_code == 403

    headers = {"Authorization": "Bearer secret-admin-token"}

    # List all pending items (both Web & PDF)
    all_items = client.get("/admin/review/items?status_filter=pending", headers=headers)
    assert all_items.status_code == 200
    items = all_items.json()["items"]
    kinds = {it.get("kind") for it in items}
    assert "web" in kinds and "pdf" in kinds

    # Filter specifically by kind=pdf
    pdf_only = client.get("/admin/review/items?status_filter=pending&kind=pdf", headers=headers)
    assert pdf_only.status_code == 200
    assert all(it.get("kind") == "pdf" for it in pdf_only.json()["items"])
    assert len(pdf_only.json()["items"]) == 1

    # Inspect PDF review item details
    pdf_detail = client.get("/admin/review/items/pdf_pdf_doc_1", headers=headers)
    assert pdf_detail.status_code == 200
    assert pdf_detail.json()["chunks"][0]["chunk_id"] == chunk_id

    # Edit PDF chunk content via PATCH
    patch_chunk = client.patch(
        f"/admin/review/chunks/{chunk_id}",
        headers=headers,
        json={"content": "Inspect mechanical seal leakage every 12 hours."},
    )
    assert patch_chunk.status_code == 200
    assert "12 hours" in store.get_chunk(chunk_id)["content"]

    # Reject the PDF review item
    reject_resp = client.post("/admin/review/items/pdf_pdf_doc_1/reject", headers=headers)
    assert reject_resp.status_code == 200
    assert store.get_chunk(chunk_id)["verification_status"] == "rejected"


# ---------------------------------------------------------------------------
# Chat Session Persistence & LLM Config Discovery
# ---------------------------------------------------------------------------

def test_chat_session_lifecycle_and_llm_env(
    webapp_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    client: TestClient = webapp_env["client"]
    store: ChatStore = webapp_env["store"]

    # Verify OLLAMA_BASE_URL env is surfaced by /llm/available
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://host.docker.internal:11434")
    llm_resp = client.get("/llm/available")
    assert llm_resp.status_code == 200
    assert llm_resp.json()["ollama"]["base_url"] == "http://host.docker.internal:11434"

    # Validate /llm/connect input validation
    bad_or = client.post(
        "/llm/connect",
        json={"provider": "openrouter", "model": "meta-llama/llama-3.3-70b-instruct"},
    )
    assert bad_or.status_code == 400

    # Chat session CRUD via store + routes
    sess = store.create_session(title="Pump Troubleshooting")
    sid = sess["session_id"]
    store.add_message(session_id=sid, role="user", content="Why does cavitation happen?")

    list_resp = client.get("/chat/sessions")
    assert list_resp.status_code == 200
    assert any(s["session_id"] == sid for s in list_resp.json()["sessions"])

    get_resp = client.get(f"/chat/sessions/{sid}")
    assert get_resp.status_code == 200
    assert get_resp.json()["session"]["messages"][0]["content"] == "Why does cavitation happen?"

    rename_resp = client.patch(f"/chat/sessions/{sid}", json={"title": "Centrifugal Pump Cavitation"})
    assert rename_resp.status_code == 200

    del_resp = client.delete(f"/chat/sessions/{sid}")
    assert del_resp.status_code == 200
    assert client.get(f"/chat/sessions/{sid}").status_code == 404
