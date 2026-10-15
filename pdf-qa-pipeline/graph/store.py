"""Graph storage interface and SQLite implementation for the Knowledge Graph.

Stores canonical entities (nodes) with aliases and provenance-backed relations (edges)
in a local SQLite database (default: data/graph.db in WAL mode) with zero external server
dependencies.
"""

from __future__ import annotations

import abc
import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Optional, Sequence

from observability.logger import log_data_change

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_GRAPH_DB_PATH = REPO_ROOT / "data" / "graph.db"

ALLOWED_NODE_TYPES: tuple[str, ...] = (
    "equipment",
    "component",
    "parameter",
    "failure_mode",
    "process",
    "utility",
)

ALLOWED_RELATIONS: tuple[str, ...] = (
    "part_of",
    "monitored_by",
    "causes",
    "damages",
    "requires",
    "used_in",
    "controlled_by",
)


def get_graph_db_path(db_path: Optional[Path | str] = None) -> Path:
    """Resolves the SQLite database path for the knowledge graph."""
    if db_path is not None:
        return Path(db_path)
    env_path = os.environ.get("GRAPH_DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_GRAPH_DB_PATH


def make_edge_id(
    src_node_id: str,
    relation: str,
    dst_node_id: str,
    chunk_id: str,
    doc_id: str,
    page: int,
) -> str:
    """Generates a deterministic edge_id so re-runs on the same chunk are idempotent."""
    raw = f"{src_node_id}|{relation}|{dst_node_id}|{chunk_id}|{doc_id}|{page}"
    return "edge_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def make_node_id(canonical_name: str, node_type: str) -> str:
    """Generates a deterministic node_id from canonical_name."""
    raw = f"{canonical_name.strip().lower()}"
    return "node_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


class GraphStore(abc.ABC):
    """Abstract interface for storing and querying knowledge graph nodes and edges."""

    @abc.abstractmethod
    def get_node(self, node_id: str) -> Optional[dict[str, Any]]:
        """Fetches a node by its node_id."""

    @abc.abstractmethod
    def get_node_by_canonical_name(self, canonical_name: str) -> Optional[dict[str, Any]]:
        """Fetches a node by its exact canonical_name."""

    @abc.abstractmethod
    def list_nodes(
        self,
        *,
        doc_id: Optional[str] = None,
        node_type: Optional[str] = None,
        search: Optional[str] = None,
        active_only: bool = True,
    ) -> list[dict[str, Any]]:
        """Lists nodes matching optional filters."""

    @abc.abstractmethod
    def upsert_node(
        self,
        *,
        node_id: str,
        canonical_name: str,
        node_type: str,
        aliases: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Inserts or updates a node and merges its aliases."""

    @abc.abstractmethod
    def upsert_edge(
        self,
        *,
        src_node_id: str,
        relation: str,
        dst_node_id: str,
        chunk_id: str,
        doc_id: str,
        page: int,
        verification_status: str = "pending",
        confidence: float = 1.0,
        active: bool = True,
        edge_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Inserts or updates a provenance-backed edge."""

    @abc.abstractmethod
    def list_edges(
        self,
        *,
        doc_id: Optional[str] = None,
        relation: Optional[str] = None,
        node_id: Optional[str] = None,
        chunk_id: Optional[str] = None,
        active_only: bool = True,
    ) -> list[dict[str, Any]]:
        """Lists edges matching optional filters."""

    @abc.abstractmethod
    def mark_edges_inactive_for_doc(
        self,
        doc_id: str,
        *,
        exclude_chunk_ids: Sequence[str] = (),
    ) -> int:
        """Marks edges for a doc_id as inactive (active=0) without deleting them."""

    @abc.abstractmethod
    def mark_chunk_edges_inactive(self, chunk_ids: Sequence[str]) -> int:
        """Marks edges belonging to specific chunk_ids as inactive (active=0)."""

    @abc.abstractmethod
    def save_chunk_metadata(
        self,
        *,
        chunk_id: str,
        doc_id: str,
        page: int,
        content: str,
        verification_status: str = "pending",
        status: str = "active",
    ) -> None:
        """Stores source chunk text and metadata for citation inspection in the viewer."""

    @abc.abstractmethod
    def get_chunk_metadata(self, chunk_id: str) -> Optional[dict[str, Any]]:
        """Retrieves stored chunk text and metadata by chunk_id."""


class SQLiteGraphStore(GraphStore):
    """SQLite-backed GraphStore implementation using WAL mode for concurrent read/write."""

    def __init__(self, db_path: Optional[Path | str] = None, readonly: bool = False) -> None:
        self.db_path = get_graph_db_path(db_path)
        self.readonly = readonly
        if not self.readonly:
            self._init_db()

    def _connect(self) -> sqlite3.Connection:
        if self.readonly:
            if not self.db_path.is_file():
                raise FileNotFoundError(f"Graph database not found at {self.db_path}")
            uri = f"file:{self.db_path}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=10.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            return conn

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=10000;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS nodes (
                    node_id TEXT PRIMARY KEY,
                    canonical_name TEXT NOT NULL UNIQUE,
                    type TEXT NOT NULL,
                    aliases_json TEXT NOT NULL DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS edges (
                    edge_id TEXT PRIMARY KEY,
                    src_node_id TEXT NOT NULL,
                    relation TEXT NOT NULL,
                    dst_node_id TEXT NOT NULL,
                    chunk_id TEXT NOT NULL,
                    doc_id TEXT NOT NULL,
                    page INTEGER NOT NULL,
                    verification_status TEXT NOT NULL DEFAULT 'pending',
                    confidence REAL NOT NULL DEFAULT 1.0,
                    active INTEGER NOT NULL DEFAULT 1,
                    FOREIGN KEY (src_node_id) REFERENCES nodes(node_id),
                    FOREIGN KEY (dst_node_id) REFERENCES nodes(node_id)
                );

                CREATE TABLE IF NOT EXISTS chunk_sources (
                    chunk_id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    page INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    verification_status TEXT NOT NULL DEFAULT 'pending',
                    status TEXT NOT NULL DEFAULT 'active'
                );

                CREATE INDEX IF NOT EXISTS idx_nodes_canonical ON nodes(canonical_name);
                CREATE INDEX IF NOT EXISTS idx_nodes_type ON nodes(type);
                CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_node_id);
                CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_node_id);
                CREATE INDEX IF NOT EXISTS idx_edges_doc ON edges(doc_id);
                CREATE INDEX IF NOT EXISTS idx_edges_chunk ON edges(chunk_id);
                CREATE INDEX IF NOT EXISTS idx_edges_relation ON edges(relation);
                CREATE INDEX IF NOT EXISTS idx_edges_active ON edges(active);
                """
            )
            # Ensure 'active' column exists if table was created earlier without it
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(edges)").fetchall()
            }
            if "active" not in cols:
                conn.execute(
                    "ALTER TABLE edges ADD COLUMN active INTEGER NOT NULL DEFAULT 1"
                )

    @staticmethod
    def _row_to_node(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["aliases"] = json.loads(d.get("aliases_json") or "[]")
        except Exception:
            d["aliases"] = []
        return d

    @staticmethod
    def _row_to_edge(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["active"] = bool(d.get("active", 1))
        return d

    def get_node(self, node_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM nodes WHERE node_id = ?", (node_id,)
            ).fetchone()
            return self._row_to_node(row) if row else None

    def get_node_by_canonical_name(self, canonical_name: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM nodes WHERE canonical_name = ?",
                (canonical_name.strip().lower(),),
            ).fetchone()
            return self._row_to_node(row) if row else None

    def list_nodes(
        self,
        *,
        doc_id: Optional[str] = None,
        node_type: Optional[str] = None,
        search: Optional[str] = None,
        active_only: bool = False,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if doc_id:
            active_clause = "AND e.active = 1" if active_only else ""
            clauses.append(
                f"""node_id IN (
                    SELECT src_node_id FROM edges e WHERE e.doc_id = ? {active_clause}
                    UNION
                    SELECT dst_node_id FROM edges e WHERE e.doc_id = ? {active_clause}
                )"""
            )
            params.extend([doc_id, doc_id])
        elif active_only:
            clauses.append(
                """node_id IN (
                    SELECT src_node_id FROM edges WHERE active = 1
                    UNION
                    SELECT dst_node_id FROM edges WHERE active = 1
                )"""
            )

        if node_type:
            clauses.append("type = ?")
            params.append(node_type)

        if search:
            like = f"%{search.strip().lower()}%"
            clauses.append("(LOWER(canonical_name) LIKE ? OR LOWER(aliases_json) LIKE ?)")
            params.extend([like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM nodes {where_sql} ORDER BY canonical_name ASC",
                params,
            ).fetchall()
            return [self._row_to_node(r) for r in rows]

    def upsert_node(
        self,
        *,
        node_id: str,
        canonical_name: str,
        node_type: str,
        aliases: Sequence[str] = (),
    ) -> dict[str, Any]:
        if node_type not in ALLOWED_NODE_TYPES:
            raise ValueError(
                f"Invalid node type '{node_type}'. Allowed: {ALLOWED_NODE_TYPES}"
            )
        norm_canonical = canonical_name.strip().lower()
        existing = self.get_node_by_canonical_name(norm_canonical) or self.get_node(node_id)

        merged_aliases: set[str] = set()
        if existing:
            node_id = existing["node_id"]
            merged_aliases.update(existing.get("aliases", []))

        for alias in aliases:
            cleaned = alias.strip()
            if cleaned:
                merged_aliases.add(cleaned)

        aliases_list = sorted(merged_aliases)
        aliases_json = json.dumps(aliases_list, ensure_ascii=False)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO nodes (node_id, canonical_name, type, aliases_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(canonical_name) DO UPDATE SET
                    aliases_json = excluded.aliases_json
                """,
                (node_id, norm_canonical, node_type, aliases_json),
            )
            row = conn.execute(
                "SELECT * FROM nodes WHERE canonical_name = ?", (norm_canonical,)
            ).fetchone()
            return self._row_to_node(row)

    def upsert_edge(
        self,
        *,
        src_node_id: str,
        relation: str,
        dst_node_id: str,
        chunk_id: str,
        doc_id: str,
        page: int,
        verification_status: str = "pending",
        confidence: float = 1.0,
        active: bool = True,
        edge_id: Optional[str] = None,
    ) -> dict[str, Any]:
        if relation not in ALLOWED_RELATIONS:
            raise ValueError(
                f"Invalid relation '{relation}'. Allowed: {ALLOWED_RELATIONS}"
            )
        if not chunk_id or not doc_id or page is None:
            raise ValueError("Every edge MUST carry chunk_id, doc_id, and page.")

        eid = edge_id or make_edge_id(
            src_node_id=src_node_id,
            relation=relation,
            dst_node_id=dst_node_id,
            chunk_id=chunk_id,
            doc_id=doc_id,
            page=int(page),
        )
        active_int = 1 if active else 0

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO edges (
                    edge_id, src_node_id, relation, dst_node_id,
                    chunk_id, doc_id, page, verification_status, confidence, active
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(edge_id) DO UPDATE SET
                    verification_status = excluded.verification_status,
                    confidence = excluded.confidence,
                    active = excluded.active
                """,
                (
                    eid,
                    src_node_id,
                    relation,
                    dst_node_id,
                    chunk_id,
                    doc_id,
                    int(page),
                    verification_status,
                    float(confidence),
                    active_int,
                ),
            )
            row = conn.execute(
                "SELECT * FROM edges WHERE edge_id = ?", (eid,)
            ).fetchone()
            return self._row_to_edge(row)

    def list_edges(
        self,
        *,
        doc_id: Optional[str] = None,
        relation: Optional[str] = None,
        node_id: Optional[str] = None,
        chunk_id: Optional[str] = None,
        active_only: bool = True,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if active_only:
            clauses.append("e.active = 1")
        if doc_id:
            clauses.append("e.doc_id = ?")
            params.append(doc_id)
        if relation:
            clauses.append("e.relation = ?")
            params.append(relation)
        if node_id:
            clauses.append("(e.src_node_id = ? OR e.dst_node_id = ?)")
            params.extend([node_id, node_id])
        if chunk_id:
            clauses.append("e.chunk_id = ?")
            params.append(chunk_id)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    e.*,
                    s.canonical_name AS src_name,
                    s.type AS src_type,
                    d.canonical_name AS dst_name,
                    d.type AS dst_type,
                    cs.content AS chunk_text
                FROM edges e
                LEFT JOIN nodes s ON e.src_node_id = s.node_id
                LEFT JOIN nodes d ON e.dst_node_id = d.node_id
                LEFT JOIN chunk_sources cs ON e.chunk_id = cs.chunk_id
                {where_sql}
                ORDER BY e.doc_id ASC, e.page ASC, e.edge_id ASC
                """,
                params,
            ).fetchall()
            return [self._row_to_edge(r) for r in rows]

    def count_nodes(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) as c FROM nodes").fetchone()["c"])

    def count_edges(self, active_only: bool = False) -> int:
        with self._connect() as conn:
            if active_only:
                return int(conn.execute("SELECT COUNT(*) as c FROM edges WHERE active = 1").fetchone()["c"])
            return int(conn.execute("SELECT COUNT(*) as c FROM edges").fetchone()["c"])

    def mark_edges_inactive_for_doc(
        self,
        doc_id: str,
        *,
        exclude_chunk_ids: Sequence[str] = (),
        actor: str = "ingestion",
        reason: str = "supersede_doc_edges",
    ) -> int:
        with self._connect() as conn:
            count_before = int(
                conn.execute("SELECT COUNT(*) as c FROM edges WHERE active = 1").fetchone()["c"]
            )
            if exclude_chunk_ids:
                placeholders = ",".join("?" for _ in exclude_chunk_ids)
                rows = conn.execute(
                    f"SELECT edge_id FROM edges WHERE doc_id = ? AND chunk_id NOT IN ({placeholders}) AND active = 1 LIMIT 20",
                    [doc_id, *exclude_chunk_ids],
                ).fetchall()
                sample_ids = [r["edge_id"] for r in rows]
                cur = conn.execute(
                    f"""
                    UPDATE edges
                    SET active = 0, verification_status = CASE
                        WHEN verification_status = 'superseded' THEN 'superseded'
                        ELSE verification_status
                    END
                    WHERE doc_id = ? AND chunk_id NOT IN ({placeholders}) AND active = 1
                    """,
                    [doc_id, *exclude_chunk_ids],
                )
            else:
                rows = conn.execute(
                    "SELECT edge_id FROM edges WHERE doc_id = ? AND active = 1 LIMIT 20",
                    (doc_id,),
                ).fetchall()
                sample_ids = [r["edge_id"] for r in rows]
                cur = conn.execute(
                    "UPDATE edges SET active = 0 WHERE doc_id = ? AND active = 1",
                    (doc_id,),
                )
            affected = int(cur.rowcount)
            count_after = int(
                conn.execute("SELECT COUNT(*) as c FROM edges WHERE active = 1").fetchone()["c"]
            )
        if affected > 0:
            log_data_change(
                store="graph_edges",
                operation="supersede",
                count_before=count_before,
                count_after=count_after,
                affected_count=affected,
                affected_ids_sample=sample_ids,
                actor=actor,
                reason=reason,
                component="graph.store",
            )
        return affected

    def mark_chunk_edges_inactive(
        self,
        chunk_ids: Sequence[str],
        *,
        actor: str = "ingestion",
        reason: str = "supersede_chunk_edges",
    ) -> int:
        if not chunk_ids:
            return 0
        placeholders = ",".join("?" for _ in chunk_ids)
        with self._connect() as conn:
            count_before = int(
                conn.execute("SELECT COUNT(*) as c FROM edges WHERE active = 1").fetchone()["c"]
            )
            rows = conn.execute(
                f"SELECT edge_id FROM edges WHERE chunk_id IN ({placeholders}) LIMIT 20",
                list(chunk_ids),
            ).fetchall()
            sample_ids = [r["edge_id"] for r in rows]
            cur = conn.execute(
                f"""
                UPDATE edges
                SET active = 0, verification_status = 'superseded'
                WHERE chunk_id IN ({placeholders})
                """,
                list(chunk_ids),
            )
            affected = int(cur.rowcount)
            count_after = int(
                conn.execute("SELECT COUNT(*) as c FROM edges WHERE active = 1").fetchone()["c"]
            )
        if affected > 0:
            log_data_change(
                store="graph_edges",
                operation="supersede",
                count_before=count_before,
                count_after=count_after,
                affected_count=affected,
                affected_ids_sample=sample_ids,
                actor=actor,
                reason=reason,
                component="graph.store",
            )
        return affected

    def save_chunk_metadata(
        self,
        *,
        chunk_id: str,
        doc_id: str,
        page: int,
        content: str,
        verification_status: str = "pending",
        status: str = "active",
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO chunk_sources (
                    chunk_id, doc_id, page, content, verification_status, status
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(chunk_id) DO UPDATE SET
                    content = excluded.content,
                    verification_status = excluded.verification_status,
                    status = excluded.status
                """,
                (chunk_id, doc_id, int(page), content, verification_status, status),
            )

    def get_chunk_metadata(self, chunk_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM chunk_sources WHERE chunk_id = ?", (chunk_id,)
            ).fetchone()
            return dict(row) if row else None

    def update_chunk_verification_status(
        self,
        chunk_id: str,
        verification_status: Optional[str] = None,
        content: Optional[str] = None,
        *,
        actor: str = "ui",
        reason: str = "update_chunk_verification",
    ) -> int:
        """Synchronizes a chunk's verification_status (or edited content) to its graph edges."""
        updated = 0
        sample_ids: list[str] = []
        with self._connect() as conn:
            count_before = int(
                conn.execute("SELECT COUNT(*) as c FROM edges WHERE active = 1").fetchone()["c"]
            )
            if verification_status is not None:
                rows = conn.execute(
                    "SELECT edge_id FROM edges WHERE chunk_id = ? LIMIT 20", (chunk_id,)
                ).fetchall()
                sample_ids = [r["edge_id"] for r in rows]
                active_val = 0 if verification_status == "rejected" else 1
                cur = conn.execute(
                    """
                    UPDATE edges
                    SET verification_status = ?, active = ?
                    WHERE chunk_id = ?
                    """,
                    (verification_status, active_val, chunk_id),
                )
                updated = int(cur.rowcount)
                conn.execute(
                    "UPDATE chunk_sources SET verification_status = ? WHERE chunk_id = ?",
                    (verification_status, chunk_id),
                )
            if content is not None:
                conn.execute(
                    "UPDATE chunk_sources SET content = ? WHERE chunk_id = ?",
                    (content, chunk_id),
                )
            count_after = int(
                conn.execute("SELECT COUNT(*) as c FROM edges WHERE active = 1").fetchone()["c"]
            )
        if updated > 0:
            log_data_change(
                store="graph_edges",
                operation="update",
                count_before=count_before,
                count_after=count_after,
                affected_count=updated,
                affected_ids_sample=sample_ids,
                actor=actor,
                reason=reason,
                component="graph.store",
            )
        return updated

    def bulk_verify_doc_edges(
        self,
        doc_id: str,
        *,
        actor: str = "ui",
        reason: str = "bulk_verify_doc_edges",
    ) -> int:
        """Marks all active edges and chunk_sources for doc_id as verified."""
        with self._connect() as conn:
            count_before = int(
                conn.execute("SELECT COUNT(*) as c FROM edges WHERE active = 1").fetchone()["c"]
            )
            rows = conn.execute(
                "SELECT edge_id FROM edges WHERE doc_id = ? AND active = 1 AND verification_status IN ('pending', 'unverified') LIMIT 20",
                (doc_id,),
            ).fetchall()
            sample_ids = [r["edge_id"] for r in rows]
            cur = conn.execute(
                """
                UPDATE edges
                SET verification_status = 'verified'
                WHERE doc_id = ? AND active = 1 AND verification_status IN ('pending', 'unverified')
                """,
                (doc_id,),
            )
            affected = int(cur.rowcount)
            conn.execute(
                """
                UPDATE chunk_sources
                SET verification_status = 'verified'
                WHERE doc_id = ? AND verification_status IN ('pending', 'unverified')
                """,
                (doc_id,),
            )
            count_after = int(
                conn.execute("SELECT COUNT(*) as c FROM edges WHERE active = 1").fetchone()["c"]
            )
        if affected > 0:
            log_data_change(
                store="graph_edges",
                operation="update",
                count_before=count_before,
                count_after=count_after,
                affected_count=affected,
                affected_ids_sample=sample_ids,
                actor=actor,
                reason=reason,
                component="graph.store",
            )
        return affected

    def clear_all(
        self,
        *,
        actor: str = "ui",
        reason: str = "clear_graph",
        backup_path: Optional[str] = None,
        log_event: bool = True,
    ) -> dict[str, int]:
        """Erases all nodes, edges, and chunk_sources from the knowledge graph database."""
        with self._connect() as conn:
            edge_cnt = int(conn.execute("SELECT COUNT(*) as c FROM edges").fetchone()["c"])
            node_cnt = int(conn.execute("SELECT COUNT(*) as c FROM nodes").fetchone()["c"])
            chunk_cnt = int(conn.execute("SELECT COUNT(*) as c FROM chunk_sources").fetchone()["c"])
            sample_nodes = [
                r["node_id"]
                for r in conn.execute("SELECT node_id FROM nodes LIMIT 20").fetchall()
            ]
            sample_edges = [
                r["edge_id"]
                for r in conn.execute("SELECT edge_id FROM edges LIMIT 20").fetchall()
            ]
            conn.execute("DELETE FROM edges;")
            conn.execute("DELETE FROM nodes;")
            conn.execute("DELETE FROM chunk_sources;")
            conn.commit()
            try:
                conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            except sqlite3.Error:
                pass
        if log_event:
            log_data_change(
                store="graph_nodes",
                operation="clear",
                count_before=node_cnt,
                count_after=0,
                affected_count=node_cnt,
                affected_ids_sample=sample_nodes,
                actor=actor,
                reason=reason,
                backup_path=backup_path,
                component="graph.store",
            )
            log_data_change(
                store="graph_edges",
                operation="clear",
                count_before=edge_cnt,
                count_after=0,
                affected_count=edge_cnt,
                affected_ids_sample=sample_edges,
                actor=actor,
                reason=reason,
                backup_path=backup_path,
                component="graph.store",
            )
        return {
            "deleted_nodes": int(node_cnt),
            "deleted_edges": int(edge_cnt),
            "deleted_chunk_sources": int(chunk_cnt),
        }

