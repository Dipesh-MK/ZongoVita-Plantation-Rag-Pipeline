"""SQLite persistence layer for chat sessions, messages, LLM settings, and ingested chunks.

Provides persistent storage across app restarts for:
1. Chat sessions and full conversation message history
2. Active LLM backend configuration (Ollama, OpenRouter, OpenAI-compatible)
3. Ingested documents metadata and extracted chunks (storing Chunk models from ../pdf-qa-pipeline)
"""

import hashlib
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

                CREATE TABLE IF NOT EXISTS roles (
                    id TEXT PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    description TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    full_name TEXT NOT NULL,
                    email TEXT UNIQUE,
                    password_hash TEXT NOT NULL,
                    roles_json TEXT NOT NULL DEFAULT '["Plantation Worker"]',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_messages_session ON chat_messages(session_id);
                CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
                CREATE INDEX IF NOT EXISTS idx_users_username ON users(username);
                CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
            """)
            try:
                conn.execute("ALTER TABLE documents ADD COLUMN doc_type TEXT DEFAULT 'digital'")
            except Exception:
                pass
            try:
                conn.execute("ALTER TABLE documents ADD COLUMN allowed_roles TEXT DEFAULT '[\"all\"]'")
            except Exception:
                pass
            try:
                conn.execute("ALTER TABLE chat_messages ADD COLUMN citations_json TEXT NOT NULL DEFAULT '[]'")
            except Exception:
                pass

            # Seed default custom roles if empty
            cur = conn.execute("SELECT COUNT(*) as c FROM roles").fetchone()
            if cur and int(cur["c"]) == 0:
                now_str = datetime.utcnow().isoformat()
                default_roles = [
                    ("role_worker", "Plantation Worker", "Field agricultural staff and harvesters", now_str),
                    ("role_agronomist", "Field Agronomist", "Soil, nutrient, and crop health specialists", now_str),
                    ("role_accountant", "Accountant", "Finance, ledger, payroll, and audit staff", now_str),
                    ("role_engineer", "Maintenance Engineer", "Heavy machinery, pump, and electrical engineers", now_str),
                    ("role_hr", "HR Officer", "Human resources, benefits, and labor compliance", now_str),
                    ("role_admin", "Admin", "Superuser with access to all domains and settings", now_str),
                ]
                conn.executemany(
                    "INSERT OR IGNORE INTO roles (id, name, description, created_at) VALUES (?, ?, ?, ?)",
                    default_roles,
                )

            # Seed default demo users if empty
            user_cur = conn.execute("SELECT COUNT(*) as c FROM users").fetchone()
            if user_cur and int(user_cur["c"]) == 0:
                now_str = datetime.utcnow().isoformat()
                demo_users = [
                    ("usr_admin", "admin", "System Administrator", "admin@plantdoc.ai", self._hash_password("admin"), json.dumps(["Admin"]), 1, now_str, now_str),
                    ("usr_worker", "worker1", "Kwame Mensah", "kwame.mensah@plantdoc.ai", self._hash_password("user123"), json.dumps(["Plantation Worker"]), 1, now_str, now_str),
                    ("usr_accountant", "accountant1", "Abena Osei", "abena.osei@plantdoc.ai", self._hash_password("user123"), json.dumps(["Accountant"]), 1, now_str, now_str),
                    ("usr_engineer", "engineer1", "Kofi Boateng", "kofi.boateng@plantdoc.ai", self._hash_password("user123"), json.dumps(["Maintenance Engineer"]), 1, now_str, now_str),
                    ("usr_agronomist", "agronomist1", "Ama Serwaa", "ama.serwaa@plantdoc.ai", self._hash_password("user123"), json.dumps(["Field Agronomist", "Plantation Worker"]), 1, now_str, now_str),
                ]
                conn.executemany(
                    "INSERT OR IGNORE INTO users (id, username, full_name, email, password_hash, roles_json, is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    demo_users,
                )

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
        allowed_roles: list[str] | None = None,
        *,
        actor: str = "ingestion",
        reason: str = "save_document",
    ) -> dict[str, Any]:
        """Saves ingested document metadata to SQLite."""
        now = datetime.utcnow().isoformat()
        roles_json = json.dumps(list(allowed_roles) if allowed_roles else ["all"])
        with self._get_connection() as conn:
            count_before = int(conn.execute("SELECT COUNT(*) as c FROM documents").fetchone()["c"])
            existing = conn.execute("SELECT doc_id FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
            conn.execute("""
                INSERT INTO documents (doc_id, filename, file_hash, version, status, uploaded_at, chunk_count, doc_type, allowed_roles)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET
                    version = excluded.version,
                    status = excluded.status,
                    chunk_count = excluded.chunk_count,
                    doc_type = excluded.doc_type,
                    allowed_roles = excluded.allowed_roles
            """, (doc_id, filename, file_hash, version, status, now, chunk_count, doc_type, roles_json))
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
            docs = []
            for r in rows:
                d = dict(r)
                if isinstance(d.get("allowed_roles"), str):
                    try:
                        d["allowed_roles"] = json.loads(d["allowed_roles"])
                    except Exception:
                        d["allowed_roles"] = [d["allowed_roles"]] if d["allowed_roles"] else ["all"]
                elif not d.get("allowed_roles"):
                    d["allowed_roles"] = ["all"]
                docs.append(d)
            return docs

    def get_document(self, doc_id: str) -> Optional[dict[str, Any]]:
        """Retrieves a single document by doc_id."""
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            if isinstance(d.get("allowed_roles"), str):
                try:
                    d["allowed_roles"] = json.loads(d["allowed_roles"])
                except Exception:
                    d["allowed_roles"] = [d["allowed_roles"]] if d["allowed_roles"] else ["all"]
            elif not d.get("allowed_roles"):
                d["allowed_roles"] = ["all"]
            return d

    def update_document_roles(self, doc_id: str, allowed_roles: list[str]) -> bool:
        """Updates the allowed_roles for a document."""
        roles_json = json.dumps(list(allowed_roles) if allowed_roles else ["all"])
        with self._get_connection() as conn:
            conn.execute("UPDATE documents SET allowed_roles = ? WHERE doc_id = ?", (roles_json, doc_id))
        return True

    def delete_document(self, doc_id: str, *, actor: str = "ui", reason: str = "delete_document") -> bool:
        """Permanently deletes a document and all its chunks from SQLite."""
        chunks_before = self.count_chunks()
        docs_before = self.count_documents()
        with self._get_connection() as conn:
            cur1 = conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            deleted_chunks = cur1.rowcount
            cur2 = conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
            deleted_docs = cur2.rowcount
        if deleted_docs > 0:
            log_data_change(
                store="documents",
                operation="delete",
                count_before=docs_before,
                count_after=self.count_documents(),
                affected_count=deleted_docs,
                affected_ids_sample=[doc_id],
                actor=actor,
                reason=reason,
                component="webapp.chat_store",
            )
            if deleted_chunks > 0:
                log_data_change(
                    store="chunks",
                    operation="delete",
                    count_before=chunks_before,
                    count_after=self.count_chunks(),
                    affected_count=deleted_chunks,
                    actor=actor,
                    reason=reason,
                    component="webapp.chat_store",
                )
            return True
        return False

    # -------------------------------------------------------------------------
    # Roles Management
    # -------------------------------------------------------------------------

    def get_roles(self) -> list[dict[str, Any]]:
        """Returns all configured roles."""
        with self._get_connection() as conn:
            rows = conn.execute("SELECT * FROM roles ORDER BY name ASC").fetchall()
            return [dict(r) for r in rows]

    def add_role(self, name: str, description: str = "") -> dict[str, Any]:
        """Creates a new custom role."""
        clean_name = name.strip()
        rid = f"role_{uuid.uuid4().hex[:8]}"
        now = datetime.utcnow().isoformat()
        with self._get_connection() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO roles (id, name, description, created_at) VALUES (?, ?, ?, ?)",
                (rid, clean_name, description.strip(), now),
            )
        return {"id": rid, "name": clean_name, "description": description.strip(), "created_at": now}

    def delete_role(self, name: str) -> bool:
        """Deletes a role by name."""
        with self._get_connection() as conn:
            res = conn.execute("DELETE FROM roles WHERE name = ?", (name.strip(),))
            return res.rowcount > 0

    # -------------------------------------------------------------------------
    # User Authentication & Role Management (RBAC)
    # -------------------------------------------------------------------------

    def _hash_password(self, password: str) -> str:
        """Generates salted PBKDF2-HMAC-SHA256 password hash."""
        salt = os.urandom(16).hex()
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 100000)
        return f"{salt}${dk.hex()}"

    def _verify_password(self, password: str, hashed: str) -> bool:
        """Verifies plaintext password against salted hash."""
        try:
            salt, dk_hex = hashed.split("$")
            dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 100000)
            return dk.hex() == dk_hex
        except Exception:
            return False

    def create_user(
        self,
        username: str,
        full_name: str,
        password: str,
        email: Optional[str] = None,
        roles: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Creates a new user record with assigned roles."""
        clean_user = username.strip().lower()
        clean_name = full_name.strip()
        clean_email = email.strip().lower() if email else None
        user_roles = roles if roles is not None else ["Plantation Worker"]

        with self._get_connection() as conn:
            # Check existing username
            exists = conn.execute("SELECT 1 FROM users WHERE username = ?", (clean_user,)).fetchone()
            if exists:
                raise ValueError(f"Username '{clean_user}' is already taken.")
            if clean_email:
                email_exists = conn.execute("SELECT 1 FROM users WHERE email = ?", (clean_email,)).fetchone()
                if email_exists:
                    raise ValueError(f"Email '{clean_email}' is already registered.")

            uid = f"usr_{uuid.uuid4().hex[:10]}"
            now_str = datetime.utcnow().isoformat()
            pwd_hash = self._hash_password(password)
            roles_json = json.dumps(user_roles)

            conn.execute(
                """
                INSERT INTO users (id, username, full_name, email, password_hash, roles_json, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (uid, clean_user, clean_name, clean_email, pwd_hash, roles_json, now_str, now_str),
            )

        return {
            "id": uid,
            "username": clean_user,
            "full_name": clean_name,
            "email": clean_email,
            "roles": user_roles,
            "is_active": 1,
            "created_at": now_str,
        }

    def authenticate_user(self, username: str, password: str) -> Optional[dict[str, Any]]:
        """Validates credentials by username or email and returns user dict."""
        identifier = username.strip().lower()
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE (username = ? OR email = ?) AND is_active = 1",
                (identifier, identifier),
            ).fetchone()
            if not row:
                return None
            if not self._verify_password(password, row["password_hash"]):
                return None

            user_dict = dict(row)
            try:
                user_dict["roles"] = json.loads(user_dict.get("roles_json", "[]"))
            except Exception:
                user_dict["roles"] = []
            user_dict.pop("password_hash", None)
            user_dict.pop("roles_json", None)
            return user_dict

    def get_user(self, user_id: str) -> Optional[dict[str, Any]]:
        """Retrieves user profile by ID."""
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                return None
            user_dict = dict(row)
            try:
                user_dict["roles"] = json.loads(user_dict.get("roles_json", "[]"))
            except Exception:
                user_dict["roles"] = []
            user_dict.pop("password_hash", None)
            user_dict.pop("roles_json", None)
            return user_dict

    def list_users(
        self,
        search: Optional[str] = None,
        role: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Lists users with search, role filter, and server-side pagination for thousands of users."""
        conditions = ["is_active = 1"]
        params: list[Any] = []

        if search and search.strip():
            s = f"%{search.strip().lower()}%"
            conditions.append("(LOWER(username) LIKE ? OR LOWER(full_name) LIKE ? OR LOWER(COALESCE(email, '')) LIKE ?)")
            params.extend([s, s, s])

        if role and role.strip() and role != "all":
            r_str = f'%"{role.strip()}"%'
            conditions.append("roles_json LIKE ?")
            params.append(r_str)

        where_clause = " WHERE " + " AND ".join(conditions)

        with self._get_connection() as conn:
            count_row = conn.execute(f"SELECT COUNT(*) as c FROM users{where_clause}", params).fetchone()
            total = int(count_row["c"]) if count_row else 0

            query = f"""
                SELECT id, username, full_name, email, roles_json, is_active, created_at, updated_at
                FROM users
                {where_clause}
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
            """
            rows = conn.execute(query, params + [limit, offset]).fetchall()

            users = []
            for r in rows:
                ud = dict(r)
                try:
                    ud["roles"] = json.loads(ud.get("roles_json", "[]"))
                except Exception:
                    ud["roles"] = []
                ud.pop("roles_json", None)
                users.append(ud)

            return {
                "users": users,
                "total": total,
                "limit": limit,
                "offset": offset,
            }

    def update_user_roles(self, user_id: str, roles: list[str]) -> Optional[dict[str, Any]]:
        """Updates roles assigned to a user."""
        now_str = datetime.utcnow().isoformat()
        roles_json = json.dumps(roles)
        with self._get_connection() as conn:
            res = conn.execute(
                "UPDATE users SET roles_json = ?, updated_at = ? WHERE id = ?",
                (roles_json, now_str, user_id),
            )
            if res.rowcount == 0:
                return None
        return self.get_user(user_id)

    def bulk_update_user_roles(
        self,
        user_ids: list[str],
        action: str,
        roles: list[str],
    ) -> dict[str, Any]:
        """Performs bulk role assignments for hundreds or thousands of users."""
        if not user_ids or not roles:
            return {"updated_count": 0}

        action = action.lower()
        now_str = datetime.utcnow().isoformat()
        updated_count = 0

        with self._get_connection() as conn:
            for uid in user_ids:
                row = conn.execute("SELECT roles_json FROM users WHERE id = ?", (uid,)).fetchone()
                if not row:
                    continue
                try:
                    cur_roles = json.loads(row["roles_json"] or "[]")
                except Exception:
                    cur_roles = []

                if action == "add":
                    new_roles = list(dict.fromkeys(cur_roles + roles))
                elif action == "remove":
                    remove_set = set(roles)
                    new_roles = [r for r in cur_roles if r not in remove_set]
                elif action == "set":
                    new_roles = list(dict.fromkeys(roles))
                else:
                    continue

                conn.execute(
                    "UPDATE users SET roles_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(new_roles), now_str, uid),
                )
                updated_count += 1

        return {"updated_count": updated_count}

    def delete_user(self, user_id: str) -> bool:
        """Deletes a user account."""
        with self._get_connection() as conn:
            res = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            return res.rowcount > 0

    def seed_mock_users(self, count: int = 50) -> int:
        """Seeds realistic mock enterprise employees for large-scale directory testing."""
        first_names = [
            "Kofi", "Ama", "Kwame", "Abena", "Yaw", "Akua", "Kwesi", "Yaa",
            "Samuel", "Grace", "David", "Esther", "Emmanuel", "Mary", "Daniel",
            "Ruth", "Joseph", "Mercy", "Benjamin", "Comfort", "Michael", "Dorothy",
        ]
        last_names = [
            "Mensah", "Osei", "Boateng", "Appiah", "Agyeman", "Asante", "Darko",
            "Owusu", "Adjei", "Frimpong", "Quaye", "Tetteh", "Addison", "Kwarteng",
            "Sarpong", "Acheampong", "Amponsah", "Opoku", "Bonsu", "Antwi",
        ]
        available_roles = ["Plantation Worker", "Field Agronomist", "Accountant", "Maintenance Engineer", "HR Officer"]

        now_str = datetime.utcnow().isoformat()
        pwd_hash = self._hash_password("user123")
        created = 0

        with self._get_connection() as conn:
            for i in range(count):
                fn = first_names[i % len(first_names)]
                ln = last_names[(i * 3 + 7) % len(last_names)]
                fullname = f"{fn} {ln}"
                uname = f"{fn.lower()}.{ln.lower()}{i + 1}"
                email = f"{uname}@plantdoc.ai"

                # Assign 1 or 2 roles realistically
                primary_role = available_roles[i % len(available_roles)]
                assigned_roles = [primary_role]
                if i % 4 == 0 and primary_role != "Plantation Worker":
                    assigned_roles.append("Plantation Worker")  # multi-role worker/agronomist

                uid = f"usr_mock_{uuid.uuid4().hex[:8]}"
                try:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO users (id, username, full_name, email, password_hash, roles_json, is_active, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                        """,
                        (uid, uname, fullname, email, pwd_hash, json.dumps(assigned_roles), now_str, now_str),
                    )
                    created += 1
                except Exception:
                    pass

        return created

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
