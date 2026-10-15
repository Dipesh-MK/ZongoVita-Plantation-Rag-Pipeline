"""Restore ingestion stores from a backup directory created by maintenance.clear_chunks.

CLI Usage:
    python -m maintenance.restore <backup_dir>
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

from maintenance.clear_chunks import (
    STORE_ORDER,
    _MAINTENANCE_LOCK,
    _ensure_webapp_tables,
    _list_image_files,
    get_registered_dedup_services,
    preview_clear_counts,
    resolve_paths,
)
from observability.logger import log_data_change, log_step, trace_context
from storage.models import Document as PipelineDocument


def restore_backup(
    backup_dir: Path | str,
    *,
    actor: str = "cli",
    reason: str = "restore_backup",
    webapp_db_path: Optional[Path | str] = None,
    qdrant_path: Optional[Path | str] = None,
    graph_db_path: Optional[Path | str] = None,
    images_dirs: Optional[Sequence[Path | str]] = None,
    logs_db_path: Optional[Path | str] = None,
    dedup_services: Optional[Sequence[Any]] = None,
) -> dict[str, Any]:
    """Restores all ingestion-derived stores from a backup directory and logs one data_change per store."""
    b_dir = Path(backup_dir).resolve()
    manifest_path = b_dir / "manifest.json"
    if not b_dir.is_dir() or not manifest_path.is_file():
        raise FileNotFoundError(
            f"Invalid backup directory '{b_dir}': manifest.json not found."
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_paths = manifest.get("paths", {})

    paths = resolve_paths(
        webapp_db_path=webapp_db_path or manifest_paths.get("webapp_db_path"),
        qdrant_path=qdrant_path or manifest_paths.get("qdrant_path"),
        graph_db_path=graph_db_path or manifest_paths.get("graph_db_path"),
        images_dirs=images_dirs or manifest_paths.get("images_dirs"),
        logs_db_path=logs_db_path,
    )

    w_db: Path = paths["webapp_db_path"]
    q_path: Path = paths["qdrant_path"]
    g_db: Path = paths["graph_db_path"]
    img_dirs: list[Path] = paths["images_dirs"]
    l_db: Path = paths["logs_db_path"]

    with _MAINTENANCE_LOCK:
        with trace_context(
            component="maintenance.restore",
            step_name="restore_backup",
            input_payload={
                "backup_dir": str(b_dir),
                "actor": actor,
                "reason": reason,
            },
            log_root_step=True,
        ) as trace_id:
            before_preview = preview_clear_counts(
                webapp_db_path=w_db,
                qdrant_path=q_path,
                graph_db_path=g_db,
                images_dirs=img_dirs,
                logs_db_path=l_db,
                dedup_services=dedup_services,
            )
            counts_before = dict(before_preview["stores"])

            # 1. Restore documents, chunks, review_queue in webapp.db (preserving chat_sessions, chat_messages, llm_config)
            backup_webapp_db = b_dir / "webapp.db"
            _ensure_webapp_tables(w_db)
            restored_doc_ids: list[str] = []
            restored_chunk_ids: list[str] = []
            restored_rq_ids: list[str] = []

            if backup_webapp_db.is_file():
                with sqlite3.connect(str(backup_webapp_db)) as src_conn:
                    src_conn.row_factory = sqlite3.Row
                    doc_rows = src_conn.execute("SELECT * FROM documents").fetchall()
                    chunk_rows = src_conn.execute("SELECT * FROM chunks").fetchall()

                with sqlite3.connect(str(w_db)) as dst_conn:
                    dst_conn.execute("DELETE FROM chunks")
                    dst_conn.execute("DELETE FROM documents")
                    for r in doc_rows:
                        d = dict(r)
                        restored_doc_ids.append(str(d["doc_id"]))
                        dst_conn.execute(
                            """
                            INSERT OR REPLACE INTO documents (
                                doc_id, filename, file_hash, version, status,
                                superseded_by, uploaded_at, chunk_count, doc_type
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                d.get("doc_id"),
                                d.get("filename"),
                                d.get("file_hash"),
                                d.get("version", 1),
                                d.get("status", "active"),
                                d.get("superseded_by"),
                                d.get("uploaded_at", ""),
                                d.get("chunk_count", 0),
                                d.get("doc_type", "digital"),
                            ),
                        )
                    for r in chunk_rows:
                        c = dict(r)
                        cid = str(c["chunk_id"])
                        restored_chunk_ids.append(cid)
                        if c.get("verification_status") in ("pending", "unverified"):
                            restored_rq_ids.append(cid)
                        dst_conn.execute(
                            """
                            INSERT OR REPLACE INTO chunks (
                                chunk_id, doc_id, page, bbox, block_type, parent_section_id,
                                verification_status, ocr_confidence, content, image_path, status
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                c.get("chunk_id"),
                                c.get("doc_id"),
                                c.get("page", 0),
                                c.get("bbox", "[]"),
                                c.get("block_type", "text"),
                                c.get("parent_section_id"),
                                c.get("verification_status", "pending"),
                                c.get("ocr_confidence"),
                                c.get("content", ""),
                                c.get("image_path"),
                                c.get("status", "active"),
                            ),
                        )
                    dst_conn.commit()

            # 2. Restore graph.db
            backup_graph_db = b_dir / "graph.db"
            restored_node_ids: list[str] = []
            restored_edge_ids: list[str] = []
            if backup_graph_db.is_file():
                from graph.store import SQLiteGraphStore

                gs = SQLiteGraphStore(db_path=g_db)
                with sqlite3.connect(str(backup_graph_db)) as src_conn:
                    src_conn.row_factory = sqlite3.Row
                    node_rows = src_conn.execute("SELECT * FROM nodes").fetchall()
                    edge_rows = src_conn.execute("SELECT * FROM edges").fetchall()
                    cs_rows = src_conn.execute("SELECT * FROM chunk_sources").fetchall()

                with gs._connect() as dst_conn:
                    dst_conn.execute("DELETE FROM edges")
                    dst_conn.execute("DELETE FROM nodes")
                    dst_conn.execute("DELETE FROM chunk_sources")
                    for r in node_rows:
                        n = dict(r)
                        restored_node_ids.append(str(n["node_id"]))
                        dst_conn.execute(
                            "INSERT OR REPLACE INTO nodes (node_id, canonical_name, type, aliases_json) VALUES (?, ?, ?, ?)",
                            (
                                n["node_id"],
                                n["canonical_name"],
                                n["type"],
                                n.get("aliases_json", "[]"),
                            ),
                        )
                    for r in edge_rows:
                        e = dict(r)
                        restored_edge_ids.append(str(e["edge_id"]))
                        dst_conn.execute(
                            """
                            INSERT OR REPLACE INTO edges (
                                edge_id, src_node_id, relation, dst_node_id,
                                chunk_id, doc_id, page, verification_status, confidence, active
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                e["edge_id"],
                                e["src_node_id"],
                                e["relation"],
                                e["dst_node_id"],
                                e["chunk_id"],
                                e["doc_id"],
                                e["page"],
                                e.get("verification_status", "pending"),
                                e.get("confidence", 1.0),
                                e.get("active", 1),
                            ),
                        )
                    for r in cs_rows:
                        cs = dict(r)
                        dst_conn.execute(
                            """
                            INSERT OR REPLACE INTO chunk_sources (
                                chunk_id, doc_id, page, content, verification_status, status
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (
                                cs["chunk_id"],
                                cs["doc_id"],
                                cs["page"],
                                cs["content"],
                                cs.get("verification_status", "pending"),
                                cs.get("status", "active"),
                            ),
                        )
                    dst_conn.commit()

            # 3. Restore Qdrant vector store
            backup_qdrant_dir = b_dir / "qdrant"
            restored_vec_ids: list[str] = []
            if backup_qdrant_dir.is_dir():
                from retrieval.vector_store import VectorStore, close_qdrant_client

                close_qdrant_client(q_path)
                if q_path.exists():
                    shutil.rmtree(q_path)
                shutil.copytree(backup_qdrant_dir, q_path, dirs_exist_ok=True)
                vs = VectorStore(path=q_path)
                restored_vec_ids = vs.list_active_chunk_ids(limit=20)

            # 4. Restore extracted images
            backup_images_dir = b_dir / "images"
            restored_img_names: list[str] = []
            for entry in manifest.get("images", []):
                src_file = backup_images_dir / entry["backup_rel_path"]
                if not src_file.is_file():
                    continue
                target_root = (
                    Path(images_dirs[0]).resolve()
                    if images_dirs
                    else Path(entry["source_dir"]).resolve()
                )
                dst_file = target_root / entry["rel_path"]
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)
                restored_img_names.append(dst_file.name)

            # 5. Restore dedup_registry
            dedup_file = b_dir / "dedup_state.json"
            restored_dedup_ids: list[str] = []
            if dedup_file.is_file():
                d_state = json.loads(dedup_file.read_text(encoding="utf-8"))
                hashes = d_state.get("hashes", {})
                docs_dict = d_state.get("docs", {})
                embs_dict = d_state.get("embeddings", {})
                restored_dedup_ids = sorted(
                    set(hashes.values()) | set(docs_dict.keys()) | set(embs_dict.keys())
                )
                services = (
                    list(dedup_services)
                    if dedup_services is not None
                    else get_registered_dedup_services()
                )
                for svc in services:
                    try:
                        svc.hasher._hashes.clear()
                        for h, did in hashes.items():
                            svc.hasher.register(h, did)
                        svc._docs.clear()
                        for did, dmeta in docs_dict.items():
                            svc._docs[did] = PipelineDocument(
                                doc_id=dmeta["doc_id"],
                                file_hash=dmeta["file_hash"],
                                version=int(dmeta.get("version", 1)),
                                status=dmeta.get("status", "active"),
                            )
                        svc.near_dup._doc_embeddings.clear()
                        for did, vec in embs_dict.items():
                            svc.near_dup._doc_embeddings[did] = np.array(
                                vec, dtype=np.float32
                            )
                    except Exception:
                        pass

            after_preview = preview_clear_counts(
                webapp_db_path=w_db,
                qdrant_path=q_path,
                graph_db_path=g_db,
                images_dirs=img_dirs,
                logs_db_path=l_db,
                dedup_services=dedup_services,
            )
            counts_after = dict(after_preview["stores"])

            samples_map = {
                "chunks": restored_chunk_ids[:20],
                "vector_store": restored_vec_ids[:20],
                "graph_nodes": restored_node_ids[:20],
                "graph_edges": restored_edge_ids[:20],
                "review_queue": restored_rq_ids[:20],
                "documents": restored_doc_ids[:20],
                "dedup_registry": restored_dedup_ids[:20],
                "image_files": restored_img_names[:20],
            }

            store_reports: dict[str, dict[str, Any]] = {}
            for s in STORE_ORDER:
                cb = counts_before[s]
                ca = counts_after[s]
                affected = max(0, ca - cb) if ca >= cb else ca
                log_data_change(
                    store=s,
                    operation="restore",
                    count_before=cb,
                    count_after=ca,
                    affected_count=affected,
                    affected_ids_sample=samples_map.get(s, []),
                    actor=actor,
                    reason=reason,
                    backup_path=str(b_dir),
                    component="maintenance.restore",
                    trace_id=trace_id,
                    db_path=l_db,
                )
                store_reports[s] = {
                    "count_before": cb,
                    "count_after": ca,
                    "affected_count": affected,
                    "status": "ok",
                }

            report = {
                "status": "ok",
                "trace_id": trace_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "actor": actor,
                "reason": reason,
                "backup_path": str(b_dir),
                "counts_before": counts_before,
                "counts_after": counts_after,
                "stores": store_reports,
            }

            log_step(
                component="maintenance.restore",
                step_name="restore_backup_summary",
                input_payload={"backup_dir": str(b_dir), "actor": actor},
                output_payload=report,
                trace_id=trace_id,
                db_path=l_db,
            )

            return report


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Restore ingestion stores from a backup directory."
    )
    parser.add_argument(
        "backup_dir",
        help="Path to the backup directory (e.g. data/backups/20261013T060000Z)",
    )
    parser.add_argument(
        "--actor",
        default="cli",
        help="Actor recorded in data_change log events (default: cli).",
    )
    parser.add_argument(
        "--reason",
        default="cli_restore_backup",
        help="Reason recorded in data_change log events.",
    )
    args = parser.parse_args(argv)

    report = restore_backup(
        args.backup_dir,
        actor=args.actor,
        reason=args.reason,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
