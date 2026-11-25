"""SQLite WAL persistence for the human-in-the-loop review queue."""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from review.models import ChunkEdit, ReviewItem
from storage.models import Chunk

logger = logging.getLogger("review.db")

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REVIEW_DB_PATH = REPO_ROOT / "data" / "state" / "review.db"


class ReviewDB:
    """Manages the review queue SQLite database."""

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        self.db_path = Path(db_path or DEFAULT_REVIEW_DB_PATH).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_db(self) -> None:
        with self._get_connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS review_items (
                    item_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    url_or_page TEXT NOT NULL,
                    version INTEGER DEFAULT 1,
                    status TEXT NOT NULL,
                    flags TEXT NOT NULL,
                    reviewer TEXT,
                    note TEXT,
                    created_at TEXT NOT NULL,
                    decided_at TEXT,
                    page_title TEXT,
                    doc_status TEXT,
                    doc_class TEXT,
                    raw_content_preview TEXT,
                    cleaned_markdown TEXT,
                    content_hash TEXT,
                    diff_summary TEXT
                );
                """)
            try:
                conn.execute("ALTER TABLE review_items ADD COLUMN diff_summary TEXT DEFAULT NULL;")
            except Exception:
                pass
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS staged_chunks (
                    chunk_id TEXT PRIMARY KEY,
                    item_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'staged',
                    FOREIGN KEY(item_id) REFERENCES review_items(item_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS chunk_edits (
                    edit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chunk_id TEXT NOT NULL,
                    original TEXT NOT NULL,
                    edited TEXT NOT NULL,
                    reviewer TEXT NOT NULL,
                    ts TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rejected_hashes (
                    content_hash TEXT PRIMARY KEY,
                    source_id TEXT,
                    reason TEXT,
                    rejected_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_review_status ON review_items(status);
                CREATE INDEX IF NOT EXISTS idx_review_source ON review_items(source_id);
                CREATE INDEX IF NOT EXISTS idx_staged_chunks_item ON staged_chunks(item_id);
            """)

    def insert_review_item(self, item: ReviewItem, chunks: Optional[List[Chunk]] = None) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO review_items (
                    item_id, kind, source_id, url_or_page, version, status, flags,
                    reviewer, note, created_at, decided_at, page_title, doc_status,
                    doc_class, raw_content_preview, cleaned_markdown, content_hash, diff_summary
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.item_id,
                    item.kind,
                    item.source_id,
                    item.url_or_page,
                    item.version,
                    item.status,
                    json.dumps(item.flags),
                    item.reviewer,
                    item.note,
                    item.created_at.isoformat(),
                    item.decided_at.isoformat() if item.decided_at else None,
                    item.page_title,
                    item.doc_status,
                    item.doc_class,
                    item.raw_content_preview,
                    item.cleaned_markdown,
                    item.content_hash,
                    item.diff_summary,
                ),
            )

            if chunks:
                for c in chunks:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO staged_chunks (chunk_id, item_id, payload, status)
                        VALUES (?, ?, ?, ?)
                        """,
                        (c.chunk_id, item.item_id, c.model_dump_json(), c.verification_status),
                    )

    def save_item(self, item: ReviewItem, chunks: Optional[List[Chunk]] = None) -> None:
        """Alias for insert_review_item."""
        self.insert_review_item(item, chunks)

    def get_review_item(self, item_id: str) -> Optional[ReviewItem]:
        with self._get_connection() as conn:
            row = conn.execute("SELECT * FROM review_items WHERE item_id = ?", (item_id,)).fetchone()
            if not row:
                return None
            return self._row_to_item(row)

    def list_review_items(
        self,
        status: Optional[str] = None,
        source_id: Optional[str] = None,
        flag: Optional[str] = None,
    ) -> List[ReviewItem]:
        query = "SELECT * FROM review_items WHERE 1=1"
        params: List[Any] = []

        if status:
            query += " AND status = ?"
            params.append(status)
        if source_id:
            query += " AND source_id = ?"
            params.append(source_id)

        with self._get_connection() as conn:
            rows = conn.execute(query + " ORDER BY created_at DESC", params).fetchall()
            items = [self._row_to_item(r) for r in rows]

            if flag:
                items = [it for it in items if flag in it.flags]

            return items

    def get_staged_chunks(self, item_id: str) -> List[Chunk]:
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT payload FROM staged_chunks WHERE item_id = ?", (item_id,)
            ).fetchall()
            return [Chunk.model_validate_json(r["payload"]) for r in rows]

    def update_staged_chunk(self, chunk_id: str, updated_chunk: Chunk) -> bool:
        with self._get_connection() as conn:
            cur = conn.execute(
                """
                UPDATE staged_chunks
                SET payload = ?, status = ?
                WHERE chunk_id = ?
                """,
                (updated_chunk.model_dump_json(), updated_chunk.verification_status, chunk_id),
            )
            return cur.rowcount > 0

    def record_chunk_edit(self, edit: ChunkEdit) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO chunk_edits (chunk_id, original, edited, reviewer, ts)
                VALUES (?, ?, ?, ?, ?)
                """,
                (edit.chunk_id, edit.original, edit.edited, edit.reviewer, edit.ts.isoformat()),
            )

    def update_item_status(
        self,
        item_id: str,
        status: str,
        reviewer: str = "local",
        note: Optional[str] = None,
    ) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            cur = conn.execute(
                """
                UPDATE review_items
                SET status = ?, reviewer = ?, note = ?, decided_at = ?
                WHERE item_id = ?
                """,
                (status, reviewer, note, now_iso, item_id),
            )
            return cur.rowcount > 0

    def record_rejected_hash(self, content_hash: str, source_id: str, reason: str) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO rejected_hashes (content_hash, source_id, reason, rejected_at)
                VALUES (?, ?, ?, ?)
                """,
                (content_hash, source_id, reason, now_iso),
            )

    def is_hash_rejected(self, content_hash: str) -> bool:
        if not content_hash:
            return False
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM rejected_hashes WHERE content_hash = ?", (content_hash,)
            ).fetchone()
            return row is not None

    def _row_to_item(self, row: sqlite3.Row) -> ReviewItem:
        return ReviewItem(
            item_id=row["item_id"],
            kind=row["kind"],
            source_id=row["source_id"],
            url_or_page=row["url_or_page"],
            version=row["version"],
            status=row["status"],
            flags=json.loads(row["flags"]) if row["flags"] else [],
            reviewer=row["reviewer"],
            note=row["note"],
            created_at=datetime.fromisoformat(row["created_at"]),
            decided_at=datetime.fromisoformat(row["decided_at"]) if row["decided_at"] else None,
            page_title=row["page_title"],
            doc_status=row["doc_status"],
            doc_class=row["doc_class"],
            raw_content_preview=row["raw_content_preview"],
            cleaned_markdown=row["cleaned_markdown"],
            content_hash=row["content_hash"],
            diff_summary=row["diff_summary"] if "diff_summary" in row.keys() else None,
        )

    def get_latest_item_for_url(self, url_or_page: str) -> Optional[ReviewItem]:
        """Retrieves the highest-version review item for a given URL."""
        with self._get_connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM review_items
                WHERE url_or_page = ?
                ORDER BY version DESC, created_at DESC
                LIMIT 1
                """,
                (url_or_page,),
            ).fetchone()
            if row:
                return self._row_to_item(row)
        return None

    def get_approved_chunks_for_url(self, url_or_page: str) -> List[Chunk]:
        """Retrieves chunks from the most recent approved review item for a given URL."""
        with self._get_connection() as conn:
            item_row = conn.execute(
                """
                SELECT item_id FROM review_items
                WHERE url_or_page = ? AND status = 'approved'
                ORDER BY version DESC, created_at DESC
                LIMIT 1
                """,
                (url_or_page,),
            ).fetchone()
            if not item_row:
                return []
            item_id = str(item_row["item_id"])
            chunk_rows = conn.execute(
                "SELECT payload FROM staged_chunks WHERE item_id = ?",
                (item_id,),
            ).fetchall()
            chunks: List[Chunk] = []
            for cr in chunk_rows:
                try:
                    chunks.append(Chunk.model_validate_json(cr["payload"]))
                except Exception:
                    pass
            return chunks
