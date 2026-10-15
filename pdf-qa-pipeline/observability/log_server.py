"""Standalone read-only FastAPI observability viewer on 127.0.0.1:8101.

Launched ONLY via explicit command:
    python -m observability.log_server

Must NEVER be imported or started by the main pipeline or web backend.
Reads data/logs.db in read-only mode and serves:
  - GET /events
  - GET /events/{event_id}
  - GET /traces
  - GET /traces/{trace_id}
  - GET / (self-contained HTML/CSS/JS UI with zero external CDN dependencies)
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse

from observability.logger import get_db_path, truncate_for_list_view

app = FastAPI(
    title="ZongoVita Pipeline Observability Viewer",
    description="Read-only SQLite WAL trace & event viewer (port 8101)",
    version="1.0.0",
)


def _connect_readonly() -> Optional[sqlite3.Connection]:
    """Opens a strictly read-only connection to data/logs.db.

    Returns None if the database file does not exist yet.
    """
    db_path: Path = get_db_path()
    if not db_path.is_file():
        return None
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _row_to_event_summary(row: sqlite3.Row) -> dict[str, Any]:
    """Converts a DB row to a list-view event dict with truncated payloads."""
    d = dict(row)
    try:
        meta = json.loads(d.get("metadata_json") or "{}")
    except Exception:
        meta = {}
    return {
        "event_id": d["event_id"],
        "timestamp": d["timestamp"],
        "trace_id": d["trace_id"],
        "parent_event_id": d["parent_event_id"],
        "event_type": d["event_type"],
        "component": d["component"],
        "provider": d["provider"],
        "model": d["model"],
        "input_preview": truncate_for_list_view(d.get("input_payload")),
        "output_preview": truncate_for_list_view(d.get("output_payload")),
        "latency_ms": d["latency_ms"],
        "prompt_tokens": d["prompt_tokens"],
        "completion_tokens": d["completion_tokens"],
        "status": d["status"],
        "error": d["error"],
        "metadata": meta,
    }


def _row_to_full_event(row: sqlite3.Row) -> dict[str, Any]:
    """Converts a DB row to a full event dict with complete payloads."""
    d = dict(row)
    try:
        d["metadata"] = json.loads(d.get("metadata_json") or "{}")
    except Exception:
        d["metadata"] = {}
    return d


@app.get("/events")
def list_events(
    type: Optional[str] = Query(None, description="Filter by event_type"),
    event_type: Optional[str] = Query(None, description="Alias for type"),
    component: Optional[str] = Query(None, description="Filter by component"),
    model: Optional[str] = Query(None, description="Filter by model"),
    status: Optional[str] = Query(None, description="Filter by status (ok | error)"),
    trace_id: Optional[str] = Query(None, description="Filter by trace_id"),
    start_time: Optional[str] = Query(None, description="ISO timestamp lower bound"),
    end_time: Optional[str] = Query(None, description="ISO timestamp upper bound"),
    q: Optional[str] = Query(None, description="Text search in payloads/error/component"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """Lists events matching filters with truncated payloads for table display."""
    conn = _connect_readonly()
    if conn is None:
        return {"events": [], "total": 0}

    try:
        clauses: list[str] = []
        params: list[Any] = []

        effective_type = type or event_type
        if effective_type:
            clauses.append("event_type = ?")
            params.append(effective_type)
        if component:
            clauses.append("component = ?")
            params.append(component)
        if model:
            clauses.append("model = ?")
            params.append(model)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if trace_id:
            clauses.append("trace_id = ?")
            params.append(trace_id)
        if start_time:
            clauses.append("timestamp >= ?")
            params.append(start_time)
        if end_time:
            clauses.append("timestamp <= ?")
            params.append(end_time)
        if q:
            like_pat = f"%{q}%"
            clauses.append(
                "(input_payload LIKE ? OR output_payload LIKE ? OR error LIKE ? "
                "OR component LIKE ? OR model LIKE ? OR metadata_json LIKE ?)"
            )
            params.extend([like_pat] * 6)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        count_row = conn.execute(
            f"SELECT COUNT(*) as cnt FROM events {where_sql}", params
        ).fetchone()
        total = count_row["cnt"] if count_row else 0

        rows = conn.execute(
            f"""
            SELECT * FROM events
            {where_sql}
            ORDER BY timestamp DESC, rowid DESC
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()

        return {
            "events": [_row_to_event_summary(r) for r in rows],
            "total": total,
        }
    except sqlite3.OperationalError:
        return {"events": [], "total": 0}
    finally:
        conn.close()


