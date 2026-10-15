"""Universal 'clear all chunks' maintenance action with backup, dry-run, and per-store data_change logging.

CLEARS everything derived from ingestion:
  - chunks table (in webapp.db)
  - review_queue (pending/unverified chunks in webapp.db)
  - documents table (in webapp.db)
  - vector_store (Qdrant collection in data/qdrant)
  - graph_nodes (nodes table in data/graph.db)
  - graph_edges (edges & chunk_sources tables in data/graph.db)
  - dedup_registry (exact SHA-256 hashes + near-duplicate embeddings + doc registry)
  - image_files (extracted figure images in data/images)

KEEPS untouched:
  - uploaded source PDFs in data/uploads
  - chat sessions & messages in webapp.db
  - observability events in data/logs.db
  - evaluation datasets in data/eval
  - LLM connection settings in webapp.db

CLI Usage:
    python -m maintenance.clear_chunks [--dry-run] [--no-backup] --yes
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Generator, Optional, Sequence

from observability.logger import get_db_path, log_data_change, log_step, trace_context

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PIPELINE_ROOT.parent

STORE_ORDER: tuple[str, ...] = (
    "chunks",
    "vector_store",
    "graph_nodes",
    "graph_edges",
    "review_queue",
    "documents",
    "dedup_registry",
    "image_files",
)


class IngestionInProgressError(RuntimeError):
    """Raised when clear_all_chunks is invoked while an ingestion job is active (maps to HTTP 409)."""


_MAINTENANCE_LOCK = threading.Lock()
_ACTIVE_INGESTION_LOCK = threading.Lock()
_ACTIVE_INGESTION_JOBS: set[str] = set()
_REGISTERED_DEDUP_SERVICES: list[Any] = []
_STORE_OVERRIDE_HOOKS: dict[str, Callable[[], None]] = {}


def register_dedup_service(service: Any) -> None:
    """Registers an in-memory DedupService instance so clear/restore updates it immediately."""
    if service is not None and service not in _REGISTERED_DEDUP_SERVICES:
        _REGISTERED_DEDUP_SERVICES.append(service)


def get_registered_dedup_services() -> list[Any]:
    """Returns all registered DedupService instances."""
    return list(_REGISTERED_DEDUP_SERVICES)


def register_store_hook(store_name: str, hook: Optional[Callable[[], None]]) -> None:
    """Optional test/runtime hook invoked when clearing a specific store."""
    if hook is None:
        _STORE_OVERRIDE_HOOKS.pop(store_name, None)
    else:
        _STORE_OVERRIDE_HOOKS[store_name] = hook


def _get_ingestion_lock_path(lock_path: Optional[Path | str] = None) -> Path:
    if lock_path is not None:
        return Path(lock_path)
    env_val = os.environ.get("INGESTION_LOCK_PATH")
    if env_val:
        return Path(env_val)
    return REPO_ROOT / "data" / "ingestion.lock"


def is_ingestion_running(lock_path: Optional[Path | str] = None) -> bool:
    """Returns True if an ingestion job is currently active in-process or via lockfile."""
    with _ACTIVE_INGESTION_LOCK:
        if _ACTIVE_INGESTION_JOBS:
            return True

    lf = _get_ingestion_lock_path(lock_path)
    if lf.is_file():
        try:
            data = json.loads(lf.read_text(encoding="utf-8"))
            pid = int(data.get("pid", 0))
            if pid > 0:
                # Verify process is alive
                os.kill(pid, 0)
                return True
        except ProcessLookupError:
            # Stale lockfile from dead process
            try:
                lf.unlink(missing_ok=True)
            except Exception:
                pass
            return False
        except Exception:
            return True
    return False


@contextmanager
def ingestion_job_lock(
    job_id: Optional[str] = None,
    lock_path: Optional[Path | str] = None,
) -> Generator[str, None, None]:
    """Marks an ingestion job as running (both in-memory and via lockfile) for the duration of the block."""
    jid = job_id or f"ing_{uuid.uuid4().hex[:10]}"
    lf = _get_ingestion_lock_path(lock_path)
    with _ACTIVE_INGESTION_LOCK:
        _ACTIVE_INGESTION_JOBS.add(jid)
        try:
            lf.parent.mkdir(parents=True, exist_ok=True)
            lf.write_text(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "job_id": jid,
                        "started_at": datetime.now(timezone.utc).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
        except Exception:
            pass
    try:
        yield jid
    finally:
        with _ACTIVE_INGESTION_LOCK:
            _ACTIVE_INGESTION_JOBS.discard(jid)
            if not _ACTIVE_INGESTION_JOBS:
                try:
                    lf.unlink(missing_ok=True)
                except Exception:
                    pass


def resolve_paths(
    *,
    webapp_db_path: Optional[Path | str] = None,
    qdrant_path: Optional[Path | str] = None,
    graph_db_path: Optional[Path | str] = None,
    images_dirs: Optional[Sequence[Path | str]] = None,
    uploads_dirs: Optional[Sequence[Path | str]] = None,
    backups_root: Optional[Path | str] = None,
    logs_db_path: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Resolves all store paths with environment variable and argument overrides."""
    w_db = Path(
        webapp_db_path
        or os.environ.get("WEBAPP_DB_PATH")
        or (REPO_ROOT / "pdf-qa-webapp" / "backend" / "data" / "webapp.db")
    ).resolve()

    q_path = Path(
        qdrant_path
        or os.environ.get("QDRANT_PATH")
        or (PIPELINE_ROOT / "data" / "qdrant")
    ).resolve()

    g_db = Path(
        graph_db_path
        or os.environ.get("GRAPH_DB_PATH")
        or (REPO_ROOT / "data" / "graph.db")
    ).resolve()

    if images_dirs is not None:
        img_dirs = [Path(p).resolve() for p in images_dirs]
    elif os.environ.get("IMAGES_DIR"):
        img_dirs = [Path(os.environ["IMAGES_DIR"]).resolve()]
    else:
        # Check both repo-level data/images and pipeline-level data/images
        candidates = [
            (REPO_ROOT / "data" / "images").resolve(),
            (PIPELINE_ROOT / "data" / "images").resolve(),
        ]
        img_dirs = []
        for c in candidates:
            if c not in img_dirs:
                img_dirs.append(c)

    if uploads_dirs is not None:
        up_dirs = [Path(p).resolve() for p in uploads_dirs]
    elif os.environ.get("UPLOADS_DIR"):
        up_dirs = [Path(os.environ["UPLOADS_DIR"]).resolve()]
    else:
        candidates = [
            (REPO_ROOT / "pdf-qa-webapp" / "backend" / "data" / "uploads").resolve(),
            (PIPELINE_ROOT / "data" / "uploads").resolve(),
        ]
        up_dirs = []
        for c in candidates:
            if c not in up_dirs:
                up_dirs.append(c)

    b_root = Path(
        backups_root
        or os.environ.get("BACKUPS_DIR")
        or (REPO_ROOT / "data" / "backups")
    ).resolve()

    l_db = Path(logs_db_path or get_db_path()).resolve()

    t_db = Path(
        os.environ.get("TERM_INDEX_PATH")
        or (PIPELINE_ROOT / "data" / "domains" / "term_index.db")
    ).resolve()

    return {
        "webapp_db_path": w_db,
        "qdrant_path": q_path,
        "graph_db_path": g_db,
        "images_dirs": img_dirs,
        "uploads_dirs": up_dirs,
        "backups_root": b_root,
        "logs_db_path": l_db,
        "term_index_path": t_db,
    }


