"""Standalone read-only Knowledge Graph Viewer on 127.0.0.1:8102.

IMPORTANT:
- Launched ONLY via explicit command: `python -m graph.viz`
- Must NEVER be imported or started by the main pipeline or web backend.
- Connects to `data/graph.db` in read-only mode (`?mode=ro`).
- Renders an interactive Force-Directed Graph using 100% locally vendored/inline
  JavaScript and HTML5 Canvas (zero external CDNs).
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse

from graph.store import ALLOWED_NODE_TYPES, ALLOWED_RELATIONS, get_graph_db_path
from observability.logger import get_db_path as get_logs_db_path

REPO_ROOT = Path(__file__).resolve().parents[2]
WEBAPP_DB_PATH = REPO_ROOT / "pdf-qa-webapp" / "backend" / "data" / "webapp.db"

app = FastAPI(
    title="ZongoVita Knowledge Graph Viewer",
    description="Read-only force-directed graph explorer for data/graph.db",
    version="1.0.0",
)


def _connect_graph_ro() -> Optional[sqlite3.Connection]:
    db_path = get_graph_db_path()
    if not db_path.is_file():
        return None
    uri = f"file:{db_path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        return None


def _read_data_change_summary() -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    """Reads last_cleared info and the last 20 data_change events from logs.db (read-only)."""
    logs_path = get_logs_db_path()
    if not logs_path.is_file():
        return None, []
    try:
        conn = sqlite3.connect(f"file:{logs_path}?mode=ro", uri=True, timeout=3.0)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT event_id, timestamp, trace_id, component, status, metadata_json
            FROM events
            WHERE event_type = 'data_change'
            ORDER BY timestamp DESC, rowid DESC
            LIMIT 20
            """
        ).fetchall()

        history: list[dict[str, Any]] = []
        last_cleared: Optional[dict[str, Any]] = None

        for r in rows:
            try:
                meta = json.loads(r["metadata_json"] or "{}")
            except Exception:
                meta = {}
            item = {
                "event_id": r["event_id"],
                "timestamp": r["timestamp"],
                "trace_id": r["trace_id"],
                "component": r["component"],
                "status": r["status"],
                "store": meta.get("store", ""),
                "operation": meta.get("operation", ""),
                "actor": meta.get("actor", ""),
                "reason": meta.get("reason"),
                "count_before": meta.get("count_before", 0),
                "count_after": meta.get("count_after", 0),
                "delta": meta.get("delta", 0),
                "affected_count": meta.get("affected_count", 0),
            }
            history.append(item)
            if last_cleared is None and item["operation"] in ("clear", "clear_all"):
                last_cleared = {
                    "timestamp": item["timestamp"],
                    "actor": item["actor"] or "unknown",
                    "reason": item["reason"],
                }

        if last_cleared is None:
            clear_rows = conn.execute(
                """
                SELECT timestamp, metadata_json
                FROM events
                WHERE event_type = 'data_change'
                  AND metadata_json LIKE '%"clear%'
                ORDER BY timestamp DESC, rowid DESC
                LIMIT 10
                """
            ).fetchall()
            for cr in clear_rows:
                try:
                    cmeta = json.loads(cr["metadata_json"] or "{}")
                except Exception:
                    cmeta = {}
                if cmeta.get("operation") in ("clear", "clear_all"):
                    last_cleared = {
                        "timestamp": cr["timestamp"],
                        "actor": cmeta.get("actor") or "unknown",
                        "reason": cmeta.get("reason"),
                    }
                    break

        conn.close()
        return last_cleared, history
    except Exception:
        return None, []


def _lookup_webapp_chunk_text(chunk_id: str) -> Optional[str]:
    """Optional fallback to read chunk text from webapp.db if not in chunk_sources."""
    db_file = Path(os.environ.get("WEBAPP_DB_PATH", str(WEBAPP_DB_PATH)))
    if not db_file.is_file():
        return None
    try:
        conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT content FROM chunks WHERE chunk_id = ?", (chunk_id,)
        ).fetchone()
        conn.close()
        return row["content"] if row else None
    except Exception:
        return None


