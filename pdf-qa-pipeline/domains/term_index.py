"""Technical Term Memory (TermIndex) derived from glossary, graph nodes, and chunks.

Persisted to SQLite at data/domains/term_index.db (rebuildable, derived).
Tables:
  - terms(term_id TEXT PRIMARY KEY, norm TEXT, canonical TEXT, type TEXT, domain_ids TEXT, source TEXT)
  - term_chunks(term_id TEXT, chunk_id TEXT, count INTEGER, PRIMARY KEY (term_id, chunk_id))

API:
  - match_terms(text) -> list[dict]
  - terms_for_domain(domain_id, top_n) -> list[dict]
  - machinery_candidates(text) -> list[str]
  - aliases_to_canonical(mention) -> str
  - known(term_norm) -> bool
  - domain_coverage() -> dict[str, int]
  - refresh() -> dict[str, int]
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Optional, Sequence

from domains.glossary import DomainGlossary
from domains.taxonomy import DomainTaxonomy
from observability.logger import log_data_change

logger = logging.getLogger("domains.term_index")

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TERM_DB_PATH = PIPELINE_ROOT / "data" / "domains" / "term_index.db"


def normalize_term(text: str) -> str:
    """Normalized form: lowercase, whitespace/hyphens stripped from both sides,
    internal consecutive whitespace collapsed.
    """
    if not text:
        return ""
    t = unicodedata.normalize("NFKD", text).lower()
    t = re.sub(r"^[-\s_]+|[-\s_]+$", "", t)
    t = re.sub(r"[\s_-]+", " ", t)
    return t.strip()


class TermIndex:
    """SQLite-backed Technical Term Memory."""

    def __init__(self, db_path: Optional[Path | str] = None, readonly: bool = False, auto_seed: bool = False) -> None:
        self.db_path = Path(db_path or DEFAULT_TERM_DB_PATH).resolve()
        self.readonly = readonly
        self.auto_seed = auto_seed
        if not self.readonly:
            self._init_db()
        self._cached_trie: Optional[list[dict[str, Any]]] = None


    def _connect(self) -> sqlite3.Connection:
        if self.readonly:
            if not self.db_path.is_file():
                # In-memory empty fallback if read-only and not yet built
                conn = sqlite3.connect(":memory:")
                conn.row_factory = sqlite3.Row
                self._create_schema(conn)
                return conn
            uri = f"file:{self.db_path}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=10.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            return conn

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _create_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS terms (
                term_id TEXT PRIMARY KEY,
                norm TEXT NOT NULL,
                canonical TEXT NOT NULL,
                type TEXT NOT NULL,
                domain_ids TEXT NOT NULL DEFAULT '[]',
                source TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_terms_norm ON terms(norm);
            CREATE INDEX IF NOT EXISTS idx_terms_type ON terms(type);

            CREATE TABLE IF NOT EXISTS term_chunks (
                term_id TEXT NOT NULL,
                chunk_id TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (term_id, chunk_id),
                FOREIGN KEY (term_id) REFERENCES terms(term_id)
            );
            CREATE INDEX IF NOT EXISTS idx_term_chunks_chunk ON term_chunks(chunk_id);
            """
        )

    def _init_db(self) -> None:
        with self._connect() as conn:
            self._create_schema(conn)
            if self.auto_seed:
                row = conn.execute("SELECT COUNT(*) FROM terms;").fetchone()
                if row and row[0] == 0:
                    try:
                        self.refresh()
                    except Exception:
                        pass


    def refresh(self, graph_store: Optional[Any] = None, glossary: Optional[DomainGlossary] = None) -> dict[str, int]:
        """Rebuilds the index from glossary.json UNION graph nodes UNION aliases."""
        if self.readonly:
            raise PermissionError("Cannot refresh TermIndex in read-only mode")

        # 1. Load glossary
        gloss = glossary or DomainGlossary()
        gloss_items = gloss.list_terms()

        # 2. Try loading graph nodes
        graph_nodes: list[dict[str, Any]] = []
        graph_available = False
        try:
            if graph_store is not None:
                gs = graph_store
            else:
                from graph.store import SQLiteGraphStore
                gs = SQLiteGraphStore(readonly=True)
            nodes = gs.get_all_nodes() if hasattr(gs, "get_all_nodes") else []
            graph_nodes = [
                n for n in nodes
                if n.get("type") in ("equipment", "component", "parameter", "failure_mode", "process", "utility")
            ]
            graph_available = len(graph_nodes) > 0
        except Exception as e:
            logger.info("Graph unavailable for TermIndex (%s); degrading to glossary only.", e)

        # Build term records
        term_records: dict[str, dict[str, Any]] = {}

        # Ingest glossary items
        for item in gloss_items:
            term = item.get("term", "").strip()
            if not term:
                continue
            norm = normalize_term(term)
            if not norm:
                continue
            domains = item.get("domain_ids", [])
            term_records[norm] = {
                "term_id": f"t_gloss_{len(term_records)}",
                "norm": norm,
                "canonical": term,
                "type": "domain_term",
                "domain_ids": domains,
                "source": "glossary",
            }
            # Add aliases
            for alias in item.get("aliases", []):
                norm_a = normalize_term(alias)
                if norm_a and norm_a not in term_records:
                    term_records[norm_a] = {
                        "term_id": f"t_gloss_{len(term_records)}",
                        "norm": norm_a,
                        "canonical": term,
                        "type": "alias",
                        "domain_ids": domains,
                        "source": "glossary_alias",
                    }

        # Ingest graph nodes
        for node in graph_nodes:
            cname = node.get("canonical_name", "").strip()
            ntype = node.get("type", "entity")
            if not cname:
                continue
            norm_c = normalize_term(cname)
            if norm_c not in term_records:
                term_records[norm_c] = {
                    "term_id": f"t_graph_{len(term_records)}",
                    "norm": norm_c,
                    "canonical": cname,
                    "type": ntype,
                    "domain_ids": [],
                    "source": "graph_node",
                }
            else:
                # Update type if more specific than domain_term
                if ntype in ("equipment", "component", "process", "utility"):
                    term_records[norm_c]["type"] = ntype
                    term_records[norm_c]["source"] = f"{term_records[norm_c]['source']}+graph"

            # Aliases from graph
            aliases = node.get("aliases", [])
            if isinstance(aliases, str):
                try:
                    aliases = json.loads(aliases)
                except Exception:
                    aliases = []
            for a in aliases:
                norm_a = normalize_term(a)
                if norm_a and norm_a not in term_records:
                    term_records[norm_a] = {
                        "term_id": f"t_graph_{len(term_records)}",
                        "norm": norm_a,
                        "canonical": cname,
                        "type": "alias",
                        "domain_ids": [],
                        "source": "graph_alias",
                    }

        # Write to SQLite
        with self._connect() as conn:
            conn.execute("DELETE FROM term_chunks;")
            conn.execute("DELETE FROM terms;")
            for rec in term_records.values():
                conn.execute(
                    """
                    INSERT INTO terms (term_id, norm, canonical, type, domain_ids, source)
                    VALUES (?, ?, ?, ?, ?, ?);
                    """,
                    (
                        rec["term_id"],
                        rec["norm"],
                        rec["canonical"],
                        rec["type"],
                        json.dumps(rec["domain_ids"]),
                        rec["source"],
                    ),
                )

        self._cached_trie = None

        stats = {
            "terms_total": len(term_records),
            "glossary_count": len(gloss_items),
            "graph_nodes_count": len(graph_nodes),
            "graph_available": int(graph_available),
        }

        try:
            log_data_change(
                store="term_index",
                operation="refresh",
                count_before=0,
                count_after=len(term_records),
                affected_count=len(term_records),
                actor="term_index",
                reason="refresh_term_memory",
                component="domains.term_index",
                metadata=stats,
            )
        except Exception:
            pass

        return stats

    def _ensure_cache(self) -> list[dict[str, Any]]:
        if self._cached_trie is not None:
            return self._cached_trie

        with self._connect() as conn:
            rows = conn.execute("SELECT term_id, norm, canonical, type, domain_ids, source FROM terms").fetchall()
            items = []
            for r in rows:
                items.append({
                    "term_id": r["term_id"],
                    "norm": r["norm"],
                    "canonical": r["canonical"],
                    "type": r["type"],
                    "domain_ids": json.loads(r["domain_ids"]),
                    "source": r["source"],
                    "length": len(r["norm"]),
                })

        # Sort longest normalized term first for greedy longest-match-first
        items.sort(key=lambda x: -x["length"])
        self._cached_trie = items
        return self._cached_trie

    def match_terms(self, text: str) -> list[dict[str, Any]]:
        """Matches all known technical terms in text, longest-match-first, non-overlapping.
        Returns list of matched dicts with canonical, type, domain_ids, and start/end spans.
        """
        if not text:
            return []

        all_terms = self._ensure_cache()
        norm_text = normalize_term(text)
        if not norm_text:
            return []

        matched: list[dict[str, Any]] = []
        occupied_spans: list[tuple[int, int]] = []

        for item in all_terms:
            t_norm = item["norm"]
            if len(t_norm) < 3:
                continue

            # Word boundary regex pattern
            pattern = r"(?<!\w)" + re.escape(t_norm) + r"(?!\w)"
            for m in re.finditer(pattern, norm_text):
                start, end = m.start(), m.end()
                overlap = any(s < end and start < e for s, e in occupied_spans)
                if not overlap:
                    occupied_spans.append((start, end))
                    matched.append({
                        "term_id": item["term_id"],
                        "matched_text": m.group(0),
                        "canonical": item["canonical"],
                        "type": item["type"],
                        "domain_ids": item["domain_ids"],
                        "start": start,
                        "end": end,
                    })

        matched.sort(key=lambda x: x["start"])
        return matched

    def machinery_candidates(self, text: str) -> list[str]:
        """Returns distinct canonical machinery / equipment names matched in text."""
        matches = self.match_terms(text)
        candidates: list[str] = []
        for m in matches:
            if m["type"] in ("equipment", "utility") or any(
                kw in m["canonical"].lower()
                for kw in ["pump", "motor", "chiller", "cooler", "transformer", "boiler", "compressor", "ahu", "press", "coater", "fbd", "granulator"]
            ):
                if m["canonical"] not in candidates:
                    candidates.append(m["canonical"])

        # Also match canonical machinery patterns directly from text
        from ingestion.hierarchy.domain_chunker import MACHINERY_MAP

        text_lower = text.lower()
        for kw, canonical in MACHINERY_MAP.items():
            # Match whole words/phrases
            if kw in text_lower and canonical not in candidates:
                candidates.append(canonical)

        return candidates

    def aliases_to_canonical(self, mention: str) -> str:
        """Resolves an alias or mention string to its canonical term name."""
        norm = normalize_term(mention)
        if not norm:
            return mention

        with self._connect() as conn:
            row = conn.execute("SELECT canonical FROM terms WHERE norm = ? LIMIT 1", (norm,)).fetchone()
            if row:
                return row["canonical"]
        return mention

    def known(self, term_norm: str) -> bool:
        """Returns True if normalized term is in the index."""
        norm = normalize_term(term_norm)
        if not norm:
            return False
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM terms WHERE norm = ? LIMIT 1", (norm,)).fetchone()
            return row is not None

    def terms_for_domain(self, domain_id: str, top_n: int = 20) -> list[dict[str, Any]]:
        """Returns top terms associated with domain_id."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT t.term_id, t.canonical, t.type, t.domain_ids, COALESCE(SUM(tc.count), 1) as freq
                FROM terms t
                LEFT JOIN term_chunks tc ON t.term_id = tc.term_id
                WHERE t.domain_ids LIKE ? OR t.type IN ('equipment', 'utility')
                GROUP BY t.term_id
                ORDER BY freq DESC, LENGTH(t.canonical) DESC
                LIMIT ?;
                """,
                (f"%{domain_id}%", top_n),
            ).fetchall()

            return [
                {
                    "term_id": r["term_id"],
                    "canonical": r["canonical"],
                    "type": r["type"],
                    "domain_ids": json.loads(r["domain_ids"]) if r["domain_ids"] else [],
                    "frequency": r["freq"],
                }
                for r in rows
            ]

    def domain_coverage(self) -> dict[str, int]:
        """Returns count of distinct terms mapped per domain."""
        coverage: dict[str, int] = {}
        with self._connect() as conn:
            rows = conn.execute("SELECT domain_ids FROM terms WHERE domain_ids != '[]'").fetchall()
            for r in rows:
                try:
                    dlist = json.loads(r["domain_ids"])
                    for d in dlist:
                        coverage[d] = coverage.get(d, 0) + 1
                except Exception:
                    pass
        return coverage

    def link_chunk_terms(self, chunk_id: str, term_counts: dict[str, int]) -> None:
        """Links technical terms to a specific chunk for inverted term index."""
        if self.readonly:
            return
        with self._connect() as conn:
            for term_id, count in term_counts.items():
                conn.execute(
                    """
                    INSERT INTO term_chunks (term_id, chunk_id, count)
                    VALUES (?, ?, ?)
                    ON CONFLICT(term_id, chunk_id) DO UPDATE SET count = excluded.count;
                    """,
                    (term_id, chunk_id, count),
                )

    def clear(self) -> None:
        """Clears all indexed terms and chunk mappings."""
        if self.readonly:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM term_chunks;")
            conn.execute("DELETE FROM terms;")
        self._cached_trie = None


_SHARED_TERM_INDEX: Optional[TermIndex] = None


def get_shared_term_index() -> TermIndex:
    global _SHARED_TERM_INDEX
    if _SHARED_TERM_INDEX is None:
        _SHARED_TERM_INDEX = TermIndex(auto_seed=True)
    return _SHARED_TERM_INDEX



get_term_index = get_shared_term_index

