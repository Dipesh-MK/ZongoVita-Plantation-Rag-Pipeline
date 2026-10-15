"""Unit and integration tests for Stage 4 Live State and Memory Viewer.

Tests:
1. Write attempts fail on read-only connection (sqlite3.OperationalError: attempt to write a readonly database).
2. Viewer is never imported or started by the main webapp or pipeline conversation engine.
3. Empty DB renders gracefully without error.
4. Renders cleanly after session clear.
5. SSE event generated within ~2 seconds of a state transition.
6. REST endpoints return valid panel data.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from conversation.session_state import StateManager
from state_viewer import (
    app,
    check_port_available,
    fetch_full_state_snapshot,
    get_readonly_connection,
    sse_stream,
)


@pytest.fixture
def client():
    return TestClient(app)


def test_viewer_never_imported_by_app():
    """Verify state_viewer is never imported in the webapp backend or pipeline engine."""
    repo_root = Path(__file__).resolve().parents[1].parent
    webapp_backend = repo_root / "pdf-qa-webapp" / "backend"
    pipeline_conversation = repo_root / "pdf-qa-pipeline" / "conversation"

    # Search for 'state_viewer' imports in webapp backend
    for py_file in webapp_backend.glob("**/*.py"):
        text = py_file.read_text(encoding="utf-8")
        assert "import state_viewer" not in text
        assert "from state_viewer" not in text

    # Search in conversation engine
    for py_file in pipeline_conversation.glob("**/*.py"):
        text = py_file.read_text(encoding="utf-8")
        assert "import state_viewer" not in text
        assert "from state_viewer" not in text


def test_readonly_mode_rejects_writes(tmp_path: Path):
    """Write attempts against read-only state.db connection fail with sqlite3.OperationalError."""
    test_db = tmp_path / "readonly_test.db"
    # Create DB first
    sm = StateManager(test_db)
    sm.update_working_context("sess_ro_1", active_domain="cleanroom_hvac_ahu")

    # Connect in read-only mode
    ro_conn = get_readonly_connection(test_db)
    assert ro_conn is not None

    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        ro_conn.execute("INSERT INTO turns (turn_id, session_id, message_id, user_message, timestamp) VALUES ('1','2','3','4','5');")

    ro_conn.close()


def test_empty_db_renders_gracefully(tmp_path: Path):
    """An empty or missing DB renders valid state snapshot without throwing exceptions."""
    non_existent = tmp_path / "does_not_exist.db"
    snapshot = fetch_full_state_snapshot(non_existent)
    assert snapshot is not None
    assert snapshot["session_state"]["state"] == "idle"
    assert snapshot["recent_turns"] == []
    assert snapshot["pending_queue"] == []
    assert snapshot["scope_map"] == []


def test_renders_after_session_clear(tmp_path: Path):
    """State viewer continues to render valid snapshot after clear_session."""
    test_db = tmp_path / "clear_test.db"
    sm = StateManager(test_db)
    sm.transition_state("sess_clr", to_state="awaiting_confirmation", reason="multi_domain", intent="converse")
    snapshot_before = fetch_full_state_snapshot(test_db)
    assert snapshot_before["session_state"]["state"] == "awaiting_confirmation"

    sm.clear_session("sess_clr")
    snapshot_after = fetch_full_state_snapshot(test_db)
    assert snapshot_after["recent_turns"] == []
    assert snapshot_after["pending_queue"] == []


def test_api_endpoints_and_index_html(client: TestClient):
    """Verify REST endpoints serve panel data and HTML UI is served with zero external CDNs."""
    # Index HTML
    res_html = client.get("/")
    assert res_html.status_code == 200
    assert "ZongoVita Live State & Memory Viewer" in res_html.text
    # Zero external CDN links
    assert "https://cdn" not in res_html.text
    assert "https://unpkg" not in res_html.text

    # REST APIs
    res_state = client.get("/api/state")
    assert res_state.status_code == 200
    assert "session_state" in res_state.json()

    res_ledgers = client.get("/api/ledgers")
    assert res_ledgers.status_code == 200
    assert "turns" in res_ledgers.json()

    res_scope = client.get("/api/scope_map")
    assert res_scope.status_code == 200
    assert "scope_map" in res_scope.json()

    res_snaps = client.get("/api/snapshots")
    assert res_snaps.status_code == 200
    assert "snapshots" in res_snaps.json()


@pytest.mark.anyio
async def test_sse_event_within_two_seconds_of_transition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An SSE event is emitted within ~2 seconds of a state transition."""
    test_db = tmp_path / "sse_test.db"
    monkeypatch.setattr("state_viewer.STATE_DB_PATH", test_db)

    sm = StateManager(test_db)
    sm.transition_state("sess_sse", to_state="idle", reason="init", intent="start")

    resp = await sse_stream()
    assert resp.status_code == 200
    gen = resp.body_iterator

    # Consume initial event
    ev1 = await anext(gen)
    assert ev1.startswith("data: ")

    # Trigger transition
    t_start = time.perf_counter()
    sm.transition_state("sess_sse", to_state="awaiting_confirmation", reason="test_split", intent="continue")

    # Read next event
    ev2 = await anext(gen)
    elapsed = time.perf_counter() - t_start
    assert ev2.startswith("data: ")
    payload = json.loads(ev2.replace("data: ", "").strip())
    assert payload.get("session_state", {}).get("state") == "awaiting_confirmation"
    assert elapsed <= 2.5