@app.get("/graph")
def get_graph_data(
    doc_id: Optional[str] = Query(None, description="Filter by document ID"),
    node_type: Optional[str] = Query(None, description="Filter by node type"),
    relation: Optional[str] = Query(None, description="Filter by edge relation"),
    q: Optional[str] = Query(None, description="Search node canonical name or aliases"),
    include_inactive: bool = Query(False, description="Include superseded/inactive edges"),
) -> dict[str, Any]:
    """Returns filtered nodes, edges, available filter options, last_cleared, and change_history."""
    last_cleared, change_history = _read_data_change_summary()
    conn = _connect_graph_ro()
    if conn is None:
        return {
            "nodes": [],
            "edges": [],
            "last_cleared": last_cleared,
            "change_history": change_history,
            "filters": {
                "docs": [],
                "node_types": list(ALLOWED_NODE_TYPES),
                "relations": list(ALLOWED_RELATIONS),
            },
        }

    try:
        # Available doc_ids
        doc_rows = conn.execute(
            "SELECT DISTINCT doc_id FROM edges ORDER BY doc_id ASC"
        ).fetchall()
        available_docs = [r["doc_id"] for r in doc_rows if r["doc_id"]]

        # Build edge query first
        edge_clauses: list[str] = []
        edge_params: list[Any] = []

        if not include_inactive:
            edge_clauses.append("e.active = 1")
        if doc_id:
            edge_clauses.append("e.doc_id = ?")
            edge_params.append(doc_id)
        if relation:
            edge_clauses.append("e.relation = ?")
            edge_params.append(relation)

        edge_where = f"WHERE {' AND '.join(edge_clauses)}" if edge_clauses else ""
        edge_rows = conn.execute(
            f"""
            SELECT
                e.*,
                s.canonical_name AS src_name,
                s.type AS src_type,
                d.canonical_name AS dst_name,
                d.type AS dst_type,
                cs.content AS chunk_text
            FROM edges e
            JOIN nodes s ON e.src_node_id = s.node_id
            JOIN nodes d ON e.dst_node_id = d.node_id
            LEFT JOIN chunk_sources cs ON e.chunk_id = cs.chunk_id
            {edge_where}
            ORDER BY e.doc_id ASC, e.page ASC
            """,
            edge_params,
        ).fetchall()

        edges: list[dict[str, Any]] = []
        for r in edge_rows:
            ed = dict(r)
            ed["active"] = bool(ed.get("active", 1))
            if not ed.get("chunk_text"):
                ed["chunk_text"] = _lookup_webapp_chunk_text(ed["chunk_id"]) or ""
            edges.append(ed)

        # Fetch all nodes
        node_rows = conn.execute(
            "SELECT * FROM nodes ORDER BY canonical_name ASC"
        ).fetchall()
        all_nodes: dict[str, dict[str, Any]] = {}
        for r in node_rows:
            nd = dict(r)
            try:
                nd["aliases"] = json.loads(nd.get("aliases_json") or "[]")
            except Exception:
                nd["aliases"] = []
            all_nodes[nd["node_id"]] = nd

        # Apply node_type and search filters
        search_lower = q.strip().lower() if q else ""

        def _node_matches(nd: dict[str, Any]) -> bool:
            if node_type and nd["type"] != node_type:
                return False
            if search_lower:
                in_canon = search_lower in nd["canonical_name"].lower()
                in_alias = any(search_lower in a.lower() for a in nd.get("aliases", []))
                if not (in_canon or in_alias):
                    return False
            return True

        if node_type or search_lower:
            matching_ids = {nid for nid, nd in all_nodes.items() if _node_matches(nd)}
            # Keep edges where at least one endpoint matches, and include both endpoints so context is visible
            filtered_edges = [
                e
                for e in edges
                if e["src_node_id"] in matching_ids or e["dst_node_id"] in matching_ids
            ]
            connected_ids = set(matching_ids)
            for e in filtered_edges:
                connected_ids.add(e["src_node_id"])
                connected_ids.add(e["dst_node_id"])
            # If doc_id or relation is also active, restrict nodes to those participating in filtered_edges
            if doc_id or relation:
                edge_endpoint_ids = {e["src_node_id"] for e in filtered_edges} | {
                    e["dst_node_id"] for e in filtered_edges
                }
                connected_ids &= edge_endpoint_ids
            edges = filtered_edges
            nodes = [all_nodes[nid] for nid in connected_ids if nid in all_nodes]
        else:
            if doc_id or relation or not include_inactive:
                endpoint_ids = {e["src_node_id"] for e in edges} | {
                    e["dst_node_id"] for e in edges
                }
                # If no filters are set and edges exist, show endpoint nodes; if no edges exist, show all nodes
                if endpoint_ids or doc_id or relation:
                    nodes = [all_nodes[nid] for nid in endpoint_ids if nid in all_nodes]
                else:
                    nodes = list(all_nodes.values())
            else:
                nodes = list(all_nodes.values())

        return {
            "nodes": nodes,
            "edges": edges,
            "last_cleared": last_cleared,
            "change_history": change_history,
            "filters": {
                "docs": available_docs,
                "node_types": list(ALLOWED_NODE_TYPES),
                "relations": list(ALLOWED_RELATIONS),
            },
        }
    except sqlite3.OperationalError:
        return {
            "nodes": [],
            "edges": [],
            "last_cleared": last_cleared,
            "change_history": change_history,
            "filters": {
                "docs": [],
                "node_types": list(ALLOWED_NODE_TYPES),
                "relations": list(ALLOWED_RELATIONS),
            },
        }
    finally:
        conn.close()