def _ensure_webapp_tables(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS chat_sessions (
                session_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT UNIQUE NOT NULL,
                session_id TEXT NOT NULL,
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
                doc_id TEXT NOT NULL,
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
            """
        )


def _list_image_files(images_dirs: Sequence[Path]) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()
    for d in images_dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.rglob("*")):
            if f.is_file() and f.name != ".gitkeep":
                resolved = f.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(resolved)
    return files


def _list_uploaded_pdfs(uploads_dirs: Sequence[Path]) -> list[Path]:
    files: list[Path] = []
    seen: set[Path] = set()
    for d in uploads_dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.rglob("*")):
            if f.is_file() and f.name != ".gitkeep" and f.suffix.lower() == ".pdf":
                resolved = f.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(resolved)
    return files


def _inspect_dedup_registry(
    webapp_db_path: Path,
    dedup_services: Optional[Sequence[Any]] = None,
) -> tuple[int, list[str], dict[str, Any]]:
    """Returns (count, sample_ids, serialized_state) for dedup registries."""
    services = list(dedup_services) if dedup_services is not None else get_registered_dedup_services()
    hashes: dict[str, str] = {}
    docs_state: dict[str, dict[str, Any]] = {}
    embeddings_state: dict[str, list[float]] = {}

    for svc in services:
        try:
            for h, did in getattr(svc.hasher, "_hashes", {}).items():
                hashes[str(h)] = str(did)
            for did, doc_obj in getattr(svc, "_docs", {}).items():
                docs_state[str(did)] = {
                    "doc_id": getattr(doc_obj, "doc_id", str(did)),
                    "file_hash": getattr(doc_obj, "file_hash", ""),
                    "version": getattr(doc_obj, "version", 1),
                    "status": getattr(doc_obj, "status", "active"),
                }
            for did, vec in getattr(svc.near_dup, "_doc_embeddings", {}).items():
                embeddings_state[str(did)] = [float(x) for x in vec.tolist()] if hasattr(vec, "tolist") else list(vec)
        except Exception:
            pass

    # Also include any documents in SQLite documents table if not yet in in-memory service
    if webapp_db_path.is_file():
        try:
            with sqlite3.connect(str(webapp_db_path)) as conn:
                conn.row_factory = sqlite3.Row
                for r in conn.execute("SELECT doc_id, file_hash, version, status FROM documents").fetchall():
                    did = str(r["doc_id"])
                    fhash = str(r["file_hash"])
                    hashes.setdefault(fhash, did)
                    docs_state.setdefault(
                        did,
                        {
                            "doc_id": did,
                            "file_hash": fhash,
                            "version": int(r["version"] or 1),
                            "status": str(r["status"] or "active"),
                        },
                    )
        except Exception:
            pass

    unique_ids = sorted(set(hashes.values()) | set(docs_state.keys()) | set(embeddings_state.keys()))
    state = {
        "hashes": hashes,
        "docs": docs_state,
        "embeddings": embeddings_state,
    }
    return len(unique_ids), unique_ids[:20], state


def preview_clear_counts(
    *,
    webapp_db_path: Optional[Path | str] = None,
    qdrant_path: Optional[Path | str] = None,
    graph_db_path: Optional[Path | str] = None,
    images_dirs: Optional[Sequence[Path | str]] = None,
    uploads_dirs: Optional[Sequence[Path | str]] = None,
    logs_db_path: Optional[Path | str] = None,
    dedup_services: Optional[Sequence[Any]] = None,
) -> dict[str, Any]:
    """Computes real counts per store (to be cleared) and kept stores without mutating anything."""
    paths = resolve_paths(
        webapp_db_path=webapp_db_path,
        qdrant_path=qdrant_path,
        graph_db_path=graph_db_path,
        images_dirs=images_dirs,
        uploads_dirs=uploads_dirs,
        logs_db_path=logs_db_path,
    )

    w_db: Path = paths["webapp_db_path"]
    q_path: Path = paths["qdrant_path"]
    g_db: Path = paths["graph_db_path"]
    img_dirs: list[Path] = paths["images_dirs"]
    up_dirs: list[Path] = paths["uploads_dirs"]
    l_db: Path = paths["logs_db_path"]

    chunks_count = 0
    review_queue_count = 0
    documents_count = 0
    chat_sessions_count = 0
    chat_messages_count = 0
    active_chunk_ids: list[str] = []

    if w_db.is_file():
        try:
            _ensure_webapp_tables(w_db)
            with sqlite3.connect(str(w_db)) as conn:
                conn.row_factory = sqlite3.Row
                chunks_count = int(conn.execute("SELECT COUNT(*) as c FROM chunks").fetchone()["c"])
                documents_count = int(conn.execute("SELECT COUNT(*) as c FROM documents").fetchone()["c"])
                review_queue_count = int(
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
                chat_sessions_count = int(conn.execute("SELECT COUNT(*) as c FROM chat_sessions").fetchone()["c"])
                chat_messages_count = int(conn.execute("SELECT COUNT(*) as c FROM chat_messages").fetchone()["c"])
                active_chunk_ids = [
                    str(r["chunk_id"])
                    for r in conn.execute(
                        """
                        SELECT c.chunk_id
                        FROM chunks c
                        JOIN documents d ON c.doc_id = d.doc_id
                        WHERE c.status = 'active' AND d.status = 'active'
                        """
                    ).fetchall()
                ]
        except Exception:
            pass

    vector_count = 0
    try:
        from retrieval.vector_store import VectorStore

        vs = VectorStore(path=q_path)
        vector_count = vs.count_active_chunks()
        if not active_chunk_ids:
            active_chunk_ids = vs.list_active_chunk_ids()
    except Exception:
        vector_count = 0

    graph_nodes_count = 0
    graph_edges_count = 0
    if g_db.is_file():
        try:
            from graph.store import SQLiteGraphStore

            gs = SQLiteGraphStore(db_path=g_db)
            graph_nodes_count = gs.count_nodes()
            graph_edges_count = gs.count_edges(active_only=False)
        except Exception:
            pass

    dedup_count, _, _ = _inspect_dedup_registry(w_db, dedup_services=dedup_services)
    image_files = _list_image_files(img_dirs)
    uploaded_pdfs = _list_uploaded_pdfs(up_dirs)

    logs_events_count = 0
    if l_db.is_file():
        try:
            with sqlite3.connect(str(l_db)) as conn:
                conn.row_factory = sqlite3.Row
                logs_events_count = int(conn.execute("SELECT COUNT(*) as c FROM events").fetchone()["c"])
        except Exception:
            pass

    stores = {
        "chunks": chunks_count,
        "vector_store": vector_count,
        "graph_nodes": graph_nodes_count,
        "graph_edges": graph_edges_count,
        "review_queue": review_queue_count,
        "documents": documents_count,
        "dedup_registry": dedup_count,
        "image_files": len(image_files),
    }

    kept = {
        "uploaded_pdfs": len(uploaded_pdfs),
        "chat_sessions": chat_sessions_count,
        "chat_messages": chat_messages_count,
        "logs_events": logs_events_count,
    }

    return {
        "stores": stores,
        "kept": kept,
        "active_chunk_ids": active_chunk_ids,
        "ingestion_running": is_ingestion_running(),
    }


def _sqlite_backup_file(src_path: Path, dst_path: Path) -> None:
    if not src_path.is_file():
        return
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(src_path)) as src_conn:
        with sqlite3.connect(str(dst_path)) as dst_conn:
            src_conn.backup(dst_conn)


def _prune_old_backups(backups_root: Path, max_backups: int) -> list[str]:
    if not backups_root.is_dir() or max_backups < 1:
        return []
    dirs = sorted(
        [d for d in backups_root.iterdir() if d.is_dir() and (d / "manifest.json").is_file()],
        key=lambda p: p.name,
    )
    pruned: list[str] = []
    while len(dirs) > max_backups:
        old = dirs.pop(0)
        try:
            shutil.rmtree(old)
            pruned.append(str(old))
        except Exception:
            pass
    return pruned


def _create_backup(
    paths: dict[str, Any],
    counts_before: dict[str, int],
    dedup_state: dict[str, Any],
    *,
    actor: str,
    reason: str,
    max_backups: int = 3,
) -> tuple[Path, list[str]]:
    backups_root: Path = paths["backups_root"]
    ts_slug = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    backup_dir = backups_root / ts_slug
    backup_dir.mkdir(parents=True, exist_ok=True)

    w_db: Path = paths["webapp_db_path"]
    g_db: Path = paths["graph_db_path"]
    q_path: Path = paths["qdrant_path"]
    img_dirs: list[Path] = paths["images_dirs"]

    if w_db.is_file():
        _sqlite_backup_file(w_db, backup_dir / "webapp.db")

    if g_db.is_file():
        _sqlite_backup_file(g_db, backup_dir / "graph.db")

    t_db: Optional[Path] = paths.get("term_index_path")
    if t_db and t_db.is_file():
        _sqlite_backup_file(t_db, backup_dir / "term_index.db")

    if q_path.is_dir():
        from retrieval.vector_store import close_qdrant_client

        close_qdrant_client(q_path)
        shutil.copytree(q_path, backup_dir / "qdrant", dirs_exist_ok=True)

    images_backup_dir = backup_dir / "images"
    images_backup_dir.mkdir(parents=True, exist_ok=True)
    image_manifest: list[dict[str, str]] = []
    for idx, img_dir in enumerate(img_dirs):
        if not img_dir.is_dir():
            continue
        for f in sorted(img_dir.rglob("*")):
            if f.is_file() and f.name != ".gitkeep":
                rel = f.relative_to(img_dir)
                target = images_backup_dir / f"dir_{idx}" / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, target)
                image_manifest.append(
                    {
                        "source_dir": str(img_dir),
                        "rel_path": str(rel),
                        "backup_rel_path": str(Path(f"dir_{idx}") / rel),
                    }
                )

    (backup_dir / "dedup_state.json").write_text(
        json.dumps(dedup_state, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "actor": actor,
        "reason": reason,
        "counts_before": counts_before,
        "paths": {
            "webapp_db_path": str(w_db),
            "qdrant_path": str(q_path),
            "graph_db_path": str(g_db),
            "images_dirs": [str(d) for d in img_dirs],
        },
        "images": image_manifest,
    }
    (backup_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    pruned = _prune_old_backups(backups_root, max_backups=max_backups)
    return backup_dir, pruned


def clear_all_chunks(
    actor: str = "cli",
    reason: str = "manual_clear",
    backup: bool = True,
    dry_run: bool = False,
    *,
    max_backups: Optional[int] = None,
    webapp_db_path: Optional[Path | str] = None,
    qdrant_path: Optional[Path | str] = None,
    graph_db_path: Optional[Path | str] = None,
    images_dirs: Optional[Sequence[Path | str]] = None,
    uploads_dirs: Optional[Sequence[Path | str]] = None,
    backups_root: Optional[Path | str] = None,
    logs_db_path: Optional[Path | str] = None,
    dedup_services: Optional[Sequence[Any]] = None,
    lock_path: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Clears all ingestion-derived stores, optionally backing up first and logging one data_change per store."""
    if is_ingestion_running(lock_path=lock_path):
        raise IngestionInProgressError(
            "Refusing to clear chunks: an ingestion job is currently running."
        )

    effective_max_backups = (
        max_backups
        if max_backups is not None
        else int(os.environ.get("CLEAR_CHUNKS_MAX_BACKUPS", "3"))
    )

    paths = resolve_paths(
        webapp_db_path=webapp_db_path,
        qdrant_path=qdrant_path,
        graph_db_path=graph_db_path,
        images_dirs=images_dirs,
        uploads_dirs=uploads_dirs,
        backups_root=backups_root,
        logs_db_path=logs_db_path,
    )

    w_db: Path = paths["webapp_db_path"]
    q_path: Path = paths["qdrant_path"]
    g_db: Path = paths["graph_db_path"]
    img_dirs: list[Path] = paths["images_dirs"]
    up_dirs: list[Path] = paths["uploads_dirs"]
    l_db: Path = paths["logs_db_path"]

    with _MAINTENANCE_LOCK:
        if is_ingestion_running(lock_path=lock_path):
            raise IngestionInProgressError(
                "Refusing to clear chunks: an ingestion job is currently running."
            )

        with trace_context(
            component="maintenance.clear_chunks",
            step_name="clear_all_chunks",
            input_payload={
                "actor": actor,
                "reason": reason,
                "backup": backup,
                "dry_run": dry_run,
            },
            log_root_step=True,
        ) as trace_id:
            preview = preview_clear_counts(
                webapp_db_path=w_db,
                qdrant_path=q_path,
                graph_db_path=g_db,
                images_dirs=img_dirs,
                uploads_dirs=up_dirs,
                logs_db_path=l_db,
                dedup_services=dedup_services,
            )
            counts_before: dict[str, int] = dict(preview["stores"])
            kept_counts: dict[str, int] = dict(preview["kept"])
            _, dedup_sample_ids, dedup_state = _inspect_dedup_registry(
                w_db, dedup_services=dedup_services
            )

            if dry_run:
                report = {
                    "status": "dry_run",
                    "trace_id": trace_id,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "actor": actor,
                    "reason": reason,
                    "dry_run": True,
                    "backup_path": None,
                    "pruned_backups": [],
                    "counts_before": counts_before,
                    "counts_after": counts_before,
                    "stores": {
                        s: {
                            "count_before": counts_before[s],
                            "count_after": counts_before[s],
                            "affected_count": 0,
                            "status": "dry_run",
                        }
                        for s in STORE_ORDER
                    },
                    "kept": kept_counts,
                    "errors": [],
                }
                log_step(
                    component="maintenance.clear_chunks",
                    step_name="clear_all_chunks_dry_run",
                    input_payload={"actor": actor, "reason": reason},
                    output_payload=report,
                    trace_id=trace_id,
                    db_path=l_db,
                )
                return report

            backup_dir_str: Optional[str] = None
            pruned_backups: list[str] = []
            if backup:
                backup_dir, pruned_backups = _create_backup(
                    paths,
                    counts_before,
                    dedup_state,
                    actor=actor,
                    reason=reason,
                    max_backups=effective_max_backups,
                )
                backup_dir_str = str(backup_dir)

            store_reports: dict[str, dict[str, Any]] = {}
            errors: list[dict[str, str]] = []

            def _run_hook_if_any(store_name: str) -> None:
                hook = _STORE_OVERRIDE_HOOKS.get(store_name)
                if hook is not None:
                    hook()

            # 1. review_queue (logged and cleared before/with chunks table)
            rq_before = counts_before["review_queue"]
            rq_sample: list[str] = []
            try:
                _run_hook_if_any("review_queue")
                _ensure_webapp_tables(w_db)
                with sqlite3.connect(str(w_db)) as conn:
                    conn.row_factory = sqlite3.Row
                    rq_sample = [
                        str(r["chunk_id"])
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
                    conn.execute(
                        "DELETE FROM chunks WHERE verification_status IN ('pending', 'unverified')"
                    )
                    conn.commit()
                rq_after = 0
                log_data_change(
                    store="review_queue",
                    operation="clear",
                    count_before=rq_before,
                    count_after=rq_after,
                    affected_count=rq_before,
                    affected_ids_sample=rq_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["review_queue"] = {
                    "count_before": rq_before,
                    "count_after": rq_after,
                    "affected_count": rq_before,
                    "status": "ok",
                }
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                errors.append({"store": "review_queue", "error": err_msg})
                log_data_change(
                    store="review_queue",
                    operation="clear",
                    count_before=rq_before,
                    count_after=rq_before,
                    affected_count=0,
                    affected_ids_sample=rq_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    status="error",
                    error=err_msg,
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["review_queue"] = {
                    "count_before": rq_before,
                    "count_after": rq_before,
                    "affected_count": 0,
                    "status": "error",
                    "error": err_msg,
                }

            # 2. chunks table
            chunks_before = counts_before["chunks"]
            chunks_sample: list[str] = []
            try:
                _run_hook_if_any("chunks")
                _ensure_webapp_tables(w_db)
                with sqlite3.connect(str(w_db)) as conn:
                    conn.row_factory = sqlite3.Row
                    chunks_sample = [
                        str(r["chunk_id"])
                        for r in conn.execute("SELECT chunk_id FROM chunks LIMIT 20").fetchall()
                    ]
                    conn.execute("DELETE FROM chunks")
                    conn.commit()
                chunks_after = 0
                log_data_change(
                    store="chunks",
                    operation="clear",
                    count_before=chunks_before,
                    count_after=chunks_after,
                    affected_count=chunks_before,
                    affected_ids_sample=chunks_sample or rq_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["chunks"] = {
                    "count_before": chunks_before,
                    "count_after": chunks_after,
                    "affected_count": chunks_before,
                    "status": "ok",
                }
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                errors.append({"store": "chunks", "error": err_msg})
                log_data_change(
                    store="chunks",
                    operation="clear",
                    count_before=chunks_before,
                    count_after=chunks_before,
                    affected_count=0,
                    affected_ids_sample=chunks_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    status="error",
                    error=err_msg,
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["chunks"] = {
                    "count_before": chunks_before,
                    "count_after": chunks_before,
                    "affected_count": 0,
                    "status": "error",
                    "error": err_msg,
                }

            # 3. documents table
            docs_before = counts_before["documents"]
            docs_sample: list[str] = []
            try:
                _run_hook_if_any("documents")
                _ensure_webapp_tables(w_db)
                with sqlite3.connect(str(w_db)) as conn:
                    conn.row_factory = sqlite3.Row
                    docs_sample = [
                        str(r["doc_id"])
                        for r in conn.execute("SELECT doc_id FROM documents LIMIT 20").fetchall()
                    ]
                    conn.execute("DELETE FROM documents")
                    conn.commit()
                docs_after = 0
                log_data_change(
                    store="documents",
                    operation="clear",
                    count_before=docs_before,
                    count_after=docs_after,
                    affected_count=docs_before,
                    affected_ids_sample=docs_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["documents"] = {
                    "count_before": docs_before,
                    "count_after": docs_after,
                    "affected_count": docs_before,
                    "status": "ok",
                }
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                errors.append({"store": "documents", "error": err_msg})
                log_data_change(
                    store="documents",
                    operation="clear",
                    count_before=docs_before,
                    count_after=docs_before,
                    affected_count=0,
                    affected_ids_sample=docs_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    status="error",
                    error=err_msg,
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["documents"] = {
                    "count_before": docs_before,
                    "count_after": docs_before,
                    "affected_count": 0,
                    "status": "error",
                    "error": err_msg,
                }

            # 4. vector_store (Qdrant)
            vec_before = counts_before["vector_store"]
            vec_sample: list[str] = []
            try:
                _run_hook_if_any("vector_store")
                from retrieval.vector_store import VectorStore

                vs = VectorStore(path=q_path)
                vec_sample = vs.list_active_chunk_ids(limit=20)
                vs.clear_all(log_event=False)
                vec_after = vs.count_active_chunks()
                log_data_change(
                    store="vector_store",
                    operation="clear",
                    count_before=vec_before,
                    count_after=vec_after,
                    affected_count=vec_before,
                    affected_ids_sample=vec_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["vector_store"] = {
                    "count_before": vec_before,
                    "count_after": vec_after,
                    "affected_count": vec_before,
                    "status": "ok",
                }
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                errors.append({"store": "vector_store", "error": err_msg})
                log_data_change(
                    store="vector_store",
                    operation="clear",
                    count_before=vec_before,
                    count_after=vec_before,
                    affected_count=0,
                    affected_ids_sample=vec_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    status="error",
                    error=err_msg,
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["vector_store"] = {
                    "count_before": vec_before,
                    "count_after": vec_before,
                    "affected_count": 0,
                    "status": "error",
                    "error": err_msg,
                }

            # 5. graph_edges (cleared before graph_nodes due to foreign key references)
            edges_before = counts_before["graph_edges"]
            edges_sample: list[str] = []
            try:
                _run_hook_if_any("graph_edges")
                from graph.store import SQLiteGraphStore

                gs = SQLiteGraphStore(db_path=g_db)
                with gs._connect() as conn:
                    edges_sample = [
                        str(r["edge_id"])
                        for r in conn.execute("SELECT edge_id FROM edges LIMIT 20").fetchall()
                    ]
                    conn.execute("DELETE FROM edges")
                    conn.execute("DELETE FROM chunk_sources")
                    conn.commit()
                edges_after = gs.count_edges(active_only=False)
                log_data_change(
                    store="graph_edges",
                    operation="clear",
                    count_before=edges_before,
                    count_after=edges_after,
                    affected_count=edges_before,
                    affected_ids_sample=edges_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["graph_edges"] = {
                    "count_before": edges_before,
                    "count_after": edges_after,
                    "affected_count": edges_before,
                    "status": "ok",
                }
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                errors.append({"store": "graph_edges", "error": err_msg})
                log_data_change(
                    store="graph_edges",
                    operation="clear",
                    count_before=edges_before,
                    count_after=edges_before,
                    affected_count=0,
                    affected_ids_sample=edges_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    status="error",
                    error=err_msg,
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["graph_edges"] = {
                    "count_before": edges_before,
                    "count_after": edges_before,
                    "affected_count": 0,
                    "status": "error",
                    "error": err_msg,
                }

            # 6. graph_nodes
            nodes_before = counts_before["graph_nodes"]
            nodes_sample: list[str] = []
            try:
                _run_hook_if_any("graph_nodes")
                from graph.store import SQLiteGraphStore

                gs = SQLiteGraphStore(db_path=g_db)
                with gs._connect() as conn:
                    nodes_sample = [
                        str(r["node_id"])
                        for r in conn.execute("SELECT node_id FROM nodes LIMIT 20").fetchall()
                    ]
                    conn.execute("DELETE FROM edges")
                    conn.execute("DELETE FROM nodes")
                    conn.commit()
                nodes_after = gs.count_nodes()
                log_data_change(
                    store="graph_nodes",
                    operation="clear",
                    count_before=nodes_before,
                    count_after=nodes_after,
                    affected_count=nodes_before,
                    affected_ids_sample=nodes_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["graph_nodes"] = {
                    "count_before": nodes_before,
                    "count_after": nodes_after,
                    "affected_count": nodes_before,
                    "status": "ok",
                }
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                errors.append({"store": "graph_nodes", "error": err_msg})
                log_data_change(
                    store="graph_nodes",
                    operation="clear",
                    count_before=nodes_before,
                    count_after=nodes_before,
                    affected_count=0,
                    affected_ids_sample=nodes_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    status="error",
                    error=err_msg,
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["graph_nodes"] = {
                    "count_before": nodes_before,
                    "count_after": nodes_before,
                    "affected_count": 0,
                    "status": "error",
                    "error": err_msg,
                }

            # 7. dedup_registry
            dedup_before = counts_before["dedup_registry"]
            try:
                _run_hook_if_any("dedup_registry")
                services = (
                    list(dedup_services)
                    if dedup_services is not None
                    else get_registered_dedup_services()
                )
                for svc in services:
                    try:
                        svc.hasher._hashes.clear()
                    except Exception:
                        pass
                    try:
                        svc.near_dup._doc_embeddings.clear()
                    except Exception:
                        pass
                    try:
                        svc._docs.clear()
                    except Exception:
                        pass
                dedup_after = 0
                log_data_change(
                    store="dedup_registry",
                    operation="clear",
                    count_before=dedup_before,
                    count_after=dedup_after,
                    affected_count=dedup_before,
                    affected_ids_sample=dedup_sample_ids,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["dedup_registry"] = {
                    "count_before": dedup_before,
                    "count_after": dedup_after,
                    "affected_count": dedup_before,
                    "status": "ok",
                }
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                errors.append({"store": "dedup_registry", "error": err_msg})
                log_data_change(
                    store="dedup_registry",
                    operation="clear",
                    count_before=dedup_before,
                    count_after=dedup_before,
                    affected_count=0,
                    affected_ids_sample=dedup_sample_ids,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    status="error",
                    error=err_msg,
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["dedup_registry"] = {
                    "count_before": dedup_before,
                    "count_after": dedup_before,
                    "affected_count": 0,
                    "status": "error",
                    "error": err_msg,
                }

            # 8. image_files (extracted figures in data/images; NEVER touches data/uploads)
            img_before = counts_before["image_files"]
            img_files = _list_image_files(img_dirs)
            img_sample = [f.name for f in img_files[:20]]
            try:
                _run_hook_if_any("image_files")
                deleted_imgs = 0
                for f in img_files:
                    f.unlink(missing_ok=True)
                    deleted_imgs += 1
                img_after = len(_list_image_files(img_dirs))
                log_data_change(
                    store="image_files",
                    operation="clear",
                    count_before=img_before,
                    count_after=img_after,
                    affected_count=deleted_imgs,
                    affected_ids_sample=img_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["image_files"] = {
                    "count_before": img_before,
                    "count_after": img_after,
                    "affected_count": deleted_imgs,
                    "status": "ok",
                }
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                errors.append({"store": "image_files", "error": err_msg})
                log_data_change(
                    store="image_files",
                    operation="clear",
                    count_before=img_before,
                    count_after=img_before,
                    affected_count=0,
                    affected_ids_sample=img_sample,
                    actor=actor,
                    reason=reason,
                    backup_path=backup_dir_str,
                    component="maintenance.clear_chunks",
                    status="error",
                    error=err_msg,
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports["image_files"] = {
                    "count_before": img_before,
                    "count_after": img_before,
                    "affected_count": 0,
                    "status": "error",
                    "error": err_msg,
                }

            # Clear term_index.db (rebuildable technical term memory) while preserving domains.json (curated)
            term_db = paths.get("term_index_path")
            if term_db and term_db.is_file():
                try:
                    from domains.term_index import TermIndex

                    tindex = TermIndex(db_path=term_db)
                    tindex.clear()
                except Exception:
                    pass

            counts_after = {
                s: int(store_reports[s]["count_after"]) for s in STORE_ORDER
            }
            overall_status = "ok" if not errors else "partial_error"

            report = {
                "status": overall_status,
                "trace_id": trace_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "actor": actor,
                "reason": reason,
                "dry_run": False,
                "backup_path": backup_dir_str,
                "pruned_backups": pruned_backups,
                "counts_before": counts_before,
                "counts_after": counts_after,
                "stores": {s: store_reports[s] for s in STORE_ORDER},
                "kept": kept_counts,
                "errors": errors,
            }

            log_step(
                component="maintenance.clear_chunks",
                step_name="clear_all_chunks_summary",
                input_payload={
                    "actor": actor,
                    "reason": reason,
                    "backup": backup,
                    "dry_run": dry_run,
                },
                output_payload=report,
                status="ok" if not errors else "error",
                error="; ".join(f"{e['store']}: {e['error']}" for e in errors) if errors else None,
                trace_id=trace_id,
                db_path=l_db,
            )

            return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Universal 'clear all chunks' utility for pdf-qa-pipeline."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report store counts without modifying any data.",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Skip creating a backup in data/backups/<UTC timestamp>/ before clearing.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Required confirmation flag to execute a non-dry-run clear.",
    )
    parser.add_argument(
        "--actor",
        default="cli",
        help="Actor recorded in data_change log events (default: cli).",
    )
    parser.add_argument(
        "--reason",
        default="cli_clear_all_chunks",
        help="Reason recorded in data_change log events.",
    )

    args = parser.parse_args(argv)

    if not args.dry_run and not args.yes:
        print(
            "Error: Refusing to clear chunks without --yes (or use --dry-run to preview).",
            file=sys.stderr,
        )
        return 2

    try:
        report = clear_all_chunks(
            actor=args.actor,
            reason=args.reason,
            backup=not args.no_backup,
            dry_run=args.dry_run,
        )
    except IngestionInProgressError as exc:
        print(f"Error (409 Conflict): {exc}", file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2))
    return 0 if report["status"] in ("ok", "dry_run") else 1


if __name__ == "__main__":
    raise SystemExit(main())
