"""Unit tests for the observability package (logger, llm_client, log_server)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import ollama
import pytest
from fastapi.testclient import TestClient

from observability import (
    get_current_trace_id,
    llm_client,
    log_llm_call,
    log_retrieval,
    log_step,
    log_tool_call,
    timed_step,
    trace_context,
    traced,
)
from observability.log_server import app as log_server_app


@pytest.fixture()
def temp_logs_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provides an isolated temporary SQLite WAL database for each test."""
    db_file = tmp_path / "test_logs.db"
    monkeypatch.setenv("OBSERVABILITY_DB_PATH", str(db_file))
    return db_file


def _fetch_all_events(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM events ORDER BY timestamp ASC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def test_failing_llm_call_logs_error_event(temp_logs_db: Path) -> None:
    """A failing LLM call (e.g. model not found / 404) must still produce an
    llm_call event with status='error' and re-raise the original exception.
    """
    fake_404 = ollama.ResponseError("model 'nonexistent-model:99b' not found", status_code=404)

    with patch("observability.llm_client.ollama.chat", side_effect=fake_404):
        with pytest.raises(ollama.ResponseError, match="not found"):
            llm_client.chat(
                messages=[{"role": "user", "content": "Describe this diagram"}],
                model="nonexistent-model:99b",
                provider="ollama",
                component="figure_extractor",
            )

    events = _fetch_all_events(temp_logs_db)
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == "llm_call"
    assert ev["status"] == "error"
    assert ev["component"] == "figure_extractor"
    assert ev["provider"] == "ollama"
    assert ev["model"] == "nonexistent-model:99b"
    assert "nonexistent-model:99b" in ev["error"]
    assert ev["latency_ms"] is not None and ev["latency_ms"] >= 0


def test_two_nested_calls_share_trace_id(temp_logs_db: Path) -> None:
    """Two nested calls inside a trace context or @traced function must share
    the exact same trace_id and preserve parent-child hierarchy.
    """
    mock_ollama_response = {
        "message": {"role": "assistant", "content": "Mocked LLM output"},
        "prompt_eval_count": 24,
        "eval_count": 12,
    }

    @traced(component="ingestion.pipeline", event_type="ingestion_step", step_name="outer_step")
    def outer_workflow(doc_id: str) -> str:
        # Nested tool/retrieval call
        log_retrieval(
            query="pump head curve",
            filters={"doc_id": doc_id},
            returned_chunk_ids=["chunk-1", "chunk-2"],
            scores=[0.92, 0.87],
            component="retriever",
            latency_ms=4.2,
        )
        # Nested LLM call
        resp = llm_client.chat(
            messages=[{"role": "user", "content": f"Summarize {doc_id}"}],
            model="qwen2.5:7b",
            provider="ollama",
            component="synthesizer",
        )
        return resp["message"]["content"]

    with patch("observability.llm_client.ollama.chat", return_value=mock_ollama_response):
        with trace_context(component="test_runner", step_name="root_request") as root_trace_id:
            result = outer_workflow("doc-abc")
            assert result == "Mocked LLM output"
            assert get_current_trace_id() == root_trace_id

    events = _fetch_all_events(temp_logs_db)
    # Events emitted:
    # 1. retrieval (inside outer_workflow)
    # 2. llm_call (inside outer_workflow)
    # 3. ingestion_step (outer_workflow @traced)
    assert len(events) == 3

    trace_ids = {e["trace_id"] for e in events}
    assert len(trace_ids) == 1
    assert root_trace_id in trace_ids

    by_type = {e["event_type"]: e for e in events}
    outer_ev = by_type["ingestion_step"]
    retrieval_ev = by_type["retrieval"]
    llm_ev = by_type["llm_call"]

    # Both inner calls were invoked inside outer_workflow, so their parent_event_id
    # must equal outer_workflow's event_id
    assert retrieval_ev["parent_event_id"] == outer_ev["event_id"]
    assert llm_ev["parent_event_id"] == outer_ev["event_id"]
    assert llm_ev["prompt_tokens"] == 24
    assert llm_ev["completion_tokens"] == 12


def test_secret_redaction_and_image_sanitization_and_truncation(
    temp_logs_db: Path, tmp_path: Path
) -> None:
    """Verifies that:
    1. API keys and Authorization headers are redacted before writing to SQLite.
    2. Image bytes/base64 are replaced with path + size_bytes metadata.
    3. Payloads exceeding 200KB are capped and marked with truncated=true in metadata.
    """
    dummy_img = tmp_path / "figure_1.png"
    dummy_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 512)

    huge_text = "A" * (250 * 1024)  # 250 KB (> 200 KB cap)

    log_llm_call(
        component="figure_extractor",
        provider="openrouter",
        model="qwen/qwen-2.5-vl",
        input_payload={
            "headers": {"Authorization": "Bearer sk-secret-token-1234567890abcdef"},
            "api_key": "sk-proj-supersecretkey987654321",
            "messages": [
                {
                    "role": "user",
                    "content": "Caption this image",
                    "images": [dummy_img.read_bytes()],
                }
            ],
        },
        output_payload={"huge_response": huge_text},
        image_paths=[dummy_img],
    )

    events = _fetch_all_events(temp_logs_db)
    assert len(events) == 1
    ev = events[0]

    # Secrets must never appear in stored payloads
    assert "sk-secret-token" not in ev["input_payload"]
    assert "sk-proj-supersecretkey" not in ev["input_payload"]
    assert "[REDACTED]" in ev["input_payload"]

    # Raw PNG bytes/base64 must not be logged; image path and size must be logged
    input_data = json.loads(ev["input_payload"])
    assert input_data["images"][0]["image_path"] == str(dummy_img)
    assert input_data["images"][0]["size_bytes"] == 520

    # Output payload must be capped at <= 200KB and marked truncated=true
    assert len(ev["output_payload"].encode("utf-8")) <= 200 * 1024 + 64
    meta = json.loads(ev["metadata_json"])
    assert meta.get("truncated") is True
    assert meta.get("output_truncated") is True


def test_log_server_endpoints(temp_logs_db: Path) -> None:
    """Verifies GET /events, GET /traces, GET /traces/{trace_id}, and GET /events/{id}."""
    with trace_context(component="webapp.chat", step_name="chat_turn", log_root_step=True) as tid:
        log_tool_call(
            tool_name="calculator",
            component="router",
            input_payload={"expr": "21 * 2"},
            output_payload={"result": 42},
            latency_ms=1.5,
        )

    client = TestClient(log_server_app)

    # 1. GET /events
    r_events = client.get("/events", params={"trace_id": tid})
    assert r_events.status_code == 200
    events_body = r_events.json()
    assert events_body["total"] == 2
    assert len(events_body["events"]) == 2

    # 2. GET /events/{id}
    event_id = events_body["events"][0]["event_id"]
    r_detail = client.get(f"/events/{event_id}")
    assert r_detail.status_code == 200
    assert r_detail.json()["event_id"] == event_id

    # 3. GET /traces
    r_traces = client.get("/traces")
    assert r_traces.status_code == 200
    traces = r_traces.json()["traces"]
    assert any(t["trace_id"] == tid for t in traces)

    # 4. GET /traces/{trace_id}
    r_timeline = client.get(f"/traces/{tid}")
    assert r_timeline.status_code == 200
    timeline = r_timeline.json()
    assert timeline["trace_id"] == tid
    assert timeline["event_count"] == 2
    depths = [item["depth"] for item in timeline["events"]]
    assert 0 in depths and 1 in depths