@app.get("/nodes/{node_id}")
def get_node_detail(
    node_id: str,
    include_inactive: bool = Query(True, description="Include inactive/superseded edges"),
) -> dict[str, Any]:
    """Returns a single node along with all incoming/outgoing edges and source chunk text."""
    conn = _connect_graph_ro()
    if conn is None:
        raise HTTPException(status_code=404, detail="Graph database not found.")

    try:
        row = conn.execute(
            "SELECT * FROM nodes WHERE node_id = ?", (node_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Node '{node_id}' not found.")

        node = dict(row)
        try:
            node["aliases"] = json.loads(node.get("aliases_json") or "[]")
        except Exception:
            node["aliases"] = []

        active_sql = "" if include_inactive else "AND e.active = 1"
        edge_rows = conn.execute(
            f"""
            SELECT
                e.*,
                s.canonical_name AS src_name,
                s.type AS src_type,
                d.canonical_name AS dst_name,
                d.type AS dst_type,
                cs.content AS chunk_text
            FROM edges e
            JOIN nodes s ON e.src_node_id = s.node_id
            JOIN nodes d ON e.dst_node_id = d.node_id
            LEFT JOIN chunk_sources cs ON e.chunk_id = cs.chunk_id
            WHERE (e.src_node_id = ? OR e.dst_node_id = ?) {active_sql}
            ORDER BY e.active DESC, e.doc_id ASC, e.page ASC
            """,
            (node_id, node_id),
        ).fetchall()

        edges: list[dict[str, Any]] = []
        for er in edge_rows:
            ed = dict(er)
            ed["active"] = bool(ed.get("active", 1))
            if not ed.get("chunk_text"):
                ed["chunk_text"] = _lookup_webapp_chunk_text(ed["chunk_id"]) or ""
            edges.append(ed)

        return {"node": node, "edges": edges}
    finally:
        conn.close()


INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>ZongoVita Knowledge Graph Explorer</title>
<style>
  :root {
    --bg: #0b0f19;
    --panel: #111827;
    --panel-alt: #1f2937;
    --border: #374151;
    --text: #f3f4f6;
    --muted: #9ca3af;
    --accent: #38bdf8;
    --ok: #10b981;
    --warn: #f59e0b;
    --danger: #ef4444;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    height: 100vh;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  header {
    background: var(--panel);
    border-bottom: 1px solid var(--border);
    padding: 10px 18px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    font-weight: 700;
    font-size: 16px;
    color: var(--accent);
    flex-wrap: wrap;
  }
  .last-cleared-pill {
    font-size: 11.5px;
    font-weight: 500;
    color: #fca5a5;
    background: rgba(239, 68, 68, 0.14);
    border: 1px solid rgba(239, 68, 68, 0.35);
    padding: 2px 8px;
    border-radius: 999px;
    display: none;
  }
  .controls {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }
  input, select, button {
    background: var(--panel-alt);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 13px;
  }
  input:focus, select:focus {
    outline: none;
    border-color: var(--accent);
  }
  button {
    cursor: pointer;
    font-weight: 600;
    transition: background 0.15s;
  }
  button:hover { background: #374151; }
  .workspace {
    flex: 1;
    display: flex;
    overflow: hidden;
    position: relative;
  }
  .canvas-wrap {
    flex: 1;
    position: relative;
    overflow: hidden;
  }
  canvas {
    width: 100%;
    height: 100%;
    display: block;
    cursor: grab;
  }
  canvas:active { cursor: grabbing; }
  .empty-state {
    position: absolute;
    inset: 0;
    display: none;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    pointer-events: none;
    text-align: center;
    padding: 24px;
    color: var(--muted);
  }
  .empty-state.visible {
    display: flex;
  }
  .empty-state-box {
    background: rgba(17, 24, 39, 0.88);
    border: 1px dashed var(--border);
    border-radius: 12px;
    padding: 24px 32px;
    max-width: 420px;
  }
  .legend {
    position: absolute;
    bottom: 16px;
    left: 16px;
    background: rgba(17, 24, 39, 0.9);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 14px;
    font-size: 12px;
    display: flex;
    gap: 12px;
    flex-wrap: wrap;
    pointer-events: none;
  }
  .legend-item {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .dot {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    display: inline-block;
  }
  .sidebar {
    width: 420px;
    background: var(--panel);
    border-left: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .sidebar-header {
    padding: 14px 16px;
    border-bottom: 1px solid var(--border);
  }
  .sidebar-body {
    flex: 1;
    overflow-y: auto;
    padding: 14px 16px;
    border-bottom: 1px solid var(--border);
  }
  .history-panel {
    height: 250px;
    display: flex;
    flex-direction: column;
    background: #0e1422;
    overflow: hidden;
  }
  .history-header {
    padding: 10px 16px;
    border-bottom: 1px solid var(--border);
    font-size: 12px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted);
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .history-body {
    flex: 1;
    overflow-y: auto;
    padding: 10px 16px;
  }
  .history-item {
    font-size: 11.5px;
    padding: 7px 0;
    border-bottom: 1px solid rgba(55, 65, 81, 0.5);
  }
  .history-item:last-child { border-bottom: none; }
  .badge {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
  }
  .status-verified { background: rgba(16, 185, 129, 0.2); color: #34d399; border: 1px solid #059669; }
  .status-pending { background: rgba(56, 189, 248, 0.2); color: #7dd3fc; border: 1px solid #0284c7; }
  .status-unverified { background: rgba(245, 158, 11, 0.2); color: #fbbf24; border: 1px solid #d97706; }
  .status-superseded { background: rgba(156, 163, 175, 0.2); color: #9ca3af; border: 1px solid #4b5563; }
  .edge-card {
    background: var(--panel-alt);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
    margin-bottom: 12px;
  }
  .edge-triple {
    font-size: 13px;
    font-weight: 600;
    margin-bottom: 6px;
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }
  .edge-rel {
    color: var(--accent);
    font-family: monospace;
    background: rgba(56, 189, 248, 0.12);
    padding: 1px 6px;
    border-radius: 4px;
  }
  .edge-meta {
    font-size: 11px;
    color: var(--muted);
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 8px;
    gap: 6px;
    flex-wrap: wrap;
  }
  .chunk-box {
    font-size: 12px;
    line-height: 1.45;
    color: #d1d5db;
    background: rgba(11, 15, 25, 0.7);
    border-left: 3px solid var(--accent);
    padding: 8px 10px;
    border-radius: 4px;
    max-height: 160px;
    overflow-y: auto;
    white-space: pre-wrap;
  }
  .alias-list {
    margin-top: 6px;
    font-size: 12px;
    color: var(--muted);
  }
  .stats-pill {
    font-size: 12px;
    color: var(--muted);
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <span>ZongoVita Knowledge Graph</span>
    <span class="stats-pill" id="statsPill">0 nodes · 0 edges</span>
    <span class="last-cleared-pill" id="lastClearedBanner"></span>
  </div>
  <div class="controls">
    <input type="text" id="searchInput" placeholder="Search entity or alias..." />
    <select id="docFilter"><option value="">All Documents</option></select>
    <select id="typeFilter"><option value="">All Node Types</option></select>
    <select id="relFilter"><option value="">All Relations</option></select>
    <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:4px;">
      <input type="checkbox" id="inactiveToggle" /> Show Inactive
    </label>
    <button id="refreshBtn" type="button">Refresh</button>
    <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:4px;">
      <input type="checkbox" id="autoRefreshToggle" /> Auto-refresh (5s)
    </label>
    <button id="resetBtn" type="button">Reset View</button>
  </div>
</header>

<div class="workspace">
  <div class="canvas-wrap">
    <canvas id="graphCanvas"></canvas>
    <div class="empty-state" id="emptyStateOverlay">
      <div class="empty-state-box">
        <div style="font-size:15px;font-weight:700;color:var(--text);margin-bottom:6px;">Knowledge Graph is Empty</div>
        <div style="font-size:12.5px;line-height:1.5;">0 nodes and 0 edges are currently indexed. Upload and index a document to populate entities and relationships.</div>
      </div>
    </div>
    <div class="legend" id="legendBox"></div>
  </div>
  <aside class="sidebar">
    <div class="sidebar-header" id="sidebarHeader">
      <div style="font-weight:700;font-size:15px;">Node Inspector</div>
      <div style="font-size:12px;color:var(--muted);margin-top:4px;">
        Click any node in the graph to inspect its edges, verification status, and source chunk citations.
      </div>
    </div>
    <div class="sidebar-body" id="sidebarBody"></div>
    <div class="history-panel">
      <div class="history-header">
        <span>Change History (Last 20)</span>
        <span id="historyCountLabel">0 events</span>
      </div>
      <div class="history-body" id="changeHistoryList"></div>
    </div>
  </aside>
</div>

<script>
(function() {
  const TYPE_COLORS = {
    equipment: "#38bdf8",
    component: "#a78bfa",
    parameter: "#34d399",
    failure_mode: "#f87171",
    process: "#fbbf24",
    utility: "#f472b6"
  };

  const legendBox = document.getElementById("legendBox");
  Object.entries(TYPE_COLORS).forEach(([type, color]) => {
    const el = document.createElement("div");
    el.className = "legend-item";
    el.innerHTML = `<span class="dot" style="background:${color}"></span><span>${type}</span>`;
    legendBox.appendChild(el);
  });

  const canvas = document.getElementById("graphCanvas");
  const ctx = canvas.getContext("2d");

  let nodes = [];
  let edges = [];
  let nodeMap = new Map();
  let selectedNodeId = null;
  let hoveredNodeId = null;
  let draggingNode = null;
  let isPanning = false;
  let panStart = { x: 0, y: 0 };
  let camera = { x: 0, y: 0, zoom: 1.0 };
  let filtersInitialized = false;

  function resizeCanvas() {
    canvas.width = canvas.parentElement.clientWidth * window.devicePixelRatio;
    canvas.height = canvas.parentElement.clientHeight * window.devicePixelRatio;
    ctx.setTransform(window.devicePixelRatio, 0, 0, window.devicePixelRatio, 0, 0);
  }
  window.addEventListener("resize", resizeCanvas);
  resizeCanvas();

  function renderChangeHistory(history, lastCleared) {
    const banner = document.getElementById("lastClearedBanner");
    if (lastCleared && lastCleared.timestamp) {
      banner.textContent = `Last cleared ${lastCleared.timestamp} by ${lastCleared.actor || "unknown"}`;
      banner.style.display = "inline-block";
    } else {
      banner.style.display = "none";
      banner.textContent = "";
    }

    const listEl = document.getElementById("changeHistoryList");
    const countEl = document.getElementById("historyCountLabel");
    const items = history || [];
    countEl.textContent = `${items.length} event${items.length === 1 ? "" : "s"}`;

    if (items.length === 0) {
      listEl.innerHTML = `<div style="font-size:12px;color:var(--muted);padding:8px 0;">No data_change events recorded yet.</div>`;
      return;
    }

    listEl.innerHTML = items.map(ev => {
      const deltaNum = Number(ev.delta) || 0;
      const deltaStr = (deltaNum > 0 ? "+" : "") + deltaNum;
      return `
        <div class="history-item">
          <div style="display:flex;justify-content:space-between;gap:6px;">
            <strong style="color:var(--accent);font-family:monospace;">${escapeHtml(ev.store)} · ${escapeHtml(ev.operation)}</strong>
            <span style="color:var(--muted);font-family:monospace;font-size:10.5px;">${escapeHtml((ev.timestamp || "").slice(0, 19))}</span>
          </div>
          <div style="display:flex;justify-content:space-between;color:var(--muted);margin-top:2px;">
            <span>actor: ${escapeHtml(ev.actor || "—")}</span>
            <span style="font-family:monospace;">${escapeHtml(ev.count_before)} → ${escapeHtml(ev.count_after)} (${escapeHtml(deltaStr)})</span>
          </div>
        </div>
      `;
    }).join("");
  }

  async function loadGraph() {
    const params = new URLSearchParams();
    const docVal = document.getElementById("docFilter").value;
    const typeVal = document.getElementById("typeFilter").value;
    const relVal = document.getElementById("relFilter").value;
    const qVal = document.getElementById("searchInput").value.trim();
    const inact = document.getElementById("inactiveToggle").checked;

    if (docVal) params.set("doc_id", docVal);
    if (typeVal) params.set("node_type", typeVal);
    if (relVal) params.set("relation", relVal);
    if (qVal) params.set("q", qVal);
    if (inact) params.set("include_inactive", "true");

    const res = await fetch("/graph?" + params.toString());
    const data = await res.json();

    renderChangeHistory(data.change_history || [], data.last_cleared || null);

    if (data.filters) {
      const docSel = document.getElementById("docFilter");
      const currentDoc = docSel.value;
      docSel.innerHTML = '<option value="">All Documents</option>';
      (data.filters.docs || []).forEach(d => {
        const opt = document.createElement("option");
        opt.value = d; opt.textContent = d;
        if (d === currentDoc) opt.selected = true;
        docSel.appendChild(opt);
      });
      if (!filtersInitialized) {
        filtersInitialized = true;
        const typeSel = document.getElementById("typeFilter");
        (data.filters.node_types || []).forEach(t => {
          const opt = document.createElement("option");
          opt.value = t; opt.textContent = t;
          typeSel.appendChild(opt);
        });
        const relSel = document.getElementById("relFilter");
        (data.filters.relations || []).forEach(r => {
          const opt = document.createElement("option");
          opt.value = r; opt.textContent = r;
          relSel.appendChild(opt);
        });
      }
    }

    const w = canvas.parentElement.clientWidth;
    const h = canvas.parentElement.clientHeight;
    const oldPos = new Map(nodes.map(n => [n.node_id, { x: n.x, y: n.y }]));

    nodes = (data.nodes || []).map((n, i) => {
      const prev = oldPos.get(n.node_id);
      const angle = (2 * Math.PI * i) / Math.max(1, data.nodes.length);
      const radius = Math.min(w, h) * 0.32;
      return {
        ...n,
        x: prev ? prev.x : w / 2 + Math.cos(angle) * radius + (Math.random() - 0.5) * 30,
        y: prev ? prev.y : h / 2 + Math.sin(angle) * radius + (Math.random() - 0.5) * 30,
        vx: 0,
        vy: 0
      };
    });

    nodeMap = new Map(nodes.map(n => [n.node_id, n]));
    edges = (data.edges || []).filter(e => nodeMap.has(e.src_node_id) && nodeMap.has(e.dst_node_id));

    const emptyOverlay = document.getElementById("emptyStateOverlay");
    if (nodes.length === 0) {
      emptyOverlay.classList.add("visible");
    } else {
      emptyOverlay.classList.remove("visible");
    }

    if (selectedNodeId && !nodeMap.has(selectedNodeId)) {
      selectedNodeId = null;
      document.getElementById("sidebarHeader").innerHTML = `
        <div style="font-weight:700;font-size:15px;">Node Inspector</div>
        <div style="font-size:12px;color:var(--muted);margin-top:4px;">
          Click any node in the graph to inspect its edges, verification status, and source chunk citations.
        </div>
      `;
      document.getElementById("sidebarBody").innerHTML = "";
    }

    document.getElementById("statsPill").textContent = `${nodes.length} nodes · ${edges.length} edges`;
  }

  function stepPhysics() {
    const w = canvas.parentElement.clientWidth;
    const h = canvas.parentElement.clientHeight;
    const repulsion = 2800;
    const springLength = 135;
    const springK = 0.035;
    const centerPull = 0.004;

    for (let i = 0; i < nodes.length; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < nodes.length; j++) {
        const b = nodes[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let distSq = dx * dx + dy * dy + 1;
        let dist = Math.sqrt(distSq);
        let force = repulsion / distSq;
        let fx = (dx / dist) * force;
        let fy = (dy / dist) * force;
        a.vx -= fx; a.vy -= fy;
        b.vx += fx; b.vy += fy;
      }
    }

    for (const e of edges) {
      const s = nodeMap.get(e.src_node_id);
      const d = nodeMap.get(e.dst_node_id);
      if (!s || !d) continue;
      let dx = d.x - s.x;
      let dy = d.y - s.y;
      let dist = Math.sqrt(dx * dx + dy * dy) || 1;
      let disp = dist - springLength;
      let fx = (dx / dist) * disp * springK;
      let fy = (dy / dist) * disp * springK;
      s.vx += fx; s.vy += fy;
      d.vx -= fx; d.vy -= fy;
    }

    for (const n of nodes) {
      if (draggingNode && draggingNode.node_id === n.node_id) {
        n.vx = 0; n.vy = 0;
        continue;
      }
      n.vx += (w / 2 - n.x) * centerPull;
      n.vy += (h / 2 - n.y) * centerPull;
      n.vx *= 0.82;
      n.vy *= 0.82;
      n.x += Math.max(-8, Math.min(8, n.vx));
      n.y += Math.max(-8, Math.min(8, n.vy));
    }
  }

  function draw() {
    const w = canvas.parentElement.clientWidth;
    const h = canvas.parentElement.clientHeight;
    ctx.clearRect(0, 0, w, h);

    ctx.save();
    ctx.translate(camera.x, camera.y);
    ctx.scale(camera.zoom, camera.zoom);

    // Draw edges
    for (const e of edges) {
      const s = nodeMap.get(e.src_node_id);
      const d = nodeMap.get(e.dst_node_id);
      if (!s || !d) continue;

      const isHighlighted = selectedNodeId && (e.src_node_id === selectedNodeId || e.dst_node_id === selectedNodeId);
      ctx.save();
      if (!e.active || e.verification_status === "unverified") {
        ctx.setLineDash([5, 4]);
      }
      ctx.strokeStyle = isHighlighted ? "#38bdf8" : (e.active ? "#4b5563" : "#374151");
      ctx.lineWidth = isHighlighted ? 2.2 : 1.2;

      ctx.beginPath();
      ctx.moveTo(s.x, s.y);
      ctx.lineTo(d.x, d.y);
      ctx.stroke();

      // Arrowhead
      const angle = Math.atan2(d.y - s.y, d.x - s.x);
      const targetR = 16;
      const ax = d.x - Math.cos(angle) * targetR;
      const ay = d.y - Math.sin(angle) * targetR;
      ctx.beginPath();
      ctx.moveTo(ax, ay);
      ctx.lineTo(ax - 8 * Math.cos(angle - Math.PI / 6), ay - 8 * Math.sin(angle - Math.PI / 6));
      ctx.lineTo(ax - 8 * Math.cos(angle + Math.PI / 6), ay - 8 * Math.sin(angle + Math.PI / 6));
      ctx.closePath();
      ctx.fillStyle = ctx.strokeStyle;
      ctx.fill();

      // Relation label
      const mx = (s.x + d.x) / 2;
      const my = (s.y + d.y) / 2;
      ctx.font = "10px monospace";
      ctx.fillStyle = isHighlighted ? "#e0f2fe" : "#9ca3af";
      ctx.textAlign = "center";
      ctx.fillText(e.relation, mx, my - 4);
      ctx.restore();
    }

    // Draw nodes
    for (const n of nodes) {
      const r = n.node_id === selectedNodeId ? 15 : 12;
      const color = TYPE_COLORS[n.type] || "#9ca3af";

      ctx.beginPath();
      ctx.arc(n.x, n.y, r, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();

      if (n.node_id === selectedNodeId || n.node_id === hoveredNodeId) {
        ctx.lineWidth = 3;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();
      }

      ctx.font = "600 12px sans-serif";
      ctx.fillStyle = "#f9fafb";
      ctx.textAlign = "center";
      ctx.fillText(n.canonical_name, n.x, n.y + r + 14);
    }

    ctx.restore();
  }

  function loop() {
    stepPhysics();
    draw();
    requestAnimationFrame(loop);
  }

  function screenToWorld(sx, sy) {
    return {
      x: (sx - camera.x) / camera.zoom,
      y: (sy - camera.y) / camera.zoom
    };
  }

  function findNodeAt(sx, sy) {
    const pt = screenToWorld(sx, sy);
    for (let i = nodes.length - 1; i >= 0; i--) {
      const n = nodes[i];
      const dx = pt.x - n.x;
      const dy = pt.y - n.y;
      if (dx * dx + dy * dy <= 18 * 18) return n;
    }
    return null;
  }

  async function selectNode(node) {
    if (!node) return;
    selectedNodeId = node.node_id;
    const res = await fetch("/nodes/" + encodeURIComponent(node.node_id));
    if (!res.ok) return;
    const data = await res.json();
    const nd = data.node;
    const nodeEdges = data.edges || [];

    const color = TYPE_COLORS[nd.type] || "#9ca3af";
    const aliases = (nd.aliases || []).join(", ");

    document.getElementById("sidebarHeader").innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
        <div style="font-weight:700;font-size:16px;">${escapeHtml(nd.canonical_name)}</div>
        <span class="badge" style="background:${color}22;color:${color};border:1px solid ${color}">${escapeHtml(nd.type)}</span>
      </div>
      <div class="alias-list"><strong>Aliases:</strong> ${escapeHtml(aliases || "—")}</div>
      <div style="font-size:12px;color:var(--muted);margin-top:6px;">${nodeEdges.length} connected edge(s)</div>
    `;

    const body = document.getElementById("sidebarBody");
    body.innerHTML = "";
    nodeEdges.forEach(e => {
      const statusClass = "status-" + (e.active ? (e.verification_status || "pending") : "superseded");
      const statusLabel = e.active ? (e.verification_status || "pending") : "inactive / superseded";
      const card = document.createElement("div");
      card.className = "edge-card";
      card.innerHTML = `
        <div class="edge-triple">
          <span>${escapeHtml(e.src_name)}</span>
          <span class="edge-rel">→ ${escapeHtml(e.relation)} →</span>
          <span>${escapeHtml(e.dst_name)}</span>
        </div>
        <div class="edge-meta">
          <span>📄 <strong>${escapeHtml(e.doc_id)}</strong> · Page ${e.page}</span>
          <span class="badge ${statusClass}">${escapeHtml(statusLabel)}</span>
        </div>
        <div class="chunk-box">${escapeHtml(e.chunk_text || "(Source chunk text unavailable)")}</div>
      `;
      body.appendChild(card);
    });
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  canvas.addEventListener("mousedown", e => {
    const rect = canvas.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    const hit = findNodeAt(sx, sy);
    if (hit) {
      draggingNode = hit;
      selectNode(hit);
    } else {
      isPanning = true;
      panStart = { x: e.clientX - camera.x, y: e.clientY - camera.y };
    }
  });

  window.addEventListener("mousemove", e => {
    const rect = canvas.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    if (draggingNode) {
      const pt = screenToWorld(sx, sy);
      draggingNode.x = pt.x;
      draggingNode.y = pt.y;
    } else if (isPanning) {
      camera.x = e.clientX - panStart.x;
      camera.y = e.clientY - panStart.y;
    } else {
      const hit = findNodeAt(sx, sy);
      hoveredNodeId = hit ? hit.node_id : null;
    }
  });

  window.addEventListener("mouseup", () => {
    draggingNode = null;
    isPanning = false;
  });

  canvas.addEventListener("wheel", e => {
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.1 : 0.9;
    camera.zoom = Math.max(0.25, Math.min(3.5, camera.zoom * factor));
  }, { passive: false });

  ["docFilter", "typeFilter", "relFilter", "inactiveToggle"].forEach(id => {
    document.getElementById(id).addEventListener("change", loadGraph);
  });
  let searchTimer = null;
  document.getElementById("searchInput").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadGraph, 200);
  });
  document.getElementById("refreshBtn").addEventListener("click", loadGraph);
  document.getElementById("resetBtn").addEventListener("click", () => {
    camera = { x: 0, y: 0, zoom: 1.0 };
    document.getElementById("docFilter").value = "";
    document.getElementById("typeFilter").value = "";
    document.getElementById("relFilter").value = "";
    document.getElementById("searchInput").value = "";
    document.getElementById("inactiveToggle").checked = false;
    loadGraph();
  });

  loadGraph().then(() => requestAnimationFrame(loop));
  setInterval(() => {
    const autoToggle = document.getElementById("autoRefreshToggle");
    if (autoToggle && autoToggle.checked && !draggingNode && !isPanning) {
      loadGraph();
    }
  }, 5000);
})();
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def viewer_index() -> HTMLResponse:
    """Serves the self-contained Force-Directed Knowledge Graph viewer UI."""
    return HTMLResponse(content=INDEX_HTML)


def main() -> None:
    """Entrypoint when invoked explicitly via `python -m graph.viz`."""
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8102, log_level="info")


if __name__ == "__main__":
    main()
