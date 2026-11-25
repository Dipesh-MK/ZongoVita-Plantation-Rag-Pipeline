"""SQLite persistence layer for web crawl registry and URL state.

Database location: data/web/crawl.db
Uses WAL journal mode for concurrent read performance.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator, List, Optional, Tuple

import yaml

from webingest.config import DEFAULT_DB_PATH
from webingest.models import FetchLog, PageRecord, PageVersion, RunRecord, Source, UrlRecord, utc_now_iso

logger = logging.getLogger("webingest.db")


def init_crawl_db(db_path: Optional[Path | str] = None) -> Path:
    """Initializes the SQLite schema for crawl registry if not present."""
    path = Path(db_path or DEFAULT_DB_PATH).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(path, timeout=30.0) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")

        # 1. sources table
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sources (
                source_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                seed_urls TEXT NOT NULL,
                scope TEXT NOT NULL,
                include_patterns TEXT NOT NULL DEFAULT '[]',
                exclude_patterns TEXT NOT NULL DEFAULT '[]',
                max_depth INTEGER NOT NULL DEFAULT 3,
                max_pages INTEGER NOT NULL DEFAULT 100,
                content_types TEXT NOT NULL DEFAULT '["html", "pdf"]',
                relevance TEXT NOT NULL DEFAULT '{"keywords": [], "min_score": 0.0}',
                render TEXT NOT NULL DEFAULT 'auto',
                languages TEXT NOT NULL DEFAULT '["en"]',
                crawl_delay_override REAL DEFAULT NULL,
                license_note TEXT DEFAULT '',
                refresh_days INTEGER DEFAULT 14,
                status TEXT NOT NULL DEFAULT 'active',
                backend TEXT NOT NULL DEFAULT 'crawl4ai',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            """
        )

        # 2. urls table
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS urls (
                url_id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL REFERENCES sources(source_id) ON DELETE CASCADE,
                canonical_url TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'discovered',
                depth INTEGER NOT NULL DEFAULT 0,
                parent_url TEXT DEFAULT NULL,
                title TEXT DEFAULT '',
                relevance REAL DEFAULT 0.0,
                type TEXT NOT NULL DEFAULT 'html',
                est_size INTEGER DEFAULT 0,
                reason TEXT DEFAULT '',
                etag TEXT DEFAULT NULL,
                last_modified TEXT DEFAULT NULL,
                content_hash TEXT DEFAULT NULL,
                discovered_at TEXT NOT NULL,
                fetched_at TEXT DEFAULT NULL,
                last_checked TEXT DEFAULT NULL
            );
            """
        )

        # 3. pages table (per Section C)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pages (
                url TEXT PRIMARY KEY,
                source_name TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                first_seen TEXT NOT NULL,
                last_changed TEXT NOT NULL,
                last_checked TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pages_source ON pages (source_name);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pages_status ON pages (status);")

        # 4. page_versions table (per Section D)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS page_versions (
                version_id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                markdown TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                run_id TEXT NOT NULL DEFAULT ''
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_page_versions_url ON page_versions (url);")

        # 5. runs table (per Section C)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                started TEXT NOT NULL,
                finished TEXT,
                counts TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'running',
                dry_run INTEGER NOT NULL DEFAULT 0,
                warning TEXT
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_source ON runs (source);")

        # 6. sync_lock table (per Section F: single active sync lock)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sync_lock (
                lock_id INTEGER PRIMARY KEY CHECK (lock_id = 1),
                locked_by TEXT NOT NULL,
                locked_at TEXT NOT NULL,
                source TEXT NOT NULL,
                pid INTEGER NOT NULL
            );
            """
        )

        # Migrations for existing DBs
        try:
            conn.execute("ALTER TABLE sources ADD COLUMN status TEXT DEFAULT 'active';")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE sources ADD COLUMN backend TEXT DEFAULT 'crawl4ai';")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE sources ADD COLUMN enabled INTEGER DEFAULT 1;")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE urls ADD COLUMN last_checked TEXT DEFAULT NULL;")
        except Exception:
            pass
        conn.execute("CREATE INDEX IF NOT EXISTS idx_urls_source_status ON urls (source_id, status);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_urls_canonical ON urls (canonical_url);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_urls_relevance ON urls (relevance);")

        # 7. fetch_log table
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS fetch_log (
                log_id TEXT PRIMARY KEY,
                url_id TEXT REFERENCES urls(url_id) ON DELETE SET NULL,
                source_id TEXT REFERENCES sources(source_id) ON DELETE CASCADE,
                url TEXT NOT NULL,
                status_code INTEGER,
                fetch_time TEXT NOT NULL,
                elapsed_ms REAL,
                content_type TEXT,
                content_length INTEGER,
                etag TEXT,
                last_modified TEXT,
                robots_status TEXT,
                error_message TEXT,
                snapshot_path TEXT
            );
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_fetch_log_source ON fetch_log (source_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_fetch_log_url ON fetch_log (url_id);")

        conn.commit()

    return path


class CrawlDB:
    """Helper client for crawl.db operations."""

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        self.db_path = init_crawl_db(db_path)

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # Source operations
    def upsert_source(self, source: Source) -> None:
        row = source.to_row()
        cols = list(row.keys())
        placeholders = [f":{c}" for c in cols]
        updates = [f"{c} = excluded.{c}" for c in cols if c != "source_id"]

        sql = f"""
            INSERT INTO sources ({', '.join(cols)})
            VALUES ({', '.join(placeholders)})
            ON CONFLICT(source_id) DO UPDATE SET
            {', '.join(updates)}
        """
        with self.connection() as conn:
            conn.execute(sql, row)

    def get_source(self, identifier: str) -> Optional[Source]:
        with self.connection() as conn:
            cursor = conn.execute(
                "SELECT * FROM sources WHERE source_id = ? OR name = ?",
                (identifier, identifier),
            )
            row = cursor.fetchone()
            if row:
                return Source.from_row(dict(row))
        return None

    def list_sources(self) -> List[Source]:
        with self.connection() as conn:
            cursor = conn.execute("SELECT * FROM sources ORDER BY created_at DESC")
            return [Source.from_row(dict(r)) for r in cursor.fetchall()]

    def update_source_status(self, identifier: str, status: str) -> bool:
        """Updates source status (e.g. 'active', 'paused')."""
        with self.connection() as conn:
            cur = conn.execute(
                "UPDATE sources SET status = ? WHERE source_id = ? OR name = ?",
                (status, identifier, identifier),
            )
            return cur.rowcount > 0

    def delete_source(self, identifier: str) -> bool:
        """Deletes a source and cascades to its URLs."""
        with self.connection() as conn:
            cur = conn.execute(
                "DELETE FROM sources WHERE source_id = ? OR name = ?",
                (identifier, identifier),
            )
            return cur.rowcount > 0

    def save_source(self, source: Source) -> None:
        """Alias for upsert_source."""
        self.upsert_source(source)

    def get_source_stats(self, identifier: str) -> dict[str, int]:
        """Returns counts of URLs by status for a source."""
        src = self.get_source(identifier)
        target_id = src.source_id if src else identifier
        with self.connection() as conn:
            cur = conn.execute(
                "SELECT status, COUNT(*) as cnt FROM urls WHERE source_id = ? GROUP BY status",
                (target_id,),
            )
            stats: dict[str, int] = {"discovered": 0, "approved": 0, "fetched": 0, "skipped": 0, "failed": 0, "total": 0}
            for r in cur.fetchall():
                st = str(r["status"])
                stats[st] = int(r["cnt"])
                stats["total"] += int(r["cnt"])
            return stats

    # URL operations
    def upsert_url(self, url_record: UrlRecord) -> None:
        row = url_record.to_row()
        cols = list(row.keys())
        placeholders = [f":{c}" for c in cols]
        updates = [
            f"{c} = excluded.{c}"
            for c in cols
            if c not in ("url_id", "source_id", "canonical_url", "discovered_at")
        ]

        sql = f"""
            INSERT INTO urls ({', '.join(cols)})
            VALUES ({', '.join(placeholders)})
            ON CONFLICT(canonical_url) DO UPDATE SET
            {', '.join(updates)}
        """
        with self.connection() as conn:
            conn.execute(sql, row)

    def get_url(self, url_id: str) -> Optional[UrlRecord]:
        with self.connection() as conn:
            cursor = conn.execute("SELECT * FROM urls WHERE url_id = ?", (url_id,))
            row = cursor.fetchone()
            if row:
                return UrlRecord.from_row(dict(row))
        return None

    def get_url_by_canonical(self, canonical_url: str) -> Optional[UrlRecord]:
        with self.connection() as conn:
            cursor = conn.execute("SELECT * FROM urls WHERE canonical_url = ?", (canonical_url,))
            row = cursor.fetchone()
            if row:
                return UrlRecord.from_row(dict(row))
        return None

    def list_urls(
        self,
        source_id: str,
        status: Optional[str] = None,
        min_relevance: Optional[float] = None,
        limit: Optional[int] = None,
    ) -> List[UrlRecord]:
        query = "SELECT * FROM urls WHERE source_id = ?"
        params: list[Any] = [source_id]

        if status:
            query += " AND status = ?"
            params.append(status)
        if min_relevance is not None:
            query += " AND relevance >= ?"
            params.append(min_relevance)

        query += " ORDER BY relevance DESC, depth ASC"
        if limit:
            query += " LIMIT ?"
            params.append(limit)

        with self.connection() as conn:
            cursor = conn.execute(query, params)
            return [UrlRecord.from_row(dict(r)) for r in cursor.fetchall()]

    def count_urls(self, source_id: str, status: Optional[str] = None) -> int:
        query = "SELECT COUNT(*) FROM urls WHERE source_id = ?"
        params: list[Any] = [source_id]
        if status:
            query += " AND status = ?"
            params.append(status)

        with self.connection() as conn:
            cursor = conn.execute(query, params)
            return int(cursor.fetchone()[0])

    def update_url_status(
        self,
        url_id: str,
        status: str,
        reason: str = "",
        fetched_at: Optional[str] = None,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
        content_hash: Optional[str] = None,
    ) -> None:
        updates = ["status = ?", "reason = ?"]
        params: list[Any] = [status, reason]

        if fetched_at is not None:
            updates.append("fetched_at = ?")
            params.append(fetched_at)
        if etag is not None:
            updates.append("etag = ?")
            params.append(etag)
        if last_modified is not None:
            updates.append("last_modified = ?")
            params.append(last_modified)
        if content_hash is not None:
            updates.append("content_hash = ?")
            params.append(content_hash)

        params.append(url_id)
        sql = f"UPDATE urls SET {', '.join(updates)} WHERE url_id = ?"

        with self.connection() as conn:
            conn.execute(sql, params)

    def update_url_last_checked(self, url_id: str, last_checked: str) -> None:
        """Updates last_checked timestamp on a URL."""
        with self.connection() as conn:
            conn.execute("UPDATE urls SET last_checked = ? WHERE url_id = ?", (last_checked, url_id))

    def update_url_fetch_metadata(
        self,
        url_id: str,
        etag: Optional[str],
        last_modified: Optional[str],
        content_hash: Optional[str],
        fetched_at: str,
        last_checked: str,
        status: str = "fetched",
    ) -> None:
        """Updates fetch metadata and timestamps on a URL."""
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE urls SET
                    etag = ?,
                    last_modified = ?,
                    content_hash = ?,
                    fetched_at = ?,
                    last_checked = ?,
                    status = ?
                WHERE url_id = ?
                """,
                (etag, last_modified, content_hash, fetched_at, last_checked, status, url_id),
            )

    # Fetch log operations
    def add_fetch_log(self, log_entry: FetchLog) -> None:
        row = log_entry.to_row()
        cols = list(row.keys())
        placeholders = [f":{c}" for c in cols]
        sql = f"INSERT INTO fetch_log ({', '.join(cols)}) VALUES ({', '.join(placeholders)})"
        with self.connection() as conn:
            conn.execute(sql, row)

    def get_fetch_logs(
        self,
        url_id: Optional[str] = None,
        source_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[FetchLog]:
        query = "SELECT * FROM fetch_log"
        clauses = []
        params: list[Any] = []

        if url_id:
            clauses.append("url_id = ?")
            params.append(url_id)
        if source_id:
            clauses.append("source_id = ?")
            params.append(source_id)

        if clauses:
            query += " WHERE " + " AND ".join(clauses)

        query += " ORDER BY fetch_time DESC LIMIT ?"
        params.append(limit)

        with self.connection() as conn:
            cursor = conn.execute(query, params)
            return [FetchLog.from_row(dict(r)) for r in cursor.fetchall()]

    # -------------------------------------------------------------------------
    # Sync Lock Operations (Section F: Single active sync allowed; 409 if locked)
    # -------------------------------------------------------------------------
    def acquire_sync_lock(self, source: str, actor: str = "admin", pid: Optional[int] = None) -> Tuple[bool, Optional[dict[str, Any]]]:
        """Tries to acquire the single sync lock.

        Returns (True, None) on success, or (False, lock_info_dict) on conflict.
        """
        proc_pid = pid or os.getpid()
        now = utc_now_iso()
        with self.connection() as conn:
            # Check existing lock
            cur = conn.execute("SELECT locked_by, locked_at, source, pid FROM sync_lock WHERE lock_id = 1")
            row = cur.fetchone()
            if row:
                lock_info = {
                    "locked_by": row["locked_by"],
                    "locked_at": row["locked_at"],
                    "source": row["source"],
                    "pid": row["pid"],
                }
                # Check if process is still alive if on same machine
                try:
                    os.kill(row["pid"], 0)
                    # Process is alive, lock is valid
                    return False, lock_info
                except (OSError, ProcessLookupError):
                    # Stale lock, clear it
                    conn.execute("DELETE FROM sync_lock WHERE lock_id = 1")

            try:
                conn.execute(
                    "INSERT INTO sync_lock (lock_id, locked_by, locked_at, source, pid) VALUES (1, ?, ?, ?, ?)",
                    (actor, now, source, proc_pid),
                )
                return True, None
            except sqlite3.IntegrityError:
                cur = conn.execute("SELECT locked_by, locked_at, source, pid FROM sync_lock WHERE lock_id = 1")
                row = cur.fetchone()
                return False, dict(row) if row else None

    def release_sync_lock(self, actor: Optional[str] = None) -> bool:
        """Releases the sync lock."""
        with self.connection() as conn:
            cur = conn.execute("DELETE FROM sync_lock WHERE lock_id = 1")
            return cur.rowcount > 0

    def get_source_by_name(self, name: str) -> Optional[Source]:
        """Alias for get_source."""
        return self.get_source(name)

    def get_pages(self, source: Optional[str] = None, status: Optional[str] = None) -> List[PageRecord]:
        """Alias for get_pages_for_source."""
        return self.get_pages_for_source(source_name=source or "", status=status)

    def get_sync_lock_status(self) -> Optional[dict[str, Any]]:
        """Returns the current active sync lock if any."""
        with self.connection() as conn:
            cur = conn.execute("SELECT locked_by, locked_at, source, pid FROM sync_lock WHERE lock_id = 1")
            row = cur.fetchone()
            return dict(row) if row else None

    # -------------------------------------------------------------------------
    # Run Records Operations (Section C)
    # -------------------------------------------------------------------------
    def record_run_start(self, run_id: str, source: str, dry_run: bool = False) -> None:
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO runs (run_id, source, started, finished, counts, status, dry_run, warning)
                VALUES (?, ?, ?, NULL, '{}', 'running', ?, NULL)
                """,
                (run_id, source, now, 1 if dry_run else 0),
            )

    def record_run_finish(
        self,
        run_id: str,
        counts: dict[str, int],
        status: str = "success",
        warning: Optional[str] = None,
    ) -> None:
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE runs SET
                    finished = ?,
                    counts = ?,
                    status = ?,
                    warning = ?
                WHERE run_id = ?
                """,
                (now, json.dumps(counts), status, warning, run_id),
            )

    def get_runs(self, source: Optional[str] = None, limit: int = 50) -> List[RunRecord]:
        query = "SELECT * FROM runs"
        params: list[Any] = []
        if source:
            query += " WHERE source = ?"
            params.append(source)
        query += " ORDER BY started DESC LIMIT ?"
        params.append(limit)

        with self.connection() as conn:
            cur = conn.execute(query, params)
            rows = cur.fetchall()
            runs = []
            for r in rows:
                counts_dict = {}
                try:
                    counts_dict = json.loads(r["counts"])
                except Exception:
                    pass
                runs.append(
                    RunRecord(
                        run_id=r["run_id"],
                        source=r["source"],
                        started=r["started"],
                        finished=r["finished"],
                        counts=counts_dict,
                        status=r["status"],
                        dry_run=bool(r["dry_run"]),
                        warning=r["warning"],
                    )
                )
            return runs

    # -------------------------------------------------------------------------
    # Pages & Versioning Operations (Sections C & D)
    # -------------------------------------------------------------------------
    def get_page(self, url: str) -> Optional[PageRecord]:
        with self.connection() as conn:
            cur = conn.execute("SELECT * FROM pages WHERE url = ?", (url,))
            row = cur.fetchone()
            if not row:
                return None
            return PageRecord(
                url=row["url"],
                source_name=row["source_name"],
                content_hash=row["content_hash"],
                first_seen=row["first_seen"],
                last_changed=row["last_changed"],
                last_checked=row["last_checked"],
                status=row["status"],
            )

    def get_pages_for_source(self, source_name: Optional[str] = None, status: Optional[str] = None) -> List[PageRecord]:
        query = "SELECT * FROM pages WHERE 1=1"
        params: list[Any] = []
        if source_name:
            query += " AND source_name = ?"
            params.append(source_name)
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY last_checked DESC"

        with self.connection() as conn:
            cur = conn.execute(query, params)
            return [
                PageRecord(
                    url=r["url"],
                    source_name=r["source_name"],
                    content_hash=r["content_hash"],
                    first_seen=r["first_seen"],
                    last_changed=r["last_changed"],
                    last_checked=r["last_checked"],
                    status=r["status"],
                )
                for r in cur.fetchall()
            ]

    def upsert_page(
        self,
        url: str,
        source_name: str,
        content_hash: str,
        status: str = "active",
    ) -> Tuple[str, bool]:
        """Classifies and records a page URL as NEW, CHANGED, or UNCHANGED.

        Returns (classification, is_content_changed).
        """
        now = utc_now_iso()
        existing = self.get_page(url)

        if not existing:
            # NEW page
            with self.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO pages (url, source_name, content_hash, first_seen, last_changed, last_checked, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (url, source_name, content_hash, now, now, now, status),
                )
            return "NEW", True

        if existing.content_hash != content_hash:
            # CHANGED page
            with self.connection() as conn:
                conn.execute(
                    """
                    UPDATE pages SET
                        content_hash = ?,
                        last_changed = ?,
                        last_checked = ?,
                        status = ?
                    WHERE url = ?
                    """,
                    (content_hash, now, now, status, url),
                )
            return "CHANGED", True

        # UNCHANGED page: update last_checked only
        with self.connection() as conn:
            conn.execute(
                "UPDATE pages SET last_checked = ?, status = ? WHERE url = ?",
                (now, status, url),
            )
        return "UNCHANGED", False

    def record_page_version(self, url: str, content_hash: str, markdown: str, run_id: str = "") -> None:
        """Stores a historical markdown snapshot of a page version."""
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO page_versions (url, content_hash, markdown, captured_at, run_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                (url, content_hash, markdown, now, run_id),
            )

    def get_page_versions(self, url: str) -> List[PageVersion]:
        with self.connection() as conn:
            cur = conn.execute(
                "SELECT * FROM page_versions WHERE url = ? ORDER BY captured_at DESC",
                (url,),
            )
            return [
                PageVersion(
                    version_id=r["version_id"],
                    url=r["url"],
                    content_hash=r["content_hash"],
                    markdown=r["markdown"],
                    captured_at=r["captured_at"],
                    run_id=r["run_id"],
                )
                for r in cur.fetchall()
            ]

    def mark_page_removed(self, url: str, staged: bool = True) -> None:
        """Marks a page status as removal_pending (staged) or removed."""
        new_status = "removal_pending" if staged else "removed"
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute(
                "UPDATE pages SET status = ?, last_checked = ? WHERE url = ?",
                (new_status, now, url),
            )

    # -------------------------------------------------------------------------
    # Sources YAML Export / Import (Section A)
    # -------------------------------------------------------------------------
    def export_sources_yaml(self, out_path: Path | str) -> Path:
        """Exports registered sources to a YAML file with a commented placeholder."""
        target = Path(out_path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        sources = self.list_sources()

        data: list[dict[str, Any]] = []
        for s in sources:
            data.append({
                "name": s.name,
                "url": s.url,
                "enabled": s.enabled,
                "backend": s.backend,
                "limit": s.max_pages,
                "max_depth": s.max_depth,
                "include_paths": s.include_patterns,
                "exclude_paths": s.exclude_patterns,
                "render": s.render,
                "refresh_days": s.refresh_days,
                "license_note": s.license_note,
                "relevance_keywords": s.relevance.keywords,
            })

        header = (
            "# =============================================================================\n"
            "# Config-driven Web Knowledge Base Sources\n"
            "# =============================================================================\n"
            "# Placeholder template (uncomment to add):\n"
            "# - name: Example Docs\n"
            "#   url: https://example.test/docs\n"
            "#   enabled: true\n"
            "#   backend: crawl4ai\n"
            "#   limit: 100\n"
            "#   max_depth: 3\n"
            "#   include_paths: ['/docs/.*']\n"
            "#   exclude_paths: ['/docs/archive/.*']\n"
            "#   render: auto\n"
            "#   refresh_days: 14\n"
            "#   license_note: Public Domain\n"
            "#   relevance_keywords: ['guidance', 'specification']\n"
            "# =============================================================================\n\n"
        )
        content = header + yaml.dump(data, sort_keys=False, default_flow_style=False)
        target.write_text(content, encoding="utf-8")
        return target

    def import_sources_yaml(self, in_path: Path | str) -> int:
        """Imports sources from a YAML file, creating or updating them by unique name."""
        source_file = Path(in_path).resolve()
        if not source_file.exists():
            return 0
        raw_text = source_file.read_text(encoding="utf-8")
        entries = yaml.safe_load(raw_text) or []
        count = 0

        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("name") or not entry.get("url"):
                continue
            name = str(entry["name"]).strip()
            seed_url = str(entry["url"]).strip()
            existing = self.get_source_by_name(name)

            include_paths = entry.get("include_paths", [])
            exclude_paths = entry.get("exclude_paths", [])
            limit = int(entry.get("limit", 100))
            max_depth = int(entry.get("max_depth", 3))
            enabled = bool(entry.get("enabled", True))
            backend = str(entry.get("backend", "crawl4ai"))
            render = str(entry.get("render", "auto"))
            refresh_days = int(entry.get("refresh_days", 14))
            license_note = str(entry.get("license_note", ""))
            keywords = entry.get("relevance_keywords", [])

            import uuid
            from webingest.models import RelevanceConfig, Scope

            source_id = existing.source_id if existing else str(uuid.uuid4())
            src = Source(
                source_id=source_id,
                name=name,
                seed_urls=[seed_url],
                scope=Scope(mode="same_host"),
                include_patterns=include_paths,
                exclude_patterns=exclude_paths,
                max_depth=max_depth,
                max_pages=limit,
                render=render,
                refresh_days=refresh_days,
                license_note=license_note,
                relevance=RelevanceConfig(keywords=keywords),
                backend=backend,
                enabled=enabled,
                status="active" if enabled else "disabled",
            )
            self.save_source(src)
            count += 1

        return count
