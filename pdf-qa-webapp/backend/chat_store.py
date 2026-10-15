"""SQLite persistence layer for chat sessions, messages, LLM settings, and ingested chunks.

Provides persistent storage across app restarts for:
1. Chat sessions and full conversation message history
2. Active LLM backend configuration (Ollama, OpenRouter, OpenAI-compatible)
3. Ingested documents metadata and extracted chunks (storing Chunk models from ../pdf-qa-pipeline)
"""

import json
import os
import sqlite3
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

PIPELINE_ROOT = str(Path(__file__).resolve().parents[2] / "pdf-qa-pipeline")
if PIPELINE_ROOT not in sys.path:
    sys.path.insert(0, PIPELINE_ROOT)

try:
    from observability.logger import log_data_change
except Exception:  # pragma: no cover
    def log_data_change(**kwargs: Any) -> dict[str, Any]:
        return {}

# Default database location in pdf-qa-webapp/backend/data/webapp.db
DB_DIR = Path(__file__).resolve().parent / "data"
DEFAULT_DB_PATH = DB_DIR / "webapp.db"


class ChatStore:
    """Manages SQLite operations for sessions, messages, settings, and documents."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        """Returns a configured SQLite connection with row factories and WAL mode enabled."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_db(self) -> None:
        """Initializes tables for chat sessions, messages, LLM configs, and document chunks."""
        with self._get_connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS chat_sessions (
                    session_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT UNIQUE NOT NULL,
                    session_id TEXT NOT NULL REFERENCES chat_sessions(session_id) ON DELETE CASCADE,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    citations_json TEXT NOT NULL DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS llm_config (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    api_key TEXT,
                    base_url TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS documents (
                    doc_id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    file_hash TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active',
                    superseded_by TEXT,
                    uploaded_at TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    doc_type TEXT NOT NULL DEFAULT 'digital'
                );

                CREATE TABLE IF NOT EXISTS chunks (
                    chunk_id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
                    page INTEGER NOT NULL,
                    bbox TEXT NOT NULL,
                    block_type TEXT NOT NULL,
                    parent_section_id TEXT,
                    verification_status TEXT NOT NULL DEFAULT 'pending',
                    ocr_confidence REAL,
                    content TEXT NOT NULL,
                    image_path TEXT,
                    status TEXT NOT NULL DEFAULT 'active'
                );

                CREATE INDEX IF NOT EXISTS idx_messages_session ON chat_messages(session_id);
                CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
            """)
            try:
                conn.execute("ALTER TABLE documents ADD COLUMN doc_type TEXT DEFAULT 'digital'")
            except Exception:
                pass
            try:
                conn.execute("ALTER TABLE chat_messages ADD COLUMN citations_json TEXT NOT NULL DEFAULT '[]'")
            except Exception:
                pass

    # -------------------------------------------------------------------------
    # Chat Sessions
    # -------------------------------------------------------------------------

    def create_session(self, title: str = "New Chat", session_id: Optional[str] = None) -> dict[str, Any]:
        """Creates a new chat session with a UUID and returns its metadata."""
        sid = session_id or str(uuid.uuid4())
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute(
                "INSERT INTO chat_sessions (session_id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (sid, title, now, now),
            )
        return {
            "session_id": sid,
            "title": title,
            "created_at": now,
            "updated_at": now,
            "messages": [],
        }

    def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single chat session with all its messages."""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT session_id, title, created_at, updated_at FROM chat_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if not row:
                return None

            messages = conn.execute(
                "SELECT message_id, role, content, timestamp, citations_json FROM chat_messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()

            parsed_messages = []
            for m in messages:
                md = dict(m)
                raw_cits = md.get("citations_json") or "[]"
                try:
                    md["citations"] = json.loads(raw_cits)
                except Exception:
                    md["citations"] = []
                parsed_messages.append(md)

            return {
                "session_id": row["session_id"],
                "title": row["title"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "messages": parsed_messages,
            }

    def list_sessions(self) -> list[dict[str, Any]]:
        """Lists all chat sessions ordered by most recently updated."""
        with self._get_connection() as conn:
            rows = conn.execute("""
                SELECT s.session_id, s.title, s.created_at, s.updated_at,
                       COUNT(m.id) as message_count
                FROM chat_sessions s
                LEFT JOIN chat_messages m ON s.session_id = m.session_id
                GROUP BY s.session_id
                ORDER BY s.updated_at DESC
            """).fetchall()
            return [dict(r) for r in rows]

    def update_session_title(self, session_id: str, title: str) -> bool:
        """Updates the session title (e.g., auto-generated from first message)."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            cur = conn.execute(
                "UPDATE chat_sessions SET title = ?, updated_at = ? WHERE session_id = ?",
                (title, now, session_id),
            )
            return cur.rowcount > 0

    def delete_session(self, session_id: str) -> bool:
        """Deletes a chat session and all cascading messages."""
        with self._get_connection() as conn:
            cur = conn.execute("DELETE FROM chat_sessions WHERE session_id = ?", (session_id,))
            return cur.rowcount > 0

    # -------------------------------------------------------------------------
    # Messages
    # -------------------------------------------------------------------------

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        message_id: Optional[str] = None,
        citations: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Appends a message to a session and updates the session's timestamp.
        
        CRITICAL: Appended BEFORE invoking LLM so user input survives crashes.
        """
        mid = message_id or str(uuid.uuid4())
        now = datetime.utcnow().isoformat()
        cits_list = citations or []
        cits_json = json.dumps(cits_list, ensure_ascii=False)
        with self._get_connection() as conn:
            conn.execute(
                "INSERT INTO chat_messages (message_id, session_id, role, content, timestamp, citations_json) VALUES (?, ?, ?, ?, ?, ?)",
                (mid, session_id, role, content, now, cits_json),
            )
            conn.execute(
                "UPDATE chat_sessions SET updated_at = ? WHERE session_id = ?",
                (now, session_id),
            )
        return {
            "message_id": mid,
            "session_id": session_id,
            "role": role,
            "content": content,
            "timestamp": now,
            "citations": cits_list,
            "citations_json": cits_json,
        }

    # -------------------------------------------------------------------------
    # LLM Configuration Persistence
    # -------------------------------------------------------------------------

    def get_llm_config(self) -> Optional[dict[str, Any]]:
        """Retrieves currently active LLM backend configuration."""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT provider, model, api_key, base_url, updated_at FROM llm_config WHERE id = 1"
            ).fetchone()
            if not row:
                return None
            return dict(row)

    def save_llm_config(
        self,
        provider: str,
        model: str,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> dict[str, Any]:
        """Persists the active LLM backend choice in SQLite across app restarts."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute("""
                INSERT INTO llm_config (id, provider, model, api_key, base_url, updated_at)
                VALUES (1, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    provider = excluded.provider,
                    model = excluded.model,
                    api_key = excluded.api_key,
                    base_url = excluded.base_url,
                    updated_at = excluded.updated_at
            """, (provider, model, api_key, base_url, now))
        return {
            "provider": provider,
            "model": model,
            "api_key": api_key,
            "base_url": base_url,
            "updated_at": now,
        }

    # -------------------------------------------------------------------------
    # Documents and Chunks Persistence
    # -------------------------------------------------------------------------

    def count_documents(self) -> int:
        with self._get_connection() as conn:
            return int(conn.execute("SELECT COUNT(*) as c FROM documents").fetchone()["c"])

    def count_chunks(self) -> int:
        with self._get_connection() as conn:
            return int(conn.execute("SELECT COUNT(*) as c FROM chunks").fetchone()["c"])

    def count_review_queue(self) -> int:
        with self._get_connection() as conn:
            return int(
                conn.execute(
                    """
                    SELECT COUNT(*) as c
                    FROM chunks c
                    JOIN documents d ON c.doc_id = d.doc_id
                    WHERE c.verification_status IN ('pending', 'unverified')
                    AND d.status = 'active'
                    """
                ).fetchone()["c"]
            )

    def list_active_chunk_ids(self) -> list[str]:
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT c.chunk_id
                FROM chunks c
                JOIN documents d ON c.doc_id = d.doc_id
                WHERE c.status = 'active' AND d.status = 'active'
                """
            ).fetchall()
            return [str(r["chunk_id"]) for r in rows]

    def save_document(
        self,
        doc_id: str,
        filename: str,
        file_hash: str,
        version: int = 1,
        status: str = "active",
        chunk_count: int = 0,
        doc_type: str = "digital",
        *,
        actor: str = "ingestion",
        reason: str = "save_document",
    ) -> dict[str, Any]:
        """Saves ingested document metadata to SQLite."""
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            count_before = int(conn.execute("SELECT COUNT(*) as c FROM documents").fetchone()["c"])
            existing = conn.execute("SELECT doc_id FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
            conn.execute("""
                INSERT INTO documents (doc_id, filename, file_hash, version, status, uploaded_at, chunk_count, doc_type)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET
                    version = excluded.version,
                    status = excluded.status,
                    chunk_count = excluded.chunk_count,
                    doc_type = excluded.doc_type
            """, (doc_id, filename, file_hash, version, status, now, chunk_count, doc_type))
            count_after = int(conn.execute("SELECT COUNT(*) as c FROM documents").fetchone()["c"])
        op = "supersede" if status == "superseded" else ("update" if existing else "insert")
        log_data_change(
            store="documents",
            operation=op,
            count_before=count_before,
            count_after=count_after,
            affected_count=1,
            affected_ids_sample=[doc_id],
            actor=actor,
            reason=reason,
            component="webapp.chat_store",
        )
        return {
            "doc_id": doc_id,
            "filename": filename,
            "file_hash": file_hash,
            "version": version,
            "status": status,
            "uploaded_at": now,
            "chunk_count": chunk_count,
            "doc_type": doc_type,
        }

    def create_chunk(
        self,
        doc_id: str,
        content: str,
        block_type: str = "text",
        page: int = 0,
        bbox: list[float] | None = None,
        verification_status: str = "verified",
        *,
        actor: str = "ui",
        reason: str = "create_chunk",
    ) -> dict[str, Any]:
        """Manually creates a new chunk (e.g. for missed sections)."""
        cid = str(uuid.uuid4())
        bbox_json = json.dumps(bbox or [0.0, 0.0, 0.0, 0.0])
        chunks_before = self.count_chunks()
        rq_before = self.count_review_queue()
        with self._get_connection() as conn:
            conn.execute("""
                INSERT INTO chunks (
                    chunk_id, doc_id, page, bbox, block_type, parent_section_id,
                    verification_status, ocr_confidence, content, image_path, status
                ) VALUES (?, ?, ?, ?, ?, NULL, ?, 1.0, ?, NULL, 'active')
            """, (cid, doc_id, page, bbox_json, block_type, verification_status, content))
            conn.execute(
                "UPDATE documents SET chunk_count = (SELECT COUNT(*) FROM chunks WHERE doc_id = ?) WHERE doc_id = ?",
                (doc_id, doc_id),
            )
        chunks_after = self.count_chunks()
        rq_after = self.count_review_queue()
        log_data_change(
            store="chunks",
            operation="insert",
            count_before=chunks_before,
            count_after=chunks_after,
            affected_count=1,
            affected_ids_sample=[cid],
            actor=actor,
            reason=reason,
            component="webapp.chat_store",
        )
        if rq_after != rq_before:
            log_data_change(
                store="review_queue",
                operation="insert",
                count_before=rq_before,
                count_after=rq_after,
                affected_count=abs(rq_after - rq_before),
                affected_ids_sample=[cid],
                actor=actor,
                reason=reason,
                component="webapp.chat_store",
            )
        return {
            "chunk_id": cid,
            "doc_id": doc_id,
            "page": page,
            "bbox": bbox or [0.0, 0.0, 0.0, 0.0],
            "block_type": block_type,
            "verification_status": verification_status,
            "content": content,
            "ocr_confidence": 1.0,
        }

    def save_chunks(
        self,
        chunks: list[Any],
        *,
        actor: str = "ingestion",
        reason: str = "save_chunks",
    ) -> int:
        """Stores a list of Chunk Pydantic objects from ../pdf-qa-pipeline into SQLite."""
        if not chunks:
            return 0
        chunks_before = self.count_chunks()
        rq_before = self.count_review_queue()
        records = []
        sample_ids: list[str] = []
        rq_sample_ids: list[str] = []
        for c in chunks:
            # Supports both Pydantic Chunk objects and dict representations
            if isinstance(c, dict):
                cid = c.get("chunk_id")
                did = c.get("doc_id")
                page = c.get("page", 0)
                bbox = c.get("bbox", [])
                btype = c.get("block_type", "text")
                sec_id = c.get("parent_section_id")
                vstatus = c.get("verification_status", "pending")
                conf = c.get("ocr_confidence")
                content = c.get("content", "")
                img_path = c.get("image_path")
                status = c.get("status", "active")
            else:
                cid = getattr(c, "chunk_id", None)
                did = getattr(c, "doc_id", None)
                page = getattr(c, "page", 0)
                bbox = getattr(c, "bbox", [])
                btype = getattr(c, "block_type", "text")
                sec_id = getattr(c, "parent_section_id", None)
                vstatus = getattr(c, "verification_status", "pending")
                conf = getattr(c, "ocr_confidence", None)
                content = getattr(c, "content", "")
                img_path = getattr(c, "image_path", None)
                status = getattr(c, "status", "active")

            if cid and len(sample_ids) < 20:
                sample_ids.append(str(cid))
            if vstatus in ("pending", "unverified") and cid and len(rq_sample_ids) < 20:
                rq_sample_ids.append(str(cid))

            records.append((
                cid,
                did,
                page,
                json.dumps(bbox) if isinstance(bbox, list) else str(bbox),
                btype,
                sec_id,
                vstatus,
                conf,
                content,
                img_path,
                status,
            ))

        with self._get_connection() as conn:
            conn.executemany("""
                INSERT OR REPLACE INTO chunks (
                    chunk_id, doc_id, page, bbox, block_type, parent_section_id,
                    verification_status, ocr_confidence, content, image_path, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, records)

            # Update document chunk count
            if chunks:
                doc_id = records[0][1]
                conn.execute(
                    "UPDATE documents SET chunk_count = (SELECT COUNT(*) FROM chunks WHERE doc_id = ?) WHERE doc_id = ?",
                    (doc_id, doc_id),
                )
        chunks_after = self.count_chunks()
        rq_after = self.count_review_queue()
        log_data_change(
            store="chunks",
            operation="insert",
            count_before=chunks_before,
            count_after=chunks_after,
            affected_count=len(records),
            affected_ids_sample=sample_ids,
            actor=actor,
            reason=reason,
            component="webapp.chat_store",
        )
        log_data_change(
            store="review_queue",
            operation="insert",
            count_before=rq_before,
            count_after=rq_after,
            affected_count=max(0, rq_after - rq_before) or len(rq_sample_ids),
            affected_ids_sample=rq_sample_ids,
            actor=actor,
            reason=reason,
            component="webapp.chat_store",
        )
        return len(records)

    def list_documents(self) -> list[dict[str, Any]]:
        """Lists all ingested documents."""
        with self._get_connection() as conn:
            rows = conn.execute("SELECT * FROM documents ORDER BY uploaded_at DESC").fetchall()
            return [dict(r) for r in rows]

    def get_document(self, doc_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single document by doc_id."""
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
            return dict(row) if row else None

    def get_chunks(self, doc_id: str) -> list[dict[str, Any]]:
        """Retrieves all chunks belonging to a document."""
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM chunks WHERE doc_id = ? ORDER BY page ASC, rowid ASC",
                (doc_id,),
            ).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                try:
                    d["bbox"] = json.loads(d["bbox"])
                except Exception:
                    pass
                result.append(d)
            return result

    def get_chunk(self, chunk_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single chunk by chunk_id, joining document metadata."""
        with self._get_connection() as conn:
            row = conn.execute(
                """
                SELECT c.*, d.filename, d.version
                FROM chunks c
                LEFT JOIN documents d ON c.doc_id = d.doc_id
                WHERE c.chunk_id = ?
                """,
                (chunk_id,),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            try:
                d["bbox"] = json.loads(d["bbox"])
            except Exception:
                pass
            return d

    # -------------------------------------------------------------------------
    # Review Queue Operations
    # -------------------------------------------------------------------------

    def get_review_queue(self) -> list[dict[str, Any]]:
        """Returns all chunks needing review (pending or unverified), grouped by document."""
        with self._get_connection() as conn:
            rows = conn.execute("""
                SELECT c.*, d.filename, d.version
                FROM chunks c
                JOIN documents d ON c.doc_id = d.doc_id
                WHERE c.verification_status IN ('pending', 'unverified')
                AND d.status = 'active'
                ORDER BY d.uploaded_at DESC, c.page ASC, c.rowid ASC
            """).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                try:
                    d["bbox"] = json.loads(d["bbox"])
                except Exception:
                    pass
                result.append(d)
            return result

    def get_review_stats(self) -> dict[str, int]:
        """Returns chunk counts by verification_status across all active documents."""
        with self._get_connection() as conn:
            rows = conn.execute("""
                SELECT c.verification_status, COUNT(*) as count
                FROM chunks c
                JOIN documents d ON c.doc_id = d.doc_id
                WHERE d.status = 'active'
                GROUP BY c.verification_status
            """).fetchall()
            stats = {"pending": 0, "unverified": 0, "verified": 0, "rejected": 0, "total": 0}
            for r in rows:
                key = r["verification_status"]
                if key in stats:
                    stats[key] = r["count"]
                stats["total"] += r["count"]
            return stats

    def update_chunk(
        self,
        chunk_id: str,
        updates: dict[str, Any],
        *,
        actor: str = "ui",
        reason: str = "update_chunk",
    ) -> bool:
        """Updates a chunk's verification_status, content, and/or block_type."""
        allowed_fields = {"verification_status", "content", "block_type"}
        filtered = {k: v for k, v in updates.items() if k in allowed_fields}
        if not filtered:
            return False
        chunks_before = self.count_chunks()
        rq_before = self.count_review_queue()
        set_clause = ", ".join(f"{k} = ?" for k in filtered)
        values = list(filtered.values()) + [chunk_id]
        with self._get_connection() as conn:
            cur = conn.execute(
                f"UPDATE chunks SET {set_clause} WHERE chunk_id = ?", values
            )
            changed = cur.rowcount > 0
        if changed:
            chunks_after = self.count_chunks()
            rq_after = self.count_review_queue()
            log_data_change(
                store="chunks",
                operation="update",
                count_before=chunks_before,
                count_after=chunks_after,
                affected_count=1,
                affected_ids_sample=[chunk_id],
                actor=actor,
                reason=reason,
                component="webapp.chat_store",
            )
            if rq_before != rq_after or "verification_status" in filtered:
                log_data_change(
                    store="review_queue",
                    operation="update",
                    count_before=rq_before,
                    count_after=rq_after,
                    affected_count=1,
                    affected_ids_sample=[chunk_id],
                    actor=actor,
                    reason=reason,
                    component="webapp.chat_store",
                )
        return changed

    def bulk_approve_document_chunks(
        self,
        doc_id: str,
        *,
        actor: str = "ui",
        reason: str = "bulk_approve_document_chunks",
    ) -> int:
        """Sets all pending/unverified chunks for a document to 'verified'."""
        chunks_before = self.count_chunks()
        rq_before = self.count_review_queue()
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT chunk_id FROM chunks WHERE doc_id = ? AND verification_status IN ('pending', 'unverified') LIMIT 20",
                (doc_id,),
            ).fetchall()
            sample_ids = [r["chunk_id"] for r in rows]
            cur = conn.execute(
                "UPDATE chunks SET verification_status = 'verified' WHERE doc_id = ? AND verification_status IN ('pending', 'unverified')",
                (doc_id,),
            )
            affected = int(cur.rowcount)
        if affected > 0:
            chunks_after = self.count_chunks()
            rq_after = self.count_review_queue()
            log_data_change(
                store="chunks",
                operation="update",
                count_before=chunks_before,
                count_after=chunks_after,
                affected_count=affected,
                affected_ids_sample=sample_ids,
                actor=actor,
                reason=reason,
                component="webapp.chat_store",
            )
            log_data_change(
                store="review_queue",
                operation="update",
                count_before=rq_before,
                count_after=rq_after,
                affected_count=affected,
                affected_ids_sample=sample_ids,
                actor=actor,
                reason=reason,
                component="webapp.chat_store",
            )
        return affected

    def clear_all_documents(
        self,
        *,
        actor: str = "ui",
        reason: str = "clear_all_documents",
        backup_path: Optional[str] = None,
        log_event: bool = True,
    ) -> dict[str, Any]:
        """Deletes all chunks and documents records from SQLite."""
        with self._get_connection() as conn:
            chunks_before = int(conn.execute("SELECT COUNT(*) as c FROM chunks").fetchone()["c"])
            docs_before = int(conn.execute("SELECT COUNT(*) as c FROM documents").fetchone()["c"])
            rq_before = int(
                conn.execute(
                    """
                    SELECT COUNT(*) as c
                    FROM chunks c
                    JOIN documents d ON c.doc_id = d.doc_id
                    WHERE c.verification_status IN ('pending', 'unverified')
                    AND d.status = 'active'
                    """
                ).fetchone()["c"]
            )
            sample_chunks = [
                r["chunk_id"]
                for r in conn.execute("SELECT chunk_id FROM chunks LIMIT 20").fetchall()
            ]
            sample_rq = [
                r["chunk_id"]
                for r in conn.execute(
                    """
                    SELECT c.chunk_id
                    FROM chunks c
                    JOIN documents d ON c.doc_id = d.doc_id
                    WHERE c.verification_status IN ('pending', 'unverified')
                    AND d.status = 'active'
                    LIMIT 20
                    """
                ).fetchall()
            ]
            sample_docs = [
                r["doc_id"]
                for r in conn.execute("SELECT doc_id FROM documents LIMIT 20").fetchall()
            ]
            conn.execute("DELETE FROM chunks")
            conn.execute("DELETE FROM documents")
            conn.commit()
        if log_event:
            log_data_change(
                store="chunks",
                operation="clear",
                count_before=chunks_before,
                count_after=0,
                affected_count=chunks_before,
                affected_ids_sample=sample_chunks,
                actor=actor,
                reason=reason,
                backup_path=backup_path,
                component="webapp.chat_store",
            )
            log_data_change(
                store="review_queue",
                operation="clear",
                count_before=rq_before,
                count_after=0,
                affected_count=rq_before,
                affected_ids_sample=sample_rq,
                actor=actor,
                reason=reason,
                backup_path=backup_path,
                component="webapp.chat_store",
            )
            log_data_change(
                store="documents",
                operation="clear",
                count_before=docs_before,
                count_after=0,
                affected_count=docs_before,
                affected_ids_sample=sample_docs,
                actor=actor,
                reason=reason,
                backup_path=backup_path,
                component="webapp.chat_store",
            )
        return {
            "chunks_before": chunks_before,
            "review_queue_before": rq_before,
            "documents_before": docs_before,
            "sample_chunks": sample_chunks,
            "sample_review_queue": sample_rq,
            "sample_documents": sample_docs,
        }


# Global singleton instance for easy import across route modules
chat_store = ChatStore()