@app.get("/events/{event_id}")
def get_event_detail(event_id: str) -> dict[str, Any]:
    """Returns the full event record including complete input/output payloads."""
    conn = _connect_readonly()
    if conn is None:
        raise HTTPException(status_code=404, detail="Database not initialized.")

    try:
        row = conn.execute(
            "SELECT * FROM events WHERE event_id = ?", (event_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Event '{event_id}' not found.")
        return _row_to_full_event(row)
    finally:
        conn.close()


@app.get("/traces")
def list_traces(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """Lists aggregated trace summaries ordered by most recent activity."""
    conn = _connect_readonly()
    if conn is None:
        return {"traces": []}

    try:
        rows = conn.execute(
            """
            SELECT
                trace_id,
                MIN(timestamp) as started_at,
                MAX(timestamp) as ended_at,
                COUNT(*) as event_count,
                SUM(COALESCE(latency_ms, 0)) as sum_latency_ms,
                MAX(COALESCE(latency_ms, 0)) as max_span_latency_ms,
                SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) as error_count,
                GROUP_CONCAT(DISTINCT component) as components,
                GROUP_CONCAT(DISTINCT model) as models
            FROM events
            GROUP BY trace_id
            ORDER BY started_at DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()

        traces = []
        for r in rows:
            tid = r["trace_id"]
            first_ev = conn.execute(
                "SELECT component, event_type, input_payload FROM events WHERE trace_id = ? ORDER BY timestamp ASC, rowid ASC LIMIT 1",
                (tid,),
            ).fetchone()
            traces.append({
                "trace_id": tid,
                "started_at": r["started_at"],
                "ended_at": r["ended_at"],
                "event_count": r["event_count"],
                "total_latency_ms": round(r["max_span_latency_ms"] or r["sum_latency_ms"] or 0.0, 2),
                "sum_latency_ms": round(r["sum_latency_ms"] or 0.0, 2),
                "status": "error" if (r["error_count"] or 0) > 0 else "ok",
                "error_count": r["error_count"] or 0,
                "components": [c for c in (r["components"] or "").split(",") if c],
                "models": [m for m in (r["models"] or "").split(",") if m],
                "root_component": first_ev["component"] if first_ev else "",
                "preview": truncate_for_list_view(first_ev["input_payload"], 140) if first_ev else "",
            })
        return {"traces": traces}
    except sqlite3.OperationalError:
        return {"traces": []}
    finally:
        conn.close()


@app.get("/traces/{trace_id}")
def get_trace_timeline(trace_id: str) -> dict[str, Any]:
    """Returns the ordered timeline of events in a trace with hierarchy depth."""
    conn = _connect_readonly()
    if conn is None:
        raise HTTPException(status_code=404, detail="Database not initialized.")

    try:
        rows = conn.execute(
            """
            SELECT * FROM events
            WHERE trace_id = ?
            ORDER BY timestamp ASC, rowid ASC
            """,
            (trace_id,),
        ).fetchall()
        if not rows:
            raise HTTPException(status_code=404, detail=f"Trace '{trace_id}' not found.")

        events = [_row_to_event_summary(r) for r in rows]
        parent_map = {e["event_id"]: e["parent_event_id"] for e in events}

        def _compute_depth(eid: str) -> int:
            depth = 0
            curr = parent_map.get(eid)
            visited = {eid}
            while curr and curr in parent_map and curr not in visited:
                depth += 1
                visited.add(curr)
                curr = parent_map.get(curr)
            return depth

        max_lat = max((e.get("latency_ms") or 0.0 for e in events), default=1.0) or 1.0
        for e in events:
            e["depth"] = _compute_depth(e["event_id"])
            lat = e.get("latency_ms") or 0.0
            e["latency_pct"] = round(min(100.0, max(2.0, (lat / max_lat) * 100.0)), 1) if lat > 0 else 2.0

        return {
            "trace_id": trace_id,
            "event_count": len(events),
            "max_latency_ms": round(max_lat, 2),
            "events": events,
        }
    finally:
        conn.close()


@app.get("/data-changes")
def list_data_changes(
    store: Optional[str] = Query(None, description="Filter by store"),
    operation: Optional[str] = Query(None, description="Filter by operation"),
    actor: Optional[str] = Query(None, description="Filter by actor"),
    trace_id: Optional[str] = Query(None, description="Filter by trace_id"),
    limit: int = Query(500, ge=1, le=2000),
) -> dict[str, Any]:
    """Lists data_change events with parsed store/operation/count metadata for table & chart."""
    conn = _connect_readonly()
    if conn is None:
        return {"events": [], "total": 0}

    try:
        rows = conn.execute(
            """
            SELECT * FROM events
            WHERE event_type = 'data_change'
            ORDER BY timestamp DESC, rowid DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            ev = _row_to_event_summary(r)
            meta = ev.get("metadata") or {}
            ev_store = str(meta.get("store") or "")
            ev_op = str(meta.get("operation") or "")
            ev_actor = str(meta.get("actor") or "")

            if store and ev_store != store:
                continue
            if operation and ev_op != operation:
                continue
            if actor and ev_actor != actor:
                continue
            if trace_id and ev.get("trace_id") != trace_id:
                continue

            ev["store"] = ev_store
            ev["operation"] = ev_op
            ev["actor"] = ev_actor
            ev["reason"] = meta.get("reason")
            ev["count_before"] = meta.get("count_before", 0)
            ev["count_after"] = meta.get("count_after", 0)
            ev["delta"] = meta.get("delta", 0)
            ev["affected_count"] = meta.get("affected_count", 0)
            ev["affected_ids_sample"] = meta.get("affected_ids_sample") or []
            ev["backup_path"] = meta.get("backup_path")
            results.append(ev)

        return {"events": results, "total": len(results)}
    except sqlite3.OperationalError:
        return {"events": [], "total": 0}
    finally:
        conn.close()


VIEWER_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>ZongoVita Observability Viewer (127.0.0.1:8101)</title>
  <style>
    :root {
      --bg: #0f172a;
      --panel: #1e293b;
      --panel-alt: #162032;
      --border: #334155;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #0284c7;
      --accent-hover: #0369a1;
      --ok: #10b981;
      --err: #ef4444;
      --warn: #f59e0b;
      --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      --sans: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: var(--sans);
      font-size: 13px;
      line-height: 1.45;
    }
    header {
      background: var(--panel-alt);
      border-bottom: 1px solid var(--border);
      padding: 12px 20px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
    }
    .title-group { display: flex; align-items: center; gap: 12px; }
    .title-group h1 { margin: 0; font-size: 16px; font-weight: 600; letter-spacing: -0.01em; }
    .badge {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 4px;
      font-family: var(--mono);
      font-size: 11px;
      font-weight: 600;
      background: #243248;
      color: var(--muted);
      border: 1px solid var(--border);
    }
    .badge-ok { background: rgba(16, 185, 129, 0.15); color: #34d399; border-color: rgba(16, 185, 129, 0.35); }
    .badge-error { background: rgba(239, 68, 68, 0.15); color: #f87171; border-color: rgba(239, 68, 68, 0.35); }
    .badge-llm_call { background: rgba(2, 132, 199, 0.2); color: #38bdf8; border-color: rgba(2, 132, 199, 0.4); }
    .badge-ingestion_step { background: rgba(139, 92, 246, 0.2); color: #c4b5fd; border-color: rgba(139, 92, 246, 0.4); }
    .badge-retrieval { background: rgba(245, 158, 11, 0.2); color: #fcd34d; border-color: rgba(245, 158, 11, 0.4); }
    .badge-tool_call { background: rgba(16, 185, 129, 0.2); color: #6ee7b7; border-color: rgba(16, 185, 129, 0.4); }
    .badge-data_change { background: rgba(236, 72, 153, 0.2); color: #f472b6; border-color: rgba(236, 72, 153, 0.4); }

    .tabs { display: flex; gap: 6px; }
    button, select, input {
      font-family: inherit;
      font-size: 12px;
      background: var(--panel);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 6px 10px;
    }
    button { cursor: pointer; font-weight: 500; }
    button:hover { background: #2b3b54; }
    button.active { background: var(--accent); border-color: var(--accent); color: #fff; }

    .filter-bar {
      background: var(--panel);
      border-bottom: 1px solid var(--border);
      padding: 10px 20px;
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
    }
    .filter-bar input, .filter-bar select { min-width: 120px; }
    .filter-bar input[type="search"] { min-width: 220px; }

    main { padding: 16px 20px; max-width: 1600px; margin: 0 auto; }
    .table-wrap {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 6px;
      overflow-x: auto;
    }
    table { width: 100%; border-collapse: collapse; text-align: left; }
    th, td { padding: 9px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }
    th {
      background: var(--panel-alt);
      color: var(--muted);
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }
    tr.clickable-row { cursor: pointer; }
    tr.clickable-row:hover { background: rgba(255, 255, 255, 0.04); }
    .mono { font-family: var(--mono); font-size: 11.5px; }
    .muted { color: var(--muted); }
    .preview-cell {
      max-width: 320px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      font-family: var(--mono);
      font-size: 11.5px;
      color: #cbd5e1;
    }
    .trace-link {
      color: #38bdf8;
      text-decoration: underline;
      cursor: pointer;
      font-family: var(--mono);
    }

    /* Indented Trace Timeline */
    .timeline-box {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 16px;
      margin-bottom: 16px;
    }
    .timeline-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 12px;
      padding-bottom: 8px;
      border-bottom: 1px solid var(--border);
    }
    .timeline-row {
      display: grid;
      grid-template-columns: minmax(260px, 2fr) minmax(180px, 1.5fr) 90px 1fr;
      gap: 12px;
      align-items: center;
      padding: 8px 10px;
      border-bottom: 1px solid rgba(51, 65, 85, 0.5);
      cursor: pointer;
      border-radius: 4px;
    }
    .timeline-row:hover { background: rgba(255, 255, 255, 0.04); }
    .bar-track {
      background: #0f172a;
      height: 10px;
      border-radius: 4px;
      overflow: hidden;
      border: 1px solid var(--border);
    }
    .bar-fill {
      height: 100%;
      background: var(--accent);
      border-radius: 3px;
    }
    .bar-fill.error { background: var(--err); }

    /* Detail Drawer Modal */
    .modal-backdrop {
      position: fixed;
      inset: 0;
      background: rgba(0, 0, 0, 0.65);
      display: none;
      align-items: center;
      justify-content: center;
      padding: 24px;
      z-index: 50;
    }
    .modal-backdrop.open { display: flex; }
    .modal {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 8px;
      width: 100%;
      max-width: 960px;
      max-height: 88vh;
      display: flex;
      flex-direction: column;
      overflow: hidden;
      box-shadow: 0 20px 40px rgba(0,0,0,0.5);
    }
    .modal-header {
      padding: 14px 18px;
      background: var(--panel-alt);
      border-bottom: 1px solid var(--border);
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .modal-body {
      padding: 16px 18px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 14px;
    }
    pre.payload-box {
      margin: 0;
      padding: 12px;
      background: #0b1120;
      border: 1px solid var(--border);
      border-radius: 4px;
      font-family: var(--mono);
      font-size: 12px;
      white-space: pre-wrap;
      word-break: break-word;
      color: #e2e8f0;
      max-height: 300px;
      overflow-y: auto;
    }
    .meta-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 8px;
      background: var(--panel-alt);
      padding: 10px 12px;
      border-radius: 4px;
      border: 1px solid var(--border);
    }
    .chart-box {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 14px 18px;
      margin-bottom: 16px;
    }
    .chart-legend {
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
      margin-top: 8px;
      font-size: 11.5px;
      color: var(--muted);
    }
    .chart-legend-item {
      display: flex;
      align-items: center;
      gap: 6px;
    }
    .chart-swatch {
      width: 10px;
      height: 10px;
      border-radius: 2px;
      display: inline-block;
    }
  </style>
</head>
<body>
  <header>
    <div class="title-group">
      <h1>Pipeline Observability Viewer</h1>
      <span class="badge">127.0.0.1:8101 • Read-Only SQLite WAL</span>
      <span id="total-count-badge" class="badge">0 events</span>
    </div>
    <div class="tabs">
      <button id="tab-events" class="active" type="button">Events Table</button>
      <button id="tab-traces" type="button">Traces &amp; Timelines</button>
      <button id="tab-data-changes" type="button">Data Changes</button>
      <button id="btn-refresh" type="button">Refresh</button>
    </div>
  </header>

  <section class="filter-bar" id="filter-bar">
    <select id="f-type">
      <option value="">All Event Types</option>
      <option value="llm_call">llm_call</option>
      <option value="ingestion_step">ingestion_step</option>
      <option value="retrieval">retrieval</option>
      <option value="tool_call">tool_call</option>
      <option value="data_change">data_change</option>
      <option value="error">error</option>
    </select>
    <input type="text" id="f-component" placeholder="Component (e.g. figure_extractor)" />
    <input type="text" id="f-model" placeholder="Model name" />
    <select id="f-status">
      <option value="">All Statuses</option>
      <option value="ok">ok</option>
      <option value="error">error</option>
    </select>
    <input type="text" id="f-trace" placeholder="Trace ID" />
    <input type="text" id="f-start" placeholder="Start ISO (YYYY-MM-DD...)" />
    <input type="text" id="f-end" placeholder="End ISO (YYYY-MM-DD...)" />
    <input type="search" id="f-search" placeholder="Search input / output / error..." />
    <button id="btn-apply" class="active" type="button">Apply Filters</button>
    <button id="btn-clear" type="button">Reset</button>
  </section>

  <section class="filter-bar" id="dc-filter-bar" style="display:none;">
    <select id="dc-store">
      <option value="">All Stores</option>
      <option value="chunks">chunks</option>
      <option value="vector_store">vector_store</option>
      <option value="graph_nodes">graph_nodes</option>
      <option value="graph_edges">graph_edges</option>
      <option value="review_queue">review_queue</option>
      <option value="documents">documents</option>
      <option value="dedup_registry">dedup_registry</option>
      <option value="image_files">image_files</option>
    </select>
    <select id="dc-operation">
      <option value="">All Operations</option>
      <option value="insert">insert</option>
      <option value="update">update</option>
      <option value="supersede">supersede</option>
      <option value="delete">delete</option>
      <option value="clear">clear</option>
      <option value="restore">restore</option>
    </select>
    <select id="dc-actor">
      <option value="">All Actors</option>
      <option value="ui">ui</option>
      <option value="cli">cli</option>
      <option value="ingestion">ingestion</option>
      <option value="script">script</option>
    </select>
    <input type="text" id="dc-trace" placeholder="Trace ID" />
    <button id="btn-dc-apply" class="active" type="button">Apply Filters</button>
    <button id="btn-dc-clear" type="button">Reset</button>
  </section>

  <main>
    <!-- Events View -->
    <div id="view-events">
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Timestamp (UTC)</th>
              <th>Trace ID</th>
              <th>Type</th>
              <th>Component</th>
              <th>Model</th>
              <th>Status</th>
              <th>Latency</th>
              <th>Tokens (P/C)</th>
              <th>Input Preview</th>
              <th>Output / Error Preview</th>
            </tr>
          </thead>
          <tbody id="events-tbody"></tbody>
        </table>
      </div>
    </div>

    <!-- Traces View -->
    <div id="view-traces" style="display:none;">
      <div id="trace-timeline-container" style="display:none;" class="timeline-box">
        <div class="timeline-header">
          <div>
            <strong>Trace Timeline:</strong>
            <span id="tl-trace-id" class="mono"></span>
          </div>
          <button id="btn-close-timeline" type="button">Back to All Traces</button>
        </div>
        <div id="tl-rows"></div>
      </div>

      <div class="table-wrap" id="traces-table-wrap">
        <table>
          <thead>
            <tr>
              <th>Started At (UTC)</th>
              <th>Trace ID</th>
              <th>Root Component</th>
              <th>Spans</th>
              <th>Models</th>
              <th>Status</th>
              <th>Total Latency</th>
              <th>Preview</th>
            </tr>
          </thead>
          <tbody id="traces-tbody"></tbody>
        </table>
      </div>
    </div>

    <!-- Data Changes View -->
    <div id="view-data-changes" style="display:none;">
      <div class="chart-box">
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px;">
          <strong>Store Count Over Time (<code>count_after</code> per store)</strong>
          <span class="muted" style="font-size:11px;">Inline SVG • Zero External Dependencies</span>
        </div>
        <div id="dc-svg-wrap" style="width:100%; overflow-x:auto;"></div>
        <div id="dc-chart-legend" class="chart-legend"></div>
      </div>

      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Timestamp (UTC)</th>
              <th>Trace ID</th>
              <th>Store</th>
              <th>Operation</th>
              <th>Actor</th>
              <th>Before → After (Delta)</th>
              <th>Affected</th>
              <th>Reason</th>
              <th>Backup Path</th>
            </tr>
          </thead>
          <tbody id="dc-tbody"></tbody>
        </table>
      </div>
    </div>
  </main>

  <!-- Full Event Modal -->
  <div class="modal-backdrop" id="event-modal">
    <div class="modal">
      <div class="modal-header">
        <div>
          <strong>Event Detail:</strong>
          <span id="m-event-id" class="mono"></span>
        </div>
        <button id="btn-close-modal" type="button">Close (Esc)</button>
      </div>
      <div class="modal-body">
        <div class="meta-grid" id="m-meta-grid"></div>
        <div id="m-error-section" style="display:none;">
          <strong style="color:var(--err);">Error Details</strong>
          <pre class="payload-box" id="m-error-box" style="border-color:var(--err);"></pre>
        </div>
        <div>
          <strong>Input Payload (Full)</strong>
          <pre class="payload-box" id="m-input-box"></pre>
        </div>
        <div>
          <strong>Output Payload (Full)</strong>
          <pre class="payload-box" id="m-output-box"></pre>
        </div>
        <div>
          <strong>Metadata JSON</strong>
          <pre class="payload-box" id="m-metadata-box"></pre>
        </div>
      </div>
    </div>
  </div>

  <script>
    (function () {
      const tabEvents = document.getElementById('tab-events');
      const tabTraces = document.getElementById('tab-traces');
      const tabDataChanges = document.getElementById('tab-data-changes');
      const viewEvents = document.getElementById('view-events');
      const viewTraces = document.getElementById('view-traces');
      const viewDataChanges = document.getElementById('view-data-changes');
      const filterBar = document.getElementById('filter-bar');
      const dcFilterBar = document.getElementById('dc-filter-bar');
      const eventsTbody = document.getElementById('events-tbody');
      const tracesTbody = document.getElementById('traces-tbody');
      const dcTbody = document.getElementById('dc-tbody');
      const dcSvgWrap = document.getElementById('dc-svg-wrap');
      const dcChartLegend = document.getElementById('dc-chart-legend');
      const totalBadge = document.getElementById('total-count-badge');
      const tlContainer = document.getElementById('trace-timeline-container');
      const tlTraceId = document.getElementById('tl-trace-id');
      const tlRows = document.getElementById('tl-rows');
      const eventModal = document.getElementById('event-modal');

      const STORE_COLORS = {
        chunks: '#38bdf8',
        vector_store: '#a78bfa',
        graph_nodes: '#34d399',
        graph_edges: '#fbbf24',
        review_queue: '#f472b6',
        documents: '#60a5fa',
        dedup_registry: '#fb923c',
        image_files: '#2dd4bf'
      };

      function esc(str) {
        const d = document.createElement('div');
        d.textContent = str == null ? '' : String(str);
        return d.innerHTML;
      }

      function formatJsonOrText(raw) {
        if (!raw) return '(empty)';
        try {
          return JSON.stringify(JSON.parse(raw), null, 2);
        } catch (_) {
          return String(raw);
        }
      }

      async function loadEvents() {
        const params = new URLSearchParams();
        const type = document.getElementById('f-type').value.trim();
        const comp = document.getElementById('f-component').value.trim();
        const model = document.getElementById('f-model').value.trim();
        const status = document.getElementById('f-status').value.trim();
        const trace = document.getElementById('f-trace').value.trim();
        const start = document.getElementById('f-start').value.trim();
        const end = document.getElementById('f-end').value.trim();
        const q = document.getElementById('f-search').value.trim();

        if (type) params.set('type', type);
        if (comp) params.set('component', comp);
        if (model) params.set('model', model);
        if (status) params.set('status', status);
        if (trace) params.set('trace_id', trace);
        if (start) params.set('start_time', start);
        if (end) params.set('end_time', end);
        if (q) params.set('q', q);

        const res = await fetch('/events?' + params.toString());
        const data = await res.json();
        totalBadge.textContent = (data.total || 0) + ' events';

        const events = data.events || [];
        if (events.length === 0) {
          eventsTbody.innerHTML = '<tr><td colspan="10" class="muted" style="text-align:center;padding:24px;">No matching events found.</td></tr>';
          return;
        }

        eventsTbody.innerHTML = events.map(ev => {
          const outOrErr = ev.error ? ('[ERROR] ' + ev.error) : (ev.output_preview || '');
          const tok = (ev.prompt_tokens != null || ev.completion_tokens != null)
            ? ((ev.prompt_tokens || 0) + ' / ' + (ev.completion_tokens || 0))
            : '—';
          return `
            <tr class="clickable-row" data-event-id="${esc(ev.event_id)}">
              <td class="mono muted">${esc(ev.timestamp)}</td>
              <td><span class="trace-link" data-trace-id="${esc(ev.trace_id)}">${esc(ev.trace_id.slice(0, 12))}…</span></td>
              <td><span class="badge badge-${esc(ev.event_type)}">${esc(ev.event_type)}</span></td>
              <td class="mono">${esc(ev.component)}</td>
              <td class="mono muted">${esc(ev.model || '—')}</td>
              <td><span class="badge badge-${esc(ev.status)}">${esc(ev.status)}</span></td>
              <td class="mono">${ev.latency_ms != null ? esc(ev.latency_ms) + ' ms' : '—'}</td>
              <td class="mono muted">${esc(tok)}</td>
              <td class="preview-cell">${esc(ev.input_preview)}</td>
              <td class="preview-cell">${esc(outOrErr)}</td>
            </tr>
          `;
        }).join('');

        eventsTbody.querySelectorAll('tr.clickable-row').forEach(tr => {
          tr.addEventListener('click', (e) => {
            const tLink = e.target.closest('.trace-link');
            if (tLink) {
              e.stopPropagation();
              openTraceTimeline(tLink.dataset.traceId);
              return;
            }
            openEventModal(tr.dataset.eventId);
          });
        });
      }

      async function loadTraces() {
        const res = await fetch('/traces');
        const data = await res.json();
        const traces = data.traces || [];
        if (traces.length === 0) {
          tracesTbody.innerHTML = '<tr><td colspan="8" class="muted" style="text-align:center;padding:24px;">No traces recorded yet.</td></tr>';
          return;
        }
        tracesTbody.innerHTML = traces.map(t => `
          <tr class="clickable-row" data-trace-id="${esc(t.trace_id)}">
            <td class="mono muted">${esc(t.started_at)}</td>
            <td class="mono" style="color:#38bdf8;">${esc(t.trace_id)}</td>
            <td class="mono">${esc(t.root_component)}</td>
            <td class="mono">${esc(t.event_count)}</td>
            <td class="mono muted">${esc((t.models || []).join(', ') || '—')}</td>
            <td><span class="badge badge-${esc(t.status)}">${esc(t.status)}</span></td>
            <td class="mono">${esc(t.sum_latency_ms)} ms</td>
            <td class="preview-cell">${esc(t.preview)}</td>
          </tr>
        `).join('');

        tracesTbody.querySelectorAll('tr.clickable-row').forEach(tr => {
          tr.addEventListener('click', () => openTraceTimeline(tr.dataset.traceId));
        });
      }

      function renderDataChangesChart(events) {
        if (!events || events.length === 0) {
          dcSvgWrap.innerHTML = '<div class="muted" style="padding:24px;text-align:center;">No data_change events to plot.</div>';
          dcChartLegend.innerHTML = '';
          return;
        }
        // Sort ascending by timestamp for chronological line plot
        const chronological = [...events].reverse();
        const width = 920;
        const height = 210;
        const padL = 48, padR = 24, padT = 16, padB = 28;
        const plotW = width - padL - padR;
        const plotH = height - padT - padB;

        let maxCount = 1;
        chronological.forEach(ev => {
          const c = Number(ev.count_after) || 0;
          if (c > maxCount) maxCount = c;
        });

        const byStore = {};
        chronological.forEach((ev, idx) => {
          const st = ev.store || 'unknown';
          if (!byStore[st]) byStore[st] = [];
          byStore[st].push({ idx, count: Number(ev.count_after) || 0, ts: ev.timestamp, op: ev.operation });
        });

        const totalPts = Math.max(1, chronological.length - 1);
        const xFor = (i) => padL + (chronological.length === 1 ? plotW / 2 : (i / totalPts) * plotW);
        const yFor = (val) => padT + plotH - (val / maxCount) * plotH;

        let gridSvg = '';
        for (let g = 0; g <= 4; g++) {
          const val = Math.round((maxCount * g) / 4);
          const y = yFor(val).toFixed(1);
          gridSvg += `<line x1="${padL}" y1="${y}" x2="${width - padR}" y2="${y}" stroke="#334155" stroke-dasharray="3,3" stroke-width="1" />`;
          gridSvg += `<text x="${padL - 8}" y="${Number(y) + 4}" fill="#94a3b8" font-size="10" font-family="monospace" text-anchor="end">${val}</text>`;
        }

        let linesSvg = '';
        Object.entries(byStore).forEach(([st, pts]) => {
          const color = STORE_COLORS[st] || '#cbd5e1';
          if (pts.length > 1) {
            const polyPts = pts.map(p => `${xFor(p.idx).toFixed(1)},${yFor(p.count).toFixed(1)}`).join(' ');
            linesSvg += `<polyline fill="none" stroke="${color}" stroke-width="2" points="${polyPts}" />`;
          }
          pts.forEach(p => {
            const cx = xFor(p.idx).toFixed(1);
            const cy = yFor(p.count).toFixed(1);
            linesSvg += `<circle cx="${cx}" cy="${cy}" r="3.5" fill="${color}"><title>${esc(st)} (${esc(p.op)}): ${p.count} @ ${esc(p.ts)}</title></circle>`;
          });
        });

        dcSvgWrap.innerHTML = `
          <svg viewBox="0 0 ${width} ${height}" style="width:100%; height:auto; max-height:220px; display:block;">
            ${gridSvg}
            ${linesSvg}
          </svg>
        `;

        dcChartLegend.innerHTML = Object.keys(byStore).map(st => {
          const color = STORE_COLORS[st] || '#cbd5e1';
          return `<div class="chart-legend-item"><span class="chart-swatch" style="background:${color}"></span><span class="mono">${esc(st)}</span></div>`;
        }).join('');
      }

      async function loadDataChanges() {
        const params = new URLSearchParams();
        const store = document.getElementById('dc-store').value.trim();
        const op = document.getElementById('dc-operation').value.trim();
        const actor = document.getElementById('dc-actor').value.trim();
        const trace = document.getElementById('dc-trace').value.trim();

        if (store) params.set('store', store);
        if (op) params.set('operation', op);
        if (actor) params.set('actor', actor);
        if (trace) params.set('trace_id', trace);

        const res = await fetch('/data-changes?' + params.toString());
        const data = await res.json();
        const events = data.events || [];
        renderDataChangesChart(events);

        if (events.length === 0) {
          dcTbody.innerHTML = '<tr><td colspan="9" class="muted" style="text-align:center;padding:24px;">No data_change events found.</td></tr>';
          return;
        }

        dcTbody.innerHTML = events.map(ev => {
          const deltaNum = Number(ev.delta) || 0;
          const deltaStr = (deltaNum > 0 ? '+' : '') + deltaNum;
          const deltaColor = deltaNum < 0 ? '#f87171' : (deltaNum > 0 ? '#34d399' : '#94a3b8');
          return `
            <tr class="clickable-row" data-event-id="${esc(ev.event_id)}">
              <td class="mono muted">${esc(ev.timestamp)}</td>
              <td><span class="trace-link" data-trace-id="${esc(ev.trace_id)}">${esc(ev.trace_id.slice(0, 12))}…</span></td>
              <td class="mono" style="color:${STORE_COLORS[ev.store] || '#f8fafc'};font-weight:600;">${esc(ev.store)}</td>
              <td><span class="badge badge-data_change">${esc(ev.operation)}</span></td>
              <td class="mono">${esc(ev.actor)}</td>
              <td class="mono">${esc(ev.count_before)} → <strong>${esc(ev.count_after)}</strong> <span style="color:${deltaColor}">(${esc(deltaStr)})</span></td>
              <td class="mono">${esc(ev.affected_count)}</td>
              <td class="preview-cell">${esc(ev.reason || '—')}</td>
              <td class="mono muted">${esc(ev.backup_path || '—')}</td>
            </tr>
          `;
        }).join('');

        dcTbody.querySelectorAll('tr.clickable-row').forEach(tr => {
          tr.addEventListener('click', (e) => {
            const tLink = e.target.closest('.trace-link');
            if (tLink) {
              e.stopPropagation();
              openTraceTimeline(tLink.dataset.traceId);
              return;
            }
            openEventModal(tr.dataset.eventId);
          });
        });
      }

      async function openTraceTimeline(traceId) {
        switchTab('traces');
        const res = await fetch('/traces/' + encodeURIComponent(traceId));
        if (!res.ok) return;
        const data = await res.json();
        tlTraceId.textContent = data.trace_id + ' (' + data.event_count + ' spans)';
        tlContainer.style.display = 'block';

        tlRows.innerHTML = (data.events || []).map(ev => {
          const indentPx = (ev.depth || 0) * 24;
          const stepLabel = (ev.metadata && (ev.metadata.step_name || ev.metadata.tool_name || (ev.metadata.store ? ev.metadata.store + ':' + ev.metadata.operation : null))) || ev.component;
          return `
            <div class="timeline-row" data-event-id="${esc(ev.event_id)}">
              <div style="padding-left:${indentPx}px; display:flex; align-items:center; gap:8px;">
                <span class="badge badge-${esc(ev.event_type)}">${esc(ev.event_type)}</span>
                <span class="mono">${esc(stepLabel)}</span>
              </div>
              <div class="mono muted">${esc(ev.model || ev.component)}</div>
              <div><span class="badge badge-${esc(ev.status)}">${esc(ev.status)}</span></div>
              <div style="display:flex; align-items:center; gap:10px;">
                <div class="bar-track" style="flex:1;">
                  <div class="bar-fill ${ev.status === 'error' ? 'error' : ''}" style="width:${ev.latency_pct || 2}%;"></div>
                </div>
                <span class="mono" style="min-width:75px; text-align:right;">${ev.latency_ms != null ? esc(ev.latency_ms) + ' ms' : '—'}</span>
              </div>
            </div>
          `;
        }).join('');

        tlRows.querySelectorAll('.timeline-row').forEach(row => {
          row.addEventListener('click', () => openEventModal(row.dataset.eventId));
        });
      }

      async function openEventModal(eventId) {
        const res = await fetch('/events/' + encodeURIComponent(eventId));
        if (!res.ok) return;
        const ev = await res.json();
        document.getElementById('m-event-id').textContent = ev.event_id;
        document.getElementById('m-meta-grid').innerHTML = `
          <div><span class="muted">Trace ID:</span><br/><span class="mono">${esc(ev.trace_id)}</span></div>
          <div><span class="muted">Parent Event:</span><br/><span class="mono">${esc(ev.parent_event_id || 'None (root)')}</span></div>
          <div><span class="muted">Type / Status:</span><br/><span class="badge badge-${esc(ev.event_type)}">${esc(ev.event_type)}</span> <span class="badge badge-${esc(ev.status)}">${esc(ev.status)}</span></div>
          <div><span class="muted">Component:</span><br/><span class="mono">${esc(ev.component)}</span></div>
          <div><span class="muted">Provider / Model:</span><br/><span class="mono">${esc((ev.provider || '—') + ' / ' + (ev.model || '—'))}</span></div>
          <div><span class="muted">Latency / Tokens:</span><br/><span class="mono">${ev.latency_ms != null ? esc(ev.latency_ms) + ' ms' : '—'} (${esc(ev.prompt_tokens ?? '—')} / ${esc(ev.completion_tokens ?? '—')})</span></div>
        `;

        const errSec = document.getElementById('m-error-section');
        if (ev.error) {
          errSec.style.display = 'block';
          document.getElementById('m-error-box').textContent = ev.error;
        } else {
          errSec.style.display = 'none';
        }

        document.getElementById('m-input-box').textContent = formatJsonOrText(ev.input_payload);
        document.getElementById('m-output-box').textContent = formatJsonOrText(ev.output_payload);
        document.getElementById('m-metadata-box').textContent = JSON.stringify(ev.metadata || {}, null, 2);
        eventModal.classList.add('open');
      }

      function switchTab(tab) {
        tabEvents.classList.toggle('active', tab === 'events');
        tabTraces.classList.toggle('active', tab === 'traces');
        tabDataChanges.classList.toggle('active', tab === 'data_changes');
        viewEvents.style.display = tab === 'events' ? 'block' : 'none';
        viewTraces.style.display = tab === 'traces' ? 'block' : 'none';
        viewDataChanges.style.display = tab === 'data_changes' ? 'block' : 'none';
        filterBar.style.display = tab === 'events' ? 'flex' : 'none';
        dcFilterBar.style.display = tab === 'data_changes' ? 'flex' : 'none';

        if (tab === 'events') loadEvents();
        else if (tab === 'traces') loadTraces();
        else if (tab === 'data_changes') loadDataChanges();
      }

      tabEvents.addEventListener('click', () => switchTab('events'));
      tabTraces.addEventListener('click', () => switchTab('traces'));
      tabDataChanges.addEventListener('click', () => switchTab('data_changes'));
      document.getElementById('btn-refresh').addEventListener('click', () => {
        if (viewEvents.style.display !== 'none') loadEvents();
        else if (viewTraces.style.display !== 'none') loadTraces();
        else loadDataChanges();
      });
      document.getElementById('btn-apply').addEventListener('click', loadEvents);
      document.getElementById('btn-clear').addEventListener('click', () => {
        ['f-type','f-component','f-model','f-status','f-trace','f-start','f-end','f-search'].forEach(id => {
          document.getElementById(id).value = '';
        });
        loadEvents();
      });
      document.getElementById('btn-dc-apply').addEventListener('click', loadDataChanges);
      document.getElementById('btn-dc-clear').addEventListener('click', () => {
        ['dc-store','dc-operation','dc-actor','dc-trace'].forEach(id => {
          document.getElementById(id).value = '';
        });
        loadDataChanges();
      });
      document.getElementById('btn-close-timeline').addEventListener('click', () => {
        tlContainer.style.display = 'none';
      });
      document.getElementById('btn-close-modal').addEventListener('click', () => {
        eventModal.classList.remove('open');
      });
      window.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') eventModal.classList.remove('open');
      });

      loadEvents();
      setInterval(() => {
        if (!eventModal.classList.contains('open')) {
          if (viewEvents.style.display !== 'none') loadEvents();
          else if (viewTraces.style.display !== 'none') loadTraces();
          else loadDataChanges();
        }
      }, 3000);
    })();
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def serve_viewer_ui() -> HTMLResponse:
    """Serves the single-page observability viewer UI (no external CDN dependencies)."""
    return HTMLResponse(content=VIEWER_HTML)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=8101,
        log_level="info",
    )
