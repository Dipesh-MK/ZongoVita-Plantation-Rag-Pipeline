"""Stateful memory manager in SQLite (data/state.db) for the conversation pipeline.

Stores structured conversation state, ledgers, scope map, pending queue, state transitions,
and context snapshots. Does NOT make LLM calls.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from config.settings import STATE_DB_PATH
from observability.logger import log_data_change, log_state_transition


VALID_OUTCOME_TYPES = frozenset({
    "answered",
    "partial",
    "not_in_documents",
    "out_of_scope",
    "premise_corrected",
    "handoff_offered",
    "declined_done",
    "dropped_pending",
})

VALID_FLAGS = frozenset({
    "out_of_scope",
    "not_in_documents",
    "unrecognized_terms",
    "false_premise_corrected",
    "low_retrieval_confidence",
    "machinery_filter_relaxed",
    "ambiguous_machinery",
    "cross_domain_split",
    "verification_stripped",
    "graph_unavailable",
})


@dataclass
class TurnRecord:
    turn_id: str
    session_id: str
    message_id: str
    user_message: str
    condensed_question: str
    assistant_message: str
    outcome_type: str
    domains: list[str] = field(default_factory=list)
    machinery: list[str] = field(default_factory=list)
    chunk_ids_cited: list[str] = field(default_factory=list)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class PendingItem:
    domain_id: str
    sub_question: str
    topic_phrase: str
    original_question: str
    bridge_terms: list[str] = field(default_factory=list)
    bridge_entity_ids: list[str] = field(default_factory=list)
    created_turn: str = ""
    queue_order: int = 0


@dataclass
class WorkingContext:
    session_id: str
    active_domain: Optional[str] = None
    active_machinery: Optional[str] = None
    key_terms: list[str] = field(default_factory=list)
    last_chunk_ids: list[str] = field(default_factory=list)
    linked_entity_ids: list[str] = field(default_factory=list)
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class MemoryPacket:
    recent_turns: list[dict[str, Any]]  # Compact: {turn_id, user_message, outcome_type, domains}
    working_context: dict[str, Any]
    pending_topics: list[dict[str, Any]]
    scope_summary: str
    last_flags: list[dict[str, Any]]


class StateManager:
    """Thread-safe SQLite manager for conversation state and memory."""

    _instance: Optional[StateManager] = None
    _lock = threading.Lock()

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or STATE_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_db()

    @classmethod
    def get_instance(cls, db_path: Optional[Path] = None) -> StateManager:
        with cls._lock:
            if cls._instance is None:
                cls._instance = StateManager(db_path)
            return cls._instance

    def _get_conn(self) -> sqlite3.Connection:
        if not hasattr(self._local, "conn") or self._local.conn is None:
            conn = sqlite3.connect(str(self.db_path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            self._local.conn = conn
        return self._local.conn

    def _init_db(self) -> None:
        conn = self._get_conn()
        with conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS turns (
                    turn_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    user_message TEXT NOT NULL,
                    condensed_question TEXT,
                    assistant_message TEXT,
                    outcome_type TEXT,
                    domains TEXT,
                    machinery TEXT,
                    chunk_ids_cited TEXT,
                    timestamp TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id, timestamp);
                CREATE INDEX IF NOT EXISTS idx_turns_msg ON turns(message_id);

                CREATE TABLE IF NOT EXISTS answered_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    sub_question TEXT NOT NULL,
                    chunk_ids TEXT NOT NULL,
                    machinery TEXT,
                    turn_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_answered_session ON answered_ledger(session_id, domain);

                CREATE TABLE IF NOT EXISTS scope_map (
                    domain_id TEXT PRIMARY KEY,
                    machinery_json TEXT NOT NULL,
                    terms_json TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    needs_review INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS flag_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    turn_id TEXT NOT NULL,
                    flag TEXT NOT NULL,
                    detail TEXT,
                    timestamp TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_flags_session ON flag_ledger(session_id, turn_id);

                CREATE TABLE IF NOT EXISTS working_context (
                    session_id TEXT PRIMARY KEY,
                    active_domain TEXT,
                    active_machinery TEXT,
                    key_terms_json TEXT,
                    last_chunk_ids_json TEXT,
                    linked_entity_ids_json TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    domain_id TEXT NOT NULL,
                    sub_question TEXT NOT NULL,
                    topic_phrase TEXT NOT NULL,
                    original_question TEXT NOT NULL,
                    bridge_terms_json TEXT,
                    bridge_entity_ids_json TEXT,
                    created_turn TEXT NOT NULL,
                    queue_order INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_pending_session ON pending_queue(session_id, queue_order);

                CREATE TABLE IF NOT EXISTS session_state (
                    session_id TEXT PRIMARY KEY,
                    state TEXT NOT NULL DEFAULT 'idle',
                    active_ambiguity_group_id TEXT,
                    pending_clarification TEXT,
                    last_intent TEXT,
                    last_transition TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS state_transitions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    from_state TEXT NOT NULL,
                    to_state TEXT NOT NULL,
                    reason TEXT,
                    intent TEXT,
                    turn_id TEXT,
                    trace_id TEXT,
                    timestamp TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_transitions_session ON state_transitions(session_id, timestamp);

                CREATE TABLE IF NOT EXISTS context_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    turn_id TEXT NOT NULL,
                    call_type TEXT NOT NULL,
                    messages_json TEXT NOT NULL,
                    tokens INTEGER NOT NULL DEFAULT 0,
                    num_ctx INTEGER NOT NULL DEFAULT 8192,
                    truncated INTEGER NOT NULL DEFAULT 0,
                    retrieved_chunks_json TEXT,
                    graph_details_json TEXT,
                    scope_decision_json TEXT,
                    flags_json TEXT,
                    state_before TEXT,
                    state_after TEXT,
                    trace_id TEXT,
                    timestamp TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_snapshots_session ON context_snapshots(session_id, id);
            """)

    def get_turn_by_message_id(self, message_id: str) -> Optional[TurnRecord]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM turns WHERE message_id = ? LIMIT 1;", (message_id,)
        ).fetchone()
        if not row:
            return None
        return TurnRecord(
            turn_id=row["turn_id"],
            session_id=row["session_id"],
            message_id=row["message_id"],
            user_message=row["user_message"],
            condensed_question=row["condensed_question"] or "",
            assistant_message=row["assistant_message"] or "",
            outcome_type=row["outcome_type"] or "",
            domains=json.loads(row["domains"] or "[]"),
            machinery=json.loads(row["machinery"] or "[]"),
            chunk_ids_cited=json.loads(row["chunk_ids_cited"] or "[]"),
            timestamp=row["timestamp"],
        )

    def get_recent_turns(self, session_id: str, limit: int = 5) -> list[TurnRecord]:
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT * FROM turns
            WHERE session_id = ?
            ORDER BY timestamp DESC LIMIT ?;
            """,
            (session_id, limit),
        ).fetchall()
        return [
            TurnRecord(
                turn_id=row["turn_id"],
                session_id=row["session_id"],
                message_id=row["message_id"],
                user_message=row["user_message"],
                condensed_question=row["condensed_question"] or "",
                assistant_message=row["assistant_message"] or "",
                outcome_type=row["outcome_type"] or "",
                domains=json.loads(row["domains"] or "[]"),
                machinery=json.loads(row["machinery"] or "[]"),
                chunk_ids_cited=json.loads(row["chunk_ids_cited"] or "[]"),
                timestamp=row["timestamp"],
            )
            for row in rows
        ]

    def record_turn(self, turn: TurnRecord) -> None:
        conn = self._get_conn()
        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO turns (
                    turn_id, session_id, message_id, user_message, condensed_question,
                    assistant_message, outcome_type, domains, machinery, chunk_ids_cited, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    turn.turn_id,
                    turn.session_id,
                    turn.message_id,
                    turn.user_message,
                    turn.condensed_question,
                    turn.assistant_message,
                    turn.outcome_type,
                    json.dumps(turn.domains),
                    json.dumps(turn.machinery),
                    json.dumps(turn.chunk_ids_cited),
                    turn.timestamp,
                ),
            )

    def record_answered(
        self,
        session_id: str,
        domain: str,
        sub_question: str,
        chunk_ids: list[str],
        machinery: list[str],
        turn_id: str,
    ) -> None:
        conn = self._get_conn()
        with conn:
            conn.execute(
                """
                INSERT INTO answered_ledger (
                    session_id, domain, sub_question, chunk_ids, machinery, turn_id, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    session_id,
                    domain,
                    sub_question,
                    json.dumps(chunk_ids),
                    json.dumps(machinery),
                    turn_id,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def get_answered_chunks_for_domain(self, session_id: str, domain: str, limit: int = 2) -> list[str]:
        domain_str = domain[0] if isinstance(domain, list) else str(domain)
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT chunk_ids FROM answered_ledger
            WHERE session_id = ? AND domain = ?
            ORDER BY id DESC LIMIT 5;
            """,
            (session_id, domain_str),
        ).fetchall()

        chunks: list[str] = []
        for r in rows:
            for c in json.loads(r["chunk_ids"] or "[]"):
                if c not in chunks:
                    chunks.append(c)
                if len(chunks) >= limit:
                    return chunks
        return chunks

    def record_flags(self, session_id: str, turn_id: str, flags: Sequence[str], detail: str = "") -> None:
        conn = self._get_conn()
        now = datetime.now(timezone.utc).isoformat()
        with conn:
            for flag in flags:
                conn.execute(
                    """
                    INSERT INTO flag_ledger (session_id, turn_id, flag, detail, timestamp)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (session_id, turn_id, flag, detail, now),
                )

    def get_recent_flags(self, session_id: str, limit: int = 5) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT turn_id, flag, detail, timestamp FROM flag_ledger
            WHERE session_id = ?
            ORDER BY id DESC LIMIT ?;
            """,
            (session_id, limit),
        ).fetchall()
        return [{"turn_id": r["turn_id"], "flag": r["flag"], "detail": r["detail"]} for r in rows]

    def get_session_state(self, session_id: str) -> dict[str, Any]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM session_state WHERE session_id = ? LIMIT 1;", (session_id,)
        ).fetchone()
        if not row:
            return {
                "session_id": session_id,
                "state": "idle",
                "active_ambiguity_group_id": None,
                "pending_clarification": None,
                "last_intent": None,
                "last_transition": None,
            }
        return {
            "session_id": row["session_id"],
            "state": row["state"] or "idle",
            "active_ambiguity_group_id": row["active_ambiguity_group_id"],
            "pending_clarification": row["pending_clarification"],
            "last_intent": row["last_intent"],
            "last_transition": row["last_transition"],
        }

    def transition_state(
        self,
        session_id: str,
        to_state: str,
        reason: str,
        intent: str,
        turn_id: Optional[str] = None,
        trace_id: Optional[str] = None,
        active_ambiguity_group_id: Optional[str] = None,
        pending_clarification: Optional[str] = None,
    ) -> None:
        current = self.get_session_state(session_id)
        from_state = current["state"]
        now = datetime.now(timezone.utc).isoformat()
        transition_str = f"{from_state}->{to_state}:{reason}"

        conn = self._get_conn()
        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO session_state (
                    session_id, state, active_ambiguity_group_id, pending_clarification,
                    last_intent, last_transition, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    session_id,
                    to_state,
                    active_ambiguity_group_id,
                    pending_clarification,
                    intent,
                    transition_str,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO state_transitions (
                    session_id, from_state, to_state, reason, intent, turn_id, trace_id, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (session_id, from_state, to_state, reason, intent, turn_id, trace_id, now),
            )

        # Also emit structured event to data/logs.db
        try:
            log_state_transition(
                session_id=session_id,
                from_state=from_state,
                to_state=to_state,
                reason=reason,
                intent=intent,
                turn_id=turn_id,
                trace_id=trace_id,
            )
        except Exception:
            pass

    def get_working_context(self, session_id: str) -> WorkingContext:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM working_context WHERE session_id = ? LIMIT 1;", (session_id,)
        ).fetchone()
        if not row:
            return WorkingContext(session_id=session_id)
        return WorkingContext(
            session_id=row["session_id"],
            active_domain=row["active_domain"],
            active_machinery=row["active_machinery"],
            key_terms=json.loads(row["key_terms_json"] or "[]"),
            last_chunk_ids=json.loads(row["last_chunk_ids_json"] or "[]"),
            linked_entity_ids=json.loads(row["linked_entity_ids_json"] or "[]"),
            updated_at=row["updated_at"],
        )

    def update_working_context(
        self,
        session_id: str,
        *,
        active_domain: Optional[str] = None,
        active_machinery: Optional[str] = None,
        key_terms: Optional[list[str]] = None,
        last_chunk_ids: Optional[list[str]] = None,
        linked_entity_ids: Optional[list[str]] = None,
    ) -> WorkingContext:
        ctx = self.get_working_context(session_id)
        if active_domain is not None:
            ctx.active_domain = active_domain
        if active_machinery is not None:
            ctx.active_machinery = active_machinery
        if key_terms is not None:
            ctx.key_terms = list(key_terms)[:20]
        if last_chunk_ids is not None:
            ctx.last_chunk_ids = list(last_chunk_ids)
        if linked_entity_ids is not None:
            ctx.linked_entity_ids = list(linked_entity_ids)
        ctx.updated_at = datetime.now(timezone.utc).isoformat()

        conn = self._get_conn()
        with conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO working_context (
                    session_id, active_domain, active_machinery, key_terms_json,
                    last_chunk_ids_json, linked_entity_ids_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    session_id,
                    ctx.active_domain,
                    ctx.active_machinery,
                    json.dumps(ctx.key_terms),
                    json.dumps(ctx.last_chunk_ids),
                    json.dumps(ctx.linked_entity_ids),
                    ctx.updated_at,
                ),
            )
        return ctx

    def get_pending_queue(self, session_id: str) -> list[PendingItem]:
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT * FROM pending_queue
            WHERE session_id = ?
            ORDER BY queue_order ASC, id ASC;
            """,
            (session_id,),
        ).fetchall()
        items: list[PendingItem] = []
        for r in rows:
            items.append(
                PendingItem(
                    domain_id=r["domain_id"],
                    sub_question=r["sub_question"],
                    topic_phrase=r["topic_phrase"],
                    original_question=r["original_question"],
                    bridge_terms=json.loads(r["bridge_terms_json"] or "[]"),
                    bridge_entity_ids=json.loads(r["bridge_entity_ids_json"] or "[]"),
                    created_turn=r["created_turn"],
                    queue_order=r["queue_order"],
                )
            )
        return items

    def set_pending_queue(self, session_id: str, items: Sequence[PendingItem]) -> None:
        conn = self._get_conn()
        with conn:
            conn.execute("DELETE FROM pending_queue WHERE session_id = ?;", (session_id,))
            for idx, item in enumerate(items):
                conn.execute(
                    """
                    INSERT INTO pending_queue (
                        session_id, domain_id, sub_question, topic_phrase,
                        original_question, bridge_terms_json, bridge_entity_ids_json,
                        created_turn, queue_order
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        session_id,
                        item.domain_id,
                        item.sub_question,
                        item.topic_phrase,
                        item.original_question,
                        json.dumps(item.bridge_terms),
                        json.dumps(item.bridge_entity_ids),
                        item.created_turn,
                        idx,
                    ),
                )

    def pop_next_pending(self, session_id: str) -> Optional[PendingItem]:
        items = self.get_pending_queue(session_id)
        if not items:
            return None
        popped = items[0]
        self.set_pending_queue(session_id, items[1:])
        return popped

    def clear_pending_queue(self, session_id: str) -> int:
        items = self.get_pending_queue(session_id)
        count = len(items)
        conn = self._get_conn()
        with conn:
            conn.execute("DELETE FROM pending_queue WHERE session_id = ?;", (session_id,))
        return count

    def get_memory_packet(self, session_id: str, k_turns: int = 6) -> MemoryPacket:
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT turn_id, user_message, outcome_type, domains, timestamp FROM turns
            WHERE session_id = ?
            ORDER BY timestamp DESC LIMIT ?;
            """,
            (session_id, k_turns),
        ).fetchall()
        recent_turns: list[dict[str, Any]] = []
        for r in reversed(rows):
            recent_turns.append({
                "turn_id": r["turn_id"],
                "user_message": r["user_message"],
                "outcome_type": r["outcome_type"],
                "domains": json.loads(r["domains"] or "[]"),
            })

        w_ctx = asdict(self.get_working_context(session_id))
        pending = [asdict(p) for p in self.get_pending_queue(session_id)]
        last_flags = self.get_recent_flags(session_id, limit=5)
        scope_summary = self.get_scope_summary()

        return MemoryPacket(
            recent_turns=recent_turns,
            working_context=w_ctx,
            pending_topics=pending,
            scope_summary=scope_summary,
            last_flags=last_flags,
        )

    def refresh_scope_map(self) -> None:
        """Derives scope_map from Qdrant vector store and TermIndex."""
        from domains.term_index import get_term_index
        from domains.taxonomy import get_domain_taxonomy
        from retrieval.vector_store import get_vector_store

        tax = get_domain_taxonomy()
        term_idx = get_term_index()
        vstore = get_vector_store()

        domain_meta: dict[str, dict[str, Any]] = {}
        for d in tax.list_domains():
            did = d["domain_id"]
            domain_meta[did] = {
                "machinery": set(),
                "terms": set(),
                "chunk_count": 0,
                "needs_review": 1 if d.get("needs_review") else 0,
            }

        try:
            scroll_res = vstore.client.scroll(
                collection_name=vstore.collection_name,
                limit=1000,
                with_payload=True,
                with_vectors=False,
            )
            records = scroll_res[0] if isinstance(scroll_res, tuple) else []
            for r in records:
                p = r.payload or {}
                for did in p.get("domain_ids") or []:
                    if did in domain_meta:
                        domain_meta[did]["chunk_count"] += 1
                        for m in p.get("machinery") or []:
                            domain_meta[did]["machinery"].add(m)
        except Exception:
            pass

        now = datetime.now(timezone.utc).isoformat()
        conn = self._get_conn()
        with conn:
            for did, data in domain_meta.items():
                terms = term_idx.terms_for_domain(did, top_n=20)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO scope_map (
                        domain_id, machinery_json, terms_json, chunk_count, needs_review, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?);
                    """,
                    (
                        did,
                        json.dumps(sorted(list(data["machinery"]))),
                        json.dumps(terms),
                        data["chunk_count"],
                        data["needs_review"],
                        now,
                    ),
                )

    def get_scope_summary(self) -> str:
        """Returns a compact scope summary string (<= 300 tokens)."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT domain_id, machinery_json, chunk_count FROM scope_map ORDER BY domain_id ASC;"
        ).fetchall()
        if not rows:
            # Fall back to taxonomy list
            from domains.taxonomy import get_domain_taxonomy
            tax = get_domain_taxonomy()
            domains = [d["domain_id"] for d in tax.list_domains()]
            return f"Domains covered ({len(domains)}): " + ", ".join(domains[:15])

        lines = ["Scope Summary:"]
        for r in rows:
            machs = json.loads(r["machinery_json"] or "[]")
            m_str = f" [machinery: {', '.join(machs[:3])}]" if machs else ""
            lines.append(f"- {r['domain_id']} ({r['chunk_count']} chunks){m_str}")
        return "\n".join(lines[:16])

    def save_context_snapshot(
        self,
        session_id: str,
        turn_id: str,
        call_type: str,
        messages: list[dict[str, Any]],
        tokens: int,
        num_ctx: int,
        truncated: bool,
        retrieved_chunks: list[dict[str, Any]],
        graph_details: dict[str, Any],
        scope_decision: dict[str, Any],
        flags: list[str],
        state_before: str,
        state_after: str,
        trace_id: Optional[str] = None,
    ) -> None:
        conn = self._get_conn()
        now = datetime.now(timezone.utc).isoformat()
        with conn:
            conn.execute(
                """
                INSERT INTO context_snapshots (
                    session_id, turn_id, call_type, messages_json, tokens, num_ctx,
                    truncated, retrieved_chunks_json, graph_details_json, scope_decision_json,
                    flags_json, state_before, state_after, trace_id, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    session_id,
                    turn_id,
                    call_type,
                    json.dumps(messages),
                    tokens,
                    num_ctx,
                    1 if truncated else 0,
                    json.dumps(retrieved_chunks),
                    json.dumps(graph_details),
                    json.dumps(scope_decision),
                    json.dumps(flags),
                    state_before,
                    state_after,
                    trace_id or "",
                    now,
                ),
            )
            # Prune to last 200 turns per session
            conn.execute(
                """
                DELETE FROM context_snapshots
                WHERE session_id = ? AND id NOT IN (
                    SELECT id FROM context_snapshots
                    WHERE session_id = ?
                    ORDER BY id DESC LIMIT 200
                );
                """,
                (session_id, session_id),
            )

    def get_recent_snapshots(self, session_id: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        conn = self._get_conn()
        if session_id:
            rows = conn.execute(
                """
                SELECT * FROM context_snapshots WHERE session_id = ?
                ORDER BY id DESC LIMIT ?;
                """,
                (session_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM context_snapshots ORDER BY id DESC LIMIT ?;", (limit,)
            ).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            results.append({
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
        return results

    def clear_session(self, session_id: str) -> None:
        conn = self._get_conn()
        with conn:
            conn.execute("DELETE FROM turns WHERE session_id = ?;", (session_id,))
            conn.execute("DELETE FROM answered_ledger WHERE session_id = ?;", (session_id,))
            conn.execute("DELETE FROM flag_ledger WHERE session_id = ?;", (session_id,))
            conn.execute("DELETE FROM working_context WHERE session_id = ?;", (session_id,))
            conn.execute("DELETE FROM pending_queue WHERE session_id = ?;", (session_id,))
            conn.execute("DELETE FROM session_state WHERE session_id = ?;", (session_id,))
            conn.execute("DELETE FROM state_transitions WHERE session_id = ?;", (session_id,))
            conn.execute("DELETE FROM context_snapshots WHERE session_id = ?;", (session_id,))


_global_state_manager: Optional[StateManager] = None


def get_state_manager(db_path: Optional[Path] = None) -> StateManager:
    global _global_state_manager
    if _global_state_manager is None:
        _global_state_manager = StateManager.get_instance(db_path)
    return _global_state_manager
