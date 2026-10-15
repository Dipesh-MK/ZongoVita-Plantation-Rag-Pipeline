"""Standalone read-only Live State and Memory Viewer on 127.0.0.1:8103.

Launched via CLI:
    python -m state_viewer --port 8103

Features:
- Strictly read-only mode (sqlite mode=ro)
- SSE stream polling PRAGMA data_version ~1/sec with Pause/Resume toggle
- 6 interactive panels: State, Ledgers, Scope Map, Memory Packet, Context Inspector, Chunk Meta
- Plain links to Log Viewer (8101) and KG Viewer (8102)
- Zero external CDN dependencies (vendored CSS/JS, 100% self-contained)
- Never imported by the main app; clear error message if port is already bound
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sqlite3
import sys
from pathlib import Path
from typing import Any, AsyncGenerator, Optional

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from config.settings import STATE_DB_PATH


app = FastAPI(
    title="ZongoVita Live State & Memory Viewer",
    description="Read-only SQLite WAL live conversation state and memory viewer",
    version="1.0.0",
)


def get_readonly_connection(db_path: Optional[Path] = None) -> Optional[sqlite3.Connection]:
    """Opens a strictly read-only SQLite connection to state.db."""
    target = Path(db_path or STATE_DB_PATH).resolve()
    if not target.is_file():
        return None
    uri = f"file:{target}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def get_data_version(db_path: Optional[Path] = None) -> int:
    """Returns PRAGMA data_version to detect commits efficiently."""
    conn = get_readonly_connection(db_path)
    if not conn:
        return 0
    try:
        row = conn.execute("PRAGMA data_version;").fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def fetch_full_state_snapshot(db_path: Optional[Path] = None) -> dict[str, Any]:
    """Collects state across all tables for SSE and REST endpoints."""
    conn = get_readonly_connection(db_path)
    if not conn:
        return {
            "session_state": {"state": "idle", "active_ambiguity_group_id": None, "pending_clarification": None},
            "working_context": {},
            "pending_queue": [],
            "recent_turns": [],
            "answered_ledger": [],
            "flag_ledger": [],
            "scope_map": [],
            "recent_snapshots": [],
            "data_version": 0,
        }

    try:
        # Session State
        s_row = conn.execute("SELECT * FROM session_state ORDER BY updated_at DESC LIMIT 1;").fetchone()
        session_state = dict(s_row) if s_row else {"state": "idle"}

        # Working Context
        w_row = conn.execute("SELECT * FROM working_context ORDER BY updated_at DESC LIMIT 1;").fetchone()
        working_context = {}
        if w_row:
            working_context = {
                "session_id": w_row["session_id"],
                "active_domain": w_row["active_domain"],
                "active_machinery": w_row["active_machinery"],
                "key_terms": json.loads(w_row["key_terms_json"] or "[]"),
                "last_chunk_ids": json.loads(w_row["last_chunk_ids_json"] or "[]"),
                "linked_entity_ids": json.loads(w_row["linked_entity_ids_json"] or "[]"),
                "updated_at": w_row["updated_at"],
            }

        # Pending Queue
        p_rows = conn.execute("SELECT * FROM pending_queue ORDER BY queue_order ASC, id ASC;").fetchall()
        pending_queue = []
        for r in p_rows:
            pending_queue.append({
                "id": r["id"],
                "session_id": r["session_id"],
                "domain_id": r["domain_id"],
                "sub_question": r["sub_question"],
                "topic_phrase": r["topic_phrase"],
                "original_question": r["original_question"],
                "bridge_terms": json.loads(r["bridge_terms_json"] or "[]"),
                "queue_order": r["queue_order"],
            })

        # Recent Turns
        t_rows = conn.execute("SELECT * FROM turns ORDER BY timestamp DESC LIMIT 20;").fetchall()
        recent_turns = []
        for r in t_rows:
            recent_turns.append({
                "turn_id": r["turn_id"],
                "session_id": r["session_id"],
                "message_id": r["message_id"],
                "user_message": r["user_message"],
                "condensed_question": r["condensed_question"],
                "assistant_message": r["assistant_message"],
                "outcome_type": r["outcome_type"],
                "domains": json.loads(r["domains"] or "[]"),
                "machinery": json.loads(r["machinery"] or "[]"),
                "chunk_ids_cited": json.loads(r["chunk_ids_cited"] or "[]"),
                "timestamp": r["timestamp"],
            })

        # Answered Ledger
        a_rows = conn.execute("SELECT * FROM answered_ledger ORDER BY id DESC LIMIT 20;").fetchall()
        answered_ledger = []
        for r in a_rows:
            answered_ledger.append({
                "id": r["id"],
                "session_id": r["session_id"],
                "domain": r["domain"],
                "sub_question": r["sub_question"],
                "chunk_ids": json.loads(r["chunk_ids"] or "[]"),
                "machinery": json.loads(r["machinery"] or "[]"),
                "turn_id": r["turn_id"],
                "timestamp": r["timestamp"],
            })

        # Flag Ledger
        f_rows = conn.execute("SELECT * FROM flag_ledger ORDER BY id DESC LIMIT 25;").fetchall()
        flag_ledger = [dict(r) for r in f_rows]

        # Scope Map
        sm_rows = conn.execute("SELECT * FROM scope_map ORDER BY domain_id ASC;").fetchall()
        scope_map = []
        for r in sm_rows:
            scope_map.append({
                "domain_id": r["domain_id"],
                "machinery": json.loads(r["machinery_json"] or "[]"),
                "terms": json.loads(r["terms_json"] or "[]"),
                "chunk_count": r["chunk_count"],
                "needs_review": bool(r["needs_review"]),
                "updated_at": r["updated_at"],
            })

        # Recent Snapshots
        snap_rows = conn.execute("SELECT * FROM context_snapshots ORDER BY id DESC LIMIT 15;").fetchall()
        recent_snapshots = []
        for r in snap_rows:
            recent_snapshots.append({
                "id": r["id"],
                "session_id": r["session_id"],
                "turn_id": r["turn_id"],
                "call_type": r["call_type"],
                "messages": json.loads(r["messages_json"] or "[]"),
                "tokens": r["tokens"],
                "num_ctx": r["num_ctx"],
                "truncated": bool(r["truncated"]),
                "retrieved_chunks": json.loads(r["retrieved_chunks_json"] or "[]"),
                "graph_details": json.loads(r["graph_details_json"] or "{}"),
                "scope_decision": json.loads(r["scope_decision_json"] or "{}"),
                "flags": json.loads(r["flags_json"] or "[]"),
                "state_before": r["state_before"],
                "state_after": r["state_after"],
                "trace_id": r["trace_id"],
                "timestamp": r["timestamp"],
            })

        data_ver_row = conn.execute("PRAGMA data_version;").fetchone()
        data_ver = int(data_ver_row[0]) if data_ver_row else 0

        return {
            "session_state": session_state,
            "working_context": working_context,
            "pending_queue": pending_queue,
            "recent_turns": recent_turns,
            "answered_ledger": answered_ledger,
            "flag_ledger": flag_ledger,
            "scope_map": scope_map,
            "recent_snapshots": recent_snapshots,
            "data_version": data_ver,
        }
    finally:
        conn.close()


@app.get("/api/state")
async def get_state() -> dict[str, Any]:
    """Returns current state, working context, and pending queue."""
    snapshot = fetch_full_state_snapshot()
    return {
        "session_state": snapshot["session_state"],
        "working_context": snapshot["working_context"],
        "pending_queue": snapshot["pending_queue"],
    }


@app.get("/api/ledgers")
async def get_ledgers() -> dict[str, Any]:
    """Returns conversation turns, answered ledger, and flag ledger."""
    snapshot = fetch_full_state_snapshot()
    return {
        "turns": snapshot["recent_turns"],
        "answered_ledger": snapshot["answered_ledger"],
        "flag_ledger": snapshot["flag_ledger"],
    }


@app.get("/api/scope_map")
async def get_scope_map() -> dict[str, Any]:
    """Returns scope map of domains, machinery, and terms."""
    snapshot = fetch_full_state_snapshot()
    return {"scope_map": snapshot["scope_map"]}


@app.get("/api/memory_packet")
async def get_memory_packet(session_id: Optional[str] = None) -> dict[str, Any]:
    """Returns the MemoryPacket exactly as prepared for the router."""
    from conversation.session_state import get_state_manager
    sm = get_state_manager()
    sid = session_id or "default"
    packet = sm.get_memory_packet(sid)
    return {
        "recent_turns": packet.recent_turns,
        "working_context": packet.working_context,
        "pending_topics": packet.pending_topics,
        "scope_summary": packet.scope_summary,
        "last_flags": packet.last_flags,
    }


@app.get("/api/snapshots")
async def get_snapshots() -> dict[str, Any]:
    """Returns recent context snapshots for LLM calls."""
    snapshot = fetch_full_state_snapshot()
    return {"snapshots": snapshot["recent_snapshots"]}


@app.get("/api/chunk/{chunk_id}")
async def get_chunk_meta(chunk_id: str) -> dict[str, Any]:
    """Inspects metadata tags of any chunk_id and its ambiguity group members."""
    from retrieval.vector_store import get_vector_store
    vstore = get_vector_store()
    records = vstore.get_chunks_by_ids([chunk_id])
    if not records:
        raise HTTPException(status_code=404, detail=f"Chunk '{chunk_id}' not found.")

    chunk = records[0]
    amb_group_id = chunk.get("ambiguity_group_id")
    amb_members: list[dict[str, Any]] = []

    if amb_group_id:
        try:
            scroll_res = vstore.client.scroll(
                collection_name=vstore.collection_name,
                limit=100,
                with_payload=True,
                with_vectors=False,
            )
            pts = scroll_res[0] if isinstance(scroll_res, tuple) else []
            for p in pts:
                pay = p.payload or {}
                if pay.get("ambiguity_group_id") == amb_group_id and pay.get("chunk_id") != chunk_id:
                    amb_members.append({
                        "chunk_id": pay.get("chunk_id"),
                        "machinery": pay.get("machinery"),
                        "chunk_role": pay.get("chunk_role"),
                        "domain_ids": pay.get("domain_ids"),
                        "doc_title": pay.get("doc_title"),
                        "section_title": pay.get("section_title"),
                    })
        except Exception:
            pass

    return {
        "chunk": chunk,
        "ambiguity_group_id": amb_group_id,
        "ambiguity_members": amb_members,
    }


@app.get("/sse")
async def sse_stream() -> StreamingResponse:
    """Streams live state updates ~1/sec via PRAGMA data_version polling."""
    async def event_generator() -> AsyncGenerator[str, None]:
        conn = get_readonly_connection()
        last_version = -1
        try:
            while True:
                try:
                    if conn is None:
                        conn = get_readonly_connection()
                    curr_ver = 0
                    if conn is not None:
                        row = conn.execute("PRAGMA data_version;").fetchone()
                        curr_ver = int(row[0]) if row else 0

                    if curr_ver != last_version or last_version == -1:
                        snapshot = fetch_full_state_snapshot()
                        last_version = curr_ver
                        yield f"data: {json.dumps(snapshot)}\n\n"
                except Exception:
                    pass
                await asyncio.sleep(0.5)
        finally:
            if conn is not None:
                conn.close()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>ZongoVita Live State & Memory Viewer (Port 8103)</title>
  <style>
    :root {
      --bg: #0f172a;
      --card-bg: #1e293b;
      --border: #334155;
      --text: #f8fafc;
      --text-muted: #94a3b8;
      --accent: #38bdf8;
      --green: #4ade80;
      --yellow: #facc15;
      --red: #f87171;
      --purple: #c084fc;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, monospace; }
    body { background: var(--bg); color: var(--text); padding: 1.5rem; line-height: 1.5; }
    header { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--border); padding-bottom: 1rem; margin-bottom: 1.5rem; }
    h1 { font-size: 1.4rem; color: var(--accent); }
    .status-badge { display: inline-flex; align-items: center; gap: 0.5rem; font-size: 0.85rem; padding: 0.25rem 0.6rem; border-radius: 9999px; background: #064e3b; color: var(--green); border: 1px solid #059669; }
    .status-badge.paused { background: #451a03; color: var(--yellow); border-color: #d97706; }
    .btn { background: #334155; color: white; border: none; padding: 0.35rem 0.75rem; border-radius: 4px; cursor: pointer; font-size: 0.85rem; }
    .btn:hover { background: #475569; }
    .links a { color: var(--accent); text-decoration: none; margin-left: 1rem; font-size: 0.9rem; }
    .links a:hover { text-decoration: underline; }
    .tabs { display: flex; gap: 0.5rem; margin-bottom: 1.5rem; border-bottom: 1px solid var(--border); padding-bottom: 0.5rem; }
    .tab-btn { background: none; border: none; color: var(--text-muted); padding: 0.5rem 1rem; cursor: pointer; font-weight: 500; font-size: 0.95rem; border-radius: 4px; }
    .tab-btn.active { background: var(--border); color: var(--accent); }
    .tab-pane { display: none; }
    .tab-pane.active { display: block; }
    .card { background: var(--card-bg); border: 1px solid var(--border); border-radius: 6px; padding: 1.25rem; margin-bottom: 1rem; }
    .card-title { font-size: 1.05rem; font-weight: 600; color: var(--accent); margin-bottom: 0.75rem; display: flex; justify-content: space-between; }
    table { width: 100%; border-collapse: collapse; font-size: 0.85rem; margin-top: 0.5rem; }
    th, td { border: 1px solid var(--border); padding: 0.5rem 0.75rem; text-align: left; }
    th { background: #0f172a; color: var(--accent); }
    .badge { display: inline-block; padding: 0.15rem 0.4rem; border-radius: 4px; font-size: 0.75rem; font-weight: 600; }
    .badge-answered { background: #065f46; color: #a7f3d0; }
    .badge-handoff { background: #1e3a8a; color: #bfdbfe; }
    .badge-out_of_scope { background: #7f1d1d; color: #fecaca; }
    .badge-not_in_documents { background: #78350f; color: #fde68a; }
    .badge-partial { background: #581c87; color: #e9d5ff; }
    .code-box { background: #090d16; padding: 0.75rem; border-radius: 4px; font-family: monospace; font-size: 0.85rem; overflow-x: auto; white-space: pre-wrap; word-break: break-all; }
    .progress-bar-bg { background: #334155; border-radius: 4px; height: 12px; width: 100%; overflow: hidden; margin-top: 0.35rem; }
    .progress-bar-fill { background: var(--accent); height: 100%; transition: width 0.3s; }
    .progress-bar-fill.warn { background: var(--red); }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>ZongoVita Live State & Memory Viewer</h1>
      <span style="font-size: 0.8rem; color: var(--text-muted);">Port 8103 &bull; Read-Only (WAL mode)</span>
    </div>
    <div style="display: flex; align-items: center; gap: 1rem;">
      <span id="liveStatus" class="status-badge">&bull; LIVE SSE</span>
      <button id="pauseBtn" class="btn" onclick="togglePause()">Pause</button>
      <div class="links">
        <a href="http://127.0.0.1:8101" target="_blank">&rarr; Log Viewer (8101)</a>
        <a href="http://127.0.0.1:8102" target="_blank">&rarr; KG Viewer (8102)</a>
      </div>
    </div>
  </header>

  <nav class="tabs">
    <button class="tab-btn active" onclick="showTab('tab-state')">1. State</button>
    <button class="tab-btn" onclick="showTab('tab-ledgers')">2. Ledgers</button>
    <button class="tab-btn" onclick="showTab('tab-scope')">3. Scope Map</button>
    <button class="tab-btn" onclick="showTab('tab-memory')">4. Memory Packet</button>
    <button class="tab-btn" onclick="showTab('tab-context')">5. Context Inspector</button>
    <button class="tab-btn" onclick="showTab('tab-chunk')">6. Chunk Meta</button>
  </nav>

  <!-- TAB 1: STATE -->
  <section id="tab-state" class="tab-pane active">
    <div class="card">
      <div class="card-title">Conversation State Machine</div>
      <p>Current State: <strong id="lblState" style="color: var(--accent);">idle</strong></p>
      <p>Last Intent: <span id="lblIntent" style="color: var(--yellow);">-</span></p>
      <p>Last Transition: <span id="lblTransition" style="color: var(--text-muted);">-</span></p>
    </div>

    <div class="card">
      <div class="card-title">Working Context</div>
      <p>Active Domain: <strong id="lblActiveDomain" style="color: var(--accent);">-</strong></p>
      <p>Active Machinery: <strong id="lblActiveMachinery" style="color: var(--green);">-</strong></p>
      <p style="margin-top: 0.5rem;">Key Terms:</p>
      <div id="boxKeyTerms" class="code-box">[]</div>
    </div>

    <div class="card">
      <div class="card-title">Pending Queue (Multi-Domain Queue)</div>
      <div id="boxPendingQueue"><em>Queue is empty.</em></div>
    </div>
  </section>

  <!-- TAB 2: LEDGERS -->
  <section id="tab-ledgers" class="tab-pane">
    <div class="card">
      <div class="card-title">Turns Ledger</div>
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>Outcome</th>
            <th>Domains</th>
            <th>Machinery</th>
            <th>User Question</th>
            <th>Assistant Answer</th>
          </tr>
        </thead>
        <tbody id="tblTurnsBody"></tbody>
      </table>
    </div>

    <div class="card">
      <div class="card-title">Answered Ledger (Evidence Carryover)</div>
      <table>
        <thead>
          <tr>
            <th>Domain</th>
            <th>Machinery</th>
            <th>Sub Question</th>
            <th>Chunks Cited</th>
          </tr>
        </thead>
        <tbody id="tblAnsweredBody"></tbody>
      </table>
    </div>

    <div class="card">
      <div class="card-title">Flag Ledger</div>
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>Flag</th>
            <th>Detail</th>
            <th>Turn ID</th>
          </tr>
        </thead>
        <tbody id="tblFlagsBody"></tbody>
      </table>
    </div>
  </section>

  <!-- TAB 3: SCOPE MAP -->
  <section id="tab-scope" class="tab-pane">
    <div class="card">
      <div class="card-title">Domains & Scope Map</div>
      <table>
        <thead>
          <tr>
            <th>Domain ID</th>
            <th>Chunks</th>
            <th>Machinery Entities</th>
            <th>Top Terms</th>
            <th>Review Status</th>
          </tr>
        </thead>
        <tbody id="tblScopeBody"></tbody>
      </table>
    </div>
  </section>

  <!-- TAB 4: MEMORY PACKET -->
  <section id="tab-memory" class="tab-pane">
    <div class="card">
      <div class="card-title">Memory Packet Inspector (Router & Decomposer View)</div>
      <div style="margin-bottom: 0.75rem;">
        <button class="btn" onclick="fetchMemoryPacket()">Refresh Packet</button>
      </div>
      <div id="boxMemoryPacket" class="code-box">Loading...</div>
    </div>
  </section>

  <!-- TAB 5: CONTEXT INSPECTOR -->
  <section id="tab-context" class="tab-pane">
    <div class="card">
      <div class="card-title">Context Snapshots per LLM Call</div>
      <div id="boxSnapshots"><em>No snapshots recorded yet.</em></div>
    </div>
  </section>

  <!-- TAB 6: CHUNK META -->
  <section id="tab-chunk" class="tab-pane">
    <div class="card">
      <div class="card-title">Chunk Metadata & Ambiguity Inspector</div>
      <div style="display: flex; gap: 0.5rem; margin-bottom: 1rem;">
        <input id="inputChunkId" type="text" placeholder="Enter chunk UUID" style="flex: 1; padding: 0.4rem; background: #090d16; border: 1px solid var(--border); color: white; border-radius: 4px;">
        <button class="btn" onclick="lookupChunk()">Lookup Chunk</button>
      </div>
      <div id="boxChunkResult" class="code-box">Enter a chunk UUID above to inspect metadata and ambiguity members.</div>
    </div>
  </section>

  <script>
    let isPaused = false;
    let evtSource = null;

    function showTab(tabId) {
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));
      document.querySelector(`[onclick="showTab('${tabId}')"]`).classList.add('active');
      document.getElementById(tabId).classList.add('active');
      if (tabId === 'tab-memory') fetchMemoryPacket();
    }

    function togglePause() {
      isPaused = !isPaused;
      const btn = document.getElementById('pauseBtn');
      const badge = document.getElementById('liveStatus');
      if (isPaused) {
        btn.textContent = 'Resume';
        badge.textContent = 'PAUSED';
        badge.className = 'status-badge paused';
      } else {
        btn.textContent = 'Pause';
        badge.textContent = '\u2022 LIVE SSE';
        badge.className = 'status-badge';
      }
    }

    function renderSnapshot(data) {
      if (isPaused) return;

      // Tab 1: State
      const st = data.session_state || {};
      document.getElementById('lblState').textContent = st.state || 'idle';
      document.getElementById('lblIntent').textContent = st.last_intent || '-';
      document.getElementById('lblTransition').textContent = st.last_transition || '-';

      const wc = data.working_context || {};
      document.getElementById('lblActiveDomain').textContent = wc.active_domain || '-';
      document.getElementById('lblActiveMachinery').textContent = wc.active_machinery || '-';
      document.getElementById('boxKeyTerms').textContent = JSON.stringify(wc.key_terms || [], null, 2);

      // Pending Queue
      const pq = data.pending_queue || [];
      const pqBox = document.getElementById('boxPendingQueue');
      if (pq.length === 0) {
        pqBox.innerHTML = '<em>Queue is empty.</em>';
      } else {
        pqBox.innerHTML = pq.map((item, i) => `
          <div style="background: #090d16; padding: 0.75rem; border-radius: 4px; margin-bottom: 0.5rem; border-left: 3px solid var(--yellow);">
            <strong>#${i+1} [${item.domain_id}] Topic:</strong> ${item.topic_phrase}<br>
            <span style="font-size: 0.8rem; color: var(--text-muted);">${item.sub_question}</span>
          </div>
        `).join('');
      }

      // Tab 2: Ledgers
      const turns = data.recent_turns || [];
      const tblTurns = document.getElementById('tblTurnsBody');
      tblTurns.innerHTML = turns.map(t => `
        <tr>
          <td>${t.timestamp ? t.timestamp.substring(11, 19) : '-'}</td>
          <td><span class="badge badge-${t.outcome_type}">${t.outcome_type}</span></td>
          <td>${(t.domains || []).join(', ')}</td>
          <td>${(t.machinery || []).join(', ')}</td>
          <td>${t.user_message}</td>
          <td style="max-width: 300px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">${t.assistant_message}</td>
        </tr>
      `).join('');

      const answered = data.answered_ledger || [];
      document.getElementById('tblAnsweredBody').innerHTML = answered.map(a => `
        <tr>
          <td><strong>${a.domain}</strong></td>
          <td>${(a.machinery || []).join(', ')}</td>
          <td>${a.sub_question}</td>
          <td>${(a.chunk_ids || []).length} chunks</td>
        </tr>
      `).join('');

      const flags = data.flag_ledger || [];
      document.getElementById('tblFlagsBody').innerHTML = flags.map(f => `
        <tr>
          <td>${f.timestamp ? f.timestamp.substring(11, 19) : '-'}</td>
          <td><span style="color: var(--yellow); font-weight: bold;">${f.flag}</span></td>
          <td>${f.detail || '-'}</td>
          <td style="font-family: monospace; font-size: 0.75rem;">${f.turn_id ? f.turn_id.substring(0, 8) : '-'}</td>
        </tr>
      `).join('');

      // Tab 3: Scope Map
      const scope = data.scope_map || [];
      document.getElementById('tblScopeBody').innerHTML = scope.map(s => `
        <tr>
          <td><strong>${s.domain_id}</strong></td>
          <td>${s.chunk_count}</td>
          <td>${(s.machinery || []).join(', ') || '-'}</td>
          <td style="font-size: 0.75rem;">${(s.terms || []).slice(0, 8).join(', ')}</td>
          <td>${s.needs_review ? '<span style="color: var(--yellow);">Needs Review</span>' : '<span style="color: var(--green);">Verified</span>'}</td>
        </tr>
      `).join('');

      // Tab 5: Snapshots
      const snaps = data.recent_snapshots || [];
      const snapBox = document.getElementById('boxSnapshots');
      if (snaps.length === 0) {
        snapBox.innerHTML = '<em>No snapshots recorded yet.</em>';
      } else {
        snapBox.innerHTML = snaps.map(s => {
          const pct = Math.min(100, Math.round((s.tokens / s.num_ctx) * 100));
          const isWarn = pct > 90;
          return `
            <div style="background: #090d16; border: 1px solid var(--border); border-radius: 4px; padding: 0.75rem; margin-bottom: 0.75rem;">
              <div style="display: flex; justify-content: space-between; font-size: 0.85rem;">
                <strong>Turn: ${s.turn_id.substring(0, 8)} | ${s.timestamp.substring(11, 19)}</strong>
                <span>Outcome: <span class="badge badge-${s.scope_decision.outcome_type || 'answered'}">${s.scope_decision.outcome_type || 'answered'}</span></span>
              </div>
              <div style="font-size: 0.8rem; color: var(--text-muted); margin-top: 0.25rem;">
                Tokens: ${s.tokens} / ${s.num_ctx} (${pct}%) ${isWarn ? '<strong style="color: var(--red);">[WARN >90%]</strong>' : ''}
              </div>
              <div class="progress-bar-bg">
                <div class="progress-bar-fill ${isWarn ? 'warn' : ''}" style="width: ${pct}%;"></div>
              </div>
              <div style="font-size: 0.8rem; margin-top: 0.5rem;">
                Retrieved Chunks: ${s.retrieved_chunks.length} &bull; Flags: [${(s.flags || []).join(', ')}]
              </div>
            </div>
          `;
        }).join('');
      }
    }

    function startSSE() {
      if (evtSource) evtSource.close();
      evtSource = new EventSource('/sse');
      evtSource.onmessage = (e) => {
        try {
          const data = JSON.parse(e.data);
          renderSnapshot(data);
        } catch (err) {
          console.error('SSE parse error:', err);
        }
      };
      evtSource.onerror = () => {
        document.getElementById('liveStatus').textContent = 'RECONNECTING...';
        document.getElementById('liveStatus').className = 'status-badge paused';
      };
    }

    async function fetchMemoryPacket() {
      try {
        const res = await fetch('/api/memory_packet');
        const data = await res.json();
        document.getElementById('boxMemoryPacket').textContent = JSON.stringify(data, null, 2);
      } catch (e) {
        document.getElementById('boxMemoryPacket').textContent = 'Error loading packet: ' + e;
      }
    }

    async function lookupChunk() {
      const cid = document.getElementById('inputChunkId').value.trim();
      if (!cid) return;
      try {
        const res = await fetch('/api/chunk/' + encodeURIComponent(cid));
        if (!res.ok) {
          document.getElementById('boxChunkResult').textContent = `Chunk ${cid} not found (HTTP ${res.status}).`;
          return;
        }
        const data = await res.json();
        document.getElementById('boxChunkResult').textContent = JSON.stringify(data, null, 2);
      } catch (e) {
        document.getElementById('boxChunkResult').textContent = 'Error: ' + e;
      }
    }

    window.addEventListener('DOMContentLoaded', () => {
      startSSE();
    });
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def serve_index() -> HTMLResponse:
    """Serves the self-contained HTML/JS/CSS viewer."""
    return HTMLResponse(content=INDEX_HTML)


def check_port_available(host: str, port: int) -> bool:
    """Checks if a host:port is free."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Live State and Memory Viewer (Port 8103)")
    parser.add_argument("--port", type=int, default=8103, help="Port to serve on (default: 8103)")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Host interface (default: 127.0.0.1)")
    args = parser.parse_args()

    if not check_port_available(args.host, args.port):
        print(
            f"ERROR: Port {args.port} is already in use on {args.host}. "
            f"Please stop any conflicting process before launching state_viewer.",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"Starting ZongoVita Live State & Memory Viewer on http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
