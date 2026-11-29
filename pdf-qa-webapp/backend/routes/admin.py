"""Admin routes for web source sync, review queue, diffs, RBAC governance, and universal maintenance.

All routes enforce Decision D3 (ADMIN_TOKEN if set in environment, else loopback-only).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
PIPELINE_ROOT = Path(__file__).resolve().parents[2] / "pdf-qa-pipeline"
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

from chat_store import chat_store
from graph.store import SQLiteGraphStore
from maintenance.clear_chunks import (
    IngestionInProgressError,
    clear_all_chunks,
    preview_clear_counts,
)
from retrieval.vector_store import VectorStore
from review.db import ReviewDB
from review.models import ReviewItem
from storage.models import Chunk
from webingest.config import DEFAULT_CHANGES_DIR
from webingest.crawler_backend import Crawl4AIBackend, derive_default_include_paths
from webingest.db import CrawlDB
from webingest.models import Source
from webingest.ssrf import SSRFBlockedError, validate_url_ssrf
from webingest.sync_worker import SyncConflictError, SyncWorker

logger = logging.getLogger("pdf_qa_webapp.admin")

router = APIRouter()

# -----------------------------------------------------------------------------
# Decision D3: Admin Access Control Guard
# -----------------------------------------------------------------------------

def verify_admin_access(request: Request) -> bool:
    """Enforces Decision D3: ADMIN_TOKEN if set, else loopback-only."""
    token = os.environ.get("ADMIN_TOKEN")
    if token:
        auth_header = request.headers.get("Authorization", "")
        query_token = request.query_params.get("token", "")
        if auth_header == f"Bearer {token}" or query_token == token:
            return True
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Invalid or missing ADMIN_TOKEN.",
        )

    # Loopback only when ADMIN_TOKEN is unset
    client_host = request.client.host if request.client else ""
    if client_host in ("127.0.0.1", "::1", "localhost", "testclient"):
        return True

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Forbidden: Admin access restricted to loopback interface.",
    )


# -----------------------------------------------------------------------------
# SSE Broadcast System for Live Sync Progress
# -----------------------------------------------------------------------------

_SYNC_STREAM_SUBSCRIBERS: Set[asyncio.Queue[str]] = set()


def broadcast_sync_event(event_dict: Dict[str, Any]) -> None:
    """Broadcasts a progress event to all active SSE listeners."""
    msg = json.dumps(event_dict)
    for q in list(_SYNC_STREAM_SUBSCRIBERS):
        try:
            q.put_nowait(msg)
        except Exception:
            pass


@router.get("", include_in_schema=False)
@router.get("/", include_in_schema=False)
async def serve_admin_page(authorized: bool = Depends(verify_admin_access)):
    return FileResponse(FRONTEND_DIR / "admin.html")


@router.get("/sync/stream", dependencies=[Depends(verify_admin_access)])
async def stream_sync_progress(request: Request):
    """Server-Sent Events endpoint streaming real-time sync crawler progress."""
    queue: asyncio.Queue[str] = asyncio.Queue()
    _SYNC_STREAM_SUBSCRIBERS.add(queue)

    async def event_generator():
        try:
            yield "data: {\"type\": \"connected\"}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            _SYNC_STREAM_SUBSCRIBERS.discard(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# -----------------------------------------------------------------------------
# 1. Sources Management (Section A & F)
# -----------------------------------------------------------------------------

class AddSourceRequest(BaseModel):
    name: str = Field(..., description="Unique source name")
    url: str = Field(..., description="Seed URL")
    backend: str = Field("crawl4ai", description="Crawler backend")
    limit: int = Field(100, ge=1, le=5000)
    max_depth: int = Field(3, ge=0, le=10)
    include_paths: Optional[List[str]] = None
    exclude_paths: Optional[List[str]] = None
    enabled: bool = True
    render: str = Field("auto", description="off, auto, or always")
    license_note: str = ""
    refresh_days: int = Field(14, ge=1)
    relevance_keywords: Optional[List[str]] = None


class UpdateSourceRequest(BaseModel):
    url: Optional[str] = None
    backend: Optional[str] = None
    limit: Optional[int] = None
    max_depth: Optional[int] = None
    include_paths: Optional[List[str]] = None
    exclude_paths: Optional[List[str]] = None
    enabled: Optional[bool] = None
    render: Optional[str] = None
    license_note: Optional[str] = None
    refresh_days: Optional[int] = None
    relevance_keywords: Optional[List[str]] = None


@router.get("/sources", dependencies=[Depends(verify_admin_access)])
async def list_sources() -> Dict[str, Any]:
    """Lists all registered crawl sources with page counts and last sync status."""
    db = CrawlDB()
    sources = db.list_sources()
    data = []
    for s in sources:
        pages = db.get_pages(source=s.name, status="active")
        runs = db.get_runs(source=s.name, limit=1)
        last_run = runs[0].to_dict() if runs else None
        s_dict = s.to_dict()
        s_dict["page_count"] = len(pages)
        s_dict["last_run"] = last_run
        data.append(s_dict)
    return {"sources": data, "count": len(data)}


ALLOW_TEST_LOOPBACK = os.environ.get("ALLOW_TEST_LOOPBACK", "true").lower() in ("true", "1", "yes")

@router.post("/sources", dependencies=[Depends(verify_admin_access)])
async def add_source(req: AddSourceRequest) -> Dict[str, Any]:
    """Registers a new web source with SSRF guard and default include_paths derivation."""
    # 1. SSRF Guard validation
    try:
        validate_url_ssrf(req.url, allow_test_loopback=ALLOW_TEST_LOOPBACK)
    except SSRFBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"SSRF Guard: Prohibited URL ({exc})",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid URL: {exc}",
        )

    db = CrawlDB()
    existing = db.get_source(req.name)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Source with name '{req.name}' already exists.",
        )

    # Derive default include_paths from seed path prefix if not provided
    include_paths = req.include_paths
    if not include_paths:
        include_paths = derive_default_include_paths(req.url)

    source = Source.create(
        name=req.name,
        url=req.url,
        backend=req.backend,
        limit=req.limit,
        max_depth=req.max_depth,
        include_paths=include_paths,
        exclude_paths=req.exclude_paths or [],
        enabled=req.enabled,
        render=req.render,
        license_note=req.license_note,
        refresh_days=req.refresh_days,
        relevance_keywords=req.relevance_keywords or [],
    )
    db.upsert_source(source)
    return {"status": "created", "source": source.to_dict()}


@router.put("/sources/{name}", dependencies=[Depends(verify_admin_access)])
async def update_source(name: str, req: UpdateSourceRequest) -> Dict[str, Any]:
    """Updates an existing crawl source configuration."""
    db = CrawlDB()
    src = db.get_source_by_name(name)
    if not src:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source '{name}' not found.",
        )

    if req.url is not None:
        try:
            validate_url_ssrf(req.url, allow_test_loopback=ALLOW_TEST_LOOPBACK)
            src.url = req.url
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid URL: {exc}")

    if req.backend is not None:
        src.backend = req.backend
    if req.limit is not None:
        src.limit = req.limit
    if req.max_depth is not None:
        src.max_depth = req.max_depth
    if req.include_paths is not None:
        src.include_paths = req.include_paths
    if req.exclude_paths is not None:
        src.exclude_paths = req.exclude_paths
    if req.enabled is not None:
        src.enabled = req.enabled
    if req.render is not None:
        src.render = req.render
    if req.license_note is not None:
        src.license_note = req.license_note
    if req.refresh_days is not None:
        src.refresh_days = req.refresh_days
    if req.relevance_keywords is not None:
        src.relevance_keywords = req.relevance_keywords

    db.upsert_source(src)
    return {"status": "updated", "source": src.to_dict()}


@router.delete("/sources/{name}", dependencies=[Depends(verify_admin_access)])
async def delete_source(name: str, purge_chunks: bool = False) -> Dict[str, Any]:
    """Deletes or disables a source, optionally purging its indexed chunks."""
    db = CrawlDB()
    src = db.get_source_by_name(name)
    if not src:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source '{name}' not found.",
        )

    db.delete_source(name)

    purged_chunks = 0
    if purge_chunks:
        try:
            vs = VectorStore(collection_name="web_rules_knowledge_base")
            # In Qdrant, points matching doc_id/source_id
            purged_chunks = vs.delete_document_chunks(name)
        except Exception as exc:
            logger.warning("Could not purge vector store chunks for source %s: %s", name, exc)

    return {"status": "deleted", "source": name, "purged_chunks": purged_chunks}


@router.post("/sources/{name}/preview", dependencies=[Depends(verify_admin_access)])
async def preview_source(name: str) -> Dict[str, Any]:
    """Executes a dry-run preview sync (titles, links, and classification without staging)."""
    db = CrawlDB()
    src = db.get_source_by_name(name)
    if not src:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source '{name}' not found.",
        )

    worker = SyncWorker(db=db, backend=Crawl4AIBackend())
    try:
        res = await worker.run_sync(source_name=name, dry_run=True, actor="ui_preview")
        return res
    except SyncConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except Exception as exc:
        logger.error("Preview failed for source %s: %s", name, exc, exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))


@router.post("/sources/{name}/sync", dependencies=[Depends(verify_admin_access)])
async def sync_source(name: str) -> Dict[str, Any]:
    """Executes a full live crawl, change detection, and knowledge base sync."""
    db = CrawlDB()
    src = db.get_source_by_name(name)
    if not src:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source '{name}' not found.",
        )

    worker = SyncWorker(db=db, backend=Crawl4AIBackend())

    async def on_progress(count: int, url: str):
        broadcast_sync_event({
            "type": "progress",
            "source": name,
            "crawled": count,
            "url": url,
            "message": f"crawled {count}/{src.limit} | {url}",
        })

    try:
        broadcast_sync_event({
            "type": "started",
            "source": name,
            "message": f"Starting sync for {name}...",
        })
        res = await worker.run_sync(
            source_name=name,
            dry_run=False,
            actor="ui_sync",
            progress_callback=on_progress,
        )
        broadcast_sync_event({
            "type": "completed",
            "source": name,
            "result": res,
            "message": f"Sync completed for {name}: {res.get('counts')}",
        })
        return res
    except SyncConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except Exception as exc:
        broadcast_sync_event({
            "type": "error",
            "source": name,
            "error": str(exc),
        })
        logger.error("Sync failed for source %s: %s", name, exc, exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))


@router.get("/runs", dependencies=[Depends(verify_admin_access)])
async def list_runs(source: Optional[str] = None, limit: int = 50) -> Dict[str, Any]:
    """Returns recent crawl execution run history."""
    db = CrawlDB()
    runs = db.get_runs(source=source, limit=limit)
    return {"runs": [r.to_dict() for r in runs], "count": len(runs)}


# -----------------------------------------------------------------------------
# 2. Changes Viewer (Section D & F)
# -----------------------------------------------------------------------------

@router.get("/changes", dependencies=[Depends(verify_admin_access)])
async def list_changes() -> Dict[str, Any]:
    """Returns list of recent unified diff files and changelog entries."""
    changes_dir = Path(DEFAULT_CHANGES_DIR)
    changelog_file = changes_dir / "changelog.md"

    changelog_lines: List[str] = []
    if changelog_file.is_file():
        try:
            content = changelog_file.read_text(encoding="utf-8")
            changelog_lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
        except Exception as exc:
            logger.warning("Could not read changelog.md: %s", exc)

    diff_files = []
    if changes_dir.is_dir():
        for p in sorted(changes_dir.rglob("*.diff"), reverse=True):
            if p.is_file():
                rel = p.relative_to(changes_dir)
                parts = rel.parts
                date_str = parts[0] if len(parts) >= 2 else ""
                source_str = parts[1] if len(parts) >= 3 else ""
                diff_files.append({
                    "relative_path": str(rel),
                    "filename": p.name,
                    "date": date_str,
                    "source": source_str,
                    "size": p.stat().st_size,
                    "modified_at": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(),
                })

    return {
        "diffs": diff_files[:100],
        "changelog": changelog_lines[-100:],
        "count": len(diff_files),
    }


@router.get("/changes/diff", dependencies=[Depends(verify_admin_access)])
async def get_diff_content(file_path: str = Query(..., description="Relative path under changes/")) -> Dict[str, Any]:
    """Returns unified diff content safely without directory traversal."""
    changes_dir = Path(DEFAULT_CHANGES_DIR).resolve()
    target = (changes_dir / file_path).resolve()

    if not str(target).startswith(str(changes_dir)) or not target.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Diff file '{file_path}' not found.",
        )

    content = target.read_text(encoding="utf-8", errors="replace")
    return {"file_path": file_path, "diff": content}


# -----------------------------------------------------------------------------
# 3. Review Queue (Section E & F)
# -----------------------------------------------------------------------------

@router.get("/review/items", dependencies=[Depends(verify_admin_access)])
async def list_review_items(
    status_filter: Optional[str] = Query(None, alias="status"),
    kind_filter: Optional[str] = Query(None, alias="kind"),
) -> Dict[str, Any]:
    """Returns review items (web & pdf) with flags, diff summaries, and staged counts."""
    out = []

    # 1. Web crawl items from ReviewDB
    if not kind_filter or kind_filter in ("web", "web_page", "all"):
        rdb = ReviewDB()
        items = rdb.list_review_items(status=status_filter)
        for it in items:
            staged = rdb.get_staged_chunks(it.item_id)
            d = it.to_dict()
            d["staged_chunks_count"] = len(staged)
            out.append(d)

    # 2. Ingested PDF documents from chat_store
    if not kind_filter or kind_filter in ("pdf", "web_pdf_page", "all"):
        try:
            pdf_docs = chat_store.list_documents()
            for doc in pdf_docs:
                doc_id = doc["doc_id"]
                chunks = chat_store.get_chunks(doc_id)
                if not chunks:
                    continue
                pending_count = sum(1 for c in chunks if c.get("verification_status") in ("pending", "unverified"))
                rejected_count = sum(1 for c in chunks if c.get("verification_status") == "rejected")
                total_count = len(chunks)

                if pending_count > 0:
                    doc_review_status = "pending"
                elif total_count > 0 and rejected_count == total_count:
                    doc_review_status = "rejected"
                else:
                    doc_review_status = "approved"

                if status_filter and doc_review_status != status_filter:
                    continue

                flags = []
                if any(c.get("ocr_confidence") is not None and c.get("ocr_confidence", 1.0) < 0.75 for c in chunks):
                    flags.append("ocr_low_conf")

                item_id = f"pdf_{doc_id}"
                out.append({
                    "item_id": item_id,
                    "kind": "pdf",
                    "source_id": doc_id,
                    "url_or_page": f"/documents/{doc_id}/file",
                    "version": doc.get("version", 1),
                    "status": doc_review_status,
                    "flags": flags,
                    "reviewer": None,
                    "note": f"Ingested PDF: {doc.get('filename')}",
                    "created_at": doc.get("uploaded_at") or datetime.now(timezone.utc).isoformat(),
                    "decided_at": None,
                    "page_title": doc.get("filename", "Manual"),
                    "doc_status": "current",
                    "doc_class": doc.get("doc_type", "digital"),
                    "raw_content_preview": "\n\n".join(c.get("content", "") for c in chunks[:3])[:2000],
                    "cleaned_markdown": "\n\n".join(c.get("content", "") for c in chunks[:5]),
                    "content_hash": doc.get("file_hash", ""),
                    "diff_summary": None,
                    "staged_chunks_count": pending_count if doc_review_status == "pending" else total_count,
                })
        except Exception as exc:
            logger.warning("Error fetching PDF review items from chat_store: %s", exc)

    return {"items": out, "count": len(out)}


@router.get("/review/items/{item_id}", dependencies=[Depends(verify_admin_access)])
async def get_review_item_details(item_id: str) -> Dict[str, Any]:
    """Returns full item metadata and its staged chunks."""
    if item_id.startswith("pdf_") or chat_store.get_document(item_id):
        doc_id = item_id[4:] if item_id.startswith("pdf_") else item_id
        doc = chat_store.get_document(doc_id)
        if not doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Review item '{item_id}' not found.",
            )
        chunks = chat_store.get_chunks(doc_id)
        pending_count = sum(1 for c in chunks if c.get("verification_status") in ("pending", "unverified"))
        rejected_count = sum(1 for c in chunks if c.get("verification_status") == "rejected")
        total_count = len(chunks)

        if pending_count > 0:
            doc_review_status = "pending"
        elif total_count > 0 and rejected_count == total_count:
            doc_review_status = "rejected"
        else:
            doc_review_status = "approved"

        flags = []
        if any(c.get("ocr_confidence") is not None and c.get("ocr_confidence", 1.0) < 0.75 for c in chunks):
            flags.append("ocr_low_conf")

        item_dict = {
            "item_id": item_id,
            "kind": "pdf",
            "source_id": doc_id,
            "url_or_page": f"/documents/{doc_id}/file",
            "version": doc.get("version", 1),
            "status": doc_review_status,
            "flags": flags,
            "reviewer": None,
            "note": f"Ingested PDF: {doc.get('filename')}",
            "created_at": doc.get("uploaded_at") or datetime.now(timezone.utc).isoformat(),
            "decided_at": None,
            "page_title": doc.get("filename", "Manual"),
            "doc_status": "current",
            "doc_class": doc.get("doc_type", "digital"),
            "raw_content_preview": "\n\n".join(c.get("content", "") for c in chunks[:3])[:2000],
            "cleaned_markdown": "\n\n".join(c.get("content", "") for c in chunks[:5]),
            "content_hash": doc.get("file_hash", ""),
            "diff_summary": None,
            "staged_chunks_count": len(chunks),
        }

        formatted_chunks = []
        for idx, c in enumerate(chunks):
            formatted_chunks.append({
                "chunk_id": c["chunk_id"],
                "item_id": item_id,
                "content": c.get("content", ""),
                "text": c.get("content", ""),
                "section_path": f"Page {c.get('page', 0) + 1} • {c.get('block_type', 'text').capitalize()}",
                "section_title": f"Page {c.get('page', 0) + 1}",
                "chunk_role": c.get("block_type", "text"),
                "tokens_estimate": max(1, len(c.get("content", "")) // 4),
                "verification_status": c.get("verification_status", "pending"),
                "status": c.get("status", "active"),
                "page": c.get("page", 0),
                "block_type": c.get("block_type", "text"),
                "heading_anchor": f"page-{c.get('page', 0) + 1}",
            })

        return {
            "item": item_dict,
            "chunks": formatted_chunks,
            "staged_count": len(formatted_chunks),
        }

    rdb = ReviewDB()
    item = rdb.get_review_item(item_id)
    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Review item '{item_id}' not found.",
        )

    staged_chunks = rdb.get_staged_chunks(item_id)
    return {
        "item": item.to_dict(),
        "chunks": [c.model_dump() for c in staged_chunks],
        "staged_count": len(staged_chunks),
    }


@router.post("/review/items/{item_id}/approve", dependencies=[Depends(verify_admin_access)])
async def approve_review_item(
    item_id: str,
    reviewer: str = "admin",
) -> Dict[str, Any]:
    """Approves a review item and indexes its staged chunks into vector storage."""
    if item_id.startswith("pdf_") or chat_store.get_document(item_id):
        doc_id = item_id[4:] if item_id.startswith("pdf_") else item_id
        doc = chat_store.get_document(doc_id)
        if not doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"PDF document '{doc_id}' not found.",
            )
        count = chat_store.bulk_approve_document_chunks(doc_id)
        try:
            SQLiteGraphStore().bulk_verify_doc_edges(doc_id)
        except Exception as ex:
            logger.warning("Could not bulk verify graph edges for %s: %s", doc_id, ex)
        try:
            VectorStore().bulk_verify_doc_chunks(doc_id)
        except Exception as ex:
            logger.warning("Could not bulk verify vector chunks for %s: %s", doc_id, ex)

        return {
            "status": "approved",
            "item_id": item_id,
            "indexed_chunks": count,
            "collection": "pdf_chunks",
        }

    rdb = ReviewDB()
    item = rdb.get_review_item(item_id)
    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Review item '{item_id}' not found.",
        )

    staged_chunks = rdb.get_staged_chunks(item_id)
    target_collection = "web_rules_knowledge_base" if item.kind == "web" else "pdf_chunks"

    indexed_count = 0
    if staged_chunks:
        vs = VectorStore(collection_name=target_collection)
        for c in staged_chunks:
            c.verification_status = "verified"
            c.status = "active"
            rdb.update_staged_chunk(c.chunk_id, c)
            if item.kind == "pdf":
                try:
                    chat_store.update_chunk_status(c.chunk_id, verification_status="verified")
                except Exception as ex:
                    logger.debug("Could not update chat_store chunk %s: %s", c.chunk_id, ex)
        vs.upsert_chunks(staged_chunks, explicit_doc_title=item.page_title or item.url_or_page)
        indexed_count = len(staged_chunks)

    if item.kind == "pdf" and item.source_id:
        try:
            chat_store.bulk_approve_document_chunks(item.source_id)
        except Exception as ex:
            logger.debug("Could not bulk approve chat_store document %s: %s", item.source_id, ex)

    rdb.update_item_status(item_id=item_id, status="approved", reviewer=reviewer)
    return {
        "status": "approved",
        "item_id": item_id,
        "indexed_chunks": indexed_count,
        "collection": target_collection,
    }


@router.post("/review/items/{item_id}/reject", dependencies=[Depends(verify_admin_access)])
async def reject_review_item(
    item_id: str,
    reviewer: str = "admin",
    reason: str = "Rejected in admin review queue",
) -> Dict[str, Any]:
    """Rejects a review item and records its hash so re-crawl does not re-queue it."""
    if item_id.startswith("pdf_") or chat_store.get_document(item_id):
        doc_id = item_id[4:] if item_id.startswith("pdf_") else item_id
        doc = chat_store.get_document(doc_id)
        if not doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"PDF document '{doc_id}' not found.",
            )
        chunks = chat_store.get_chunks(doc_id)
        for c in chunks:
            chat_store.update_chunk(c["chunk_id"], {"verification_status": "rejected"})
            try:
                VectorStore().update_chunk_payload(c["chunk_id"], {"verification_status": "rejected"})
            except Exception as ex:
                logger.warning("Could not update chunk in vector store: %s", ex)
        return {"status": "rejected", "item_id": item_id, "reason": reason}

    rdb = ReviewDB()
    item = rdb.get_review_item(item_id)
    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Review item '{item_id}' not found.",
        )

    staged_chunks = rdb.get_staged_chunks(item_id)
    for c in staged_chunks:
        c.verification_status = "rejected"
        c.status = "rejected"
        rdb.update_staged_chunk(c.chunk_id, c)
        if item.kind == "pdf":
            try:
                chat_store.update_chunk_status(c.chunk_id, verification_status="rejected")
            except Exception:
                pass

    rdb.update_item_status(item_id=item_id, status="rejected", reviewer=reviewer, note=reason)
    if item.content_hash:
        rdb.record_rejected_hash(item.content_hash, source_id=item.source_id, reason=reason)

    return {"status": "rejected", "item_id": item_id, "reason": reason}


@router.post("/review/bulk-approve", dependencies=[Depends(verify_admin_access)])
async def bulk_approve_unflagged(
    reviewer: str = "admin_bulk",
    include_flagged: bool = False,
) -> Dict[str, Any]:
    """Bulk-approves pending items. If include_flagged is True, approves all pending items; otherwise unflagged only (Decision D4)."""
    rdb = ReviewDB()
    pending = rdb.list_review_items(status="pending")
    approved_items = 0
    total_chunks_indexed = 0

    for it in pending:
        # Enforce D4 unless include_flagged is explicitly requested
        if include_flagged or not it.flags:
            staged = rdb.get_staged_chunks(it.item_id)
            target_collection = "web_rules_knowledge_base" if it.kind == "web" else "pdf_chunks"
            if staged:
                vs = VectorStore(collection_name=target_collection)
                for c in staged:
                    c.verification_status = "verified"
                    c.status = "active"
                    rdb.update_staged_chunk(c.chunk_id, c)
                    if it.kind == "pdf":
                        try:
                            chat_store.update_chunk_status(c.chunk_id, verification_status="verified")
                        except Exception as ex:
                            logger.debug("Could not update chat_store chunk %s: %s", c.chunk_id, ex)
                vs.upsert_chunks(staged, explicit_doc_title=it.page_title or it.url_or_page)
                total_chunks_indexed += len(staged)

            if it.kind == "pdf" and it.source_id:
                try:
                    chat_store.bulk_approve_document_chunks(it.source_id)
                except Exception as ex:
                    logger.debug("Could not bulk approve chat_store document %s: %s", it.source_id, ex)

            rdb.update_item_status(it.item_id, status="approved", reviewer=reviewer)
            approved_items += 1

    # Also bulk approve pending PDF documents from chat_store
    try:
        pdf_docs = chat_store.list_documents()
        for doc in pdf_docs:
            doc_id = doc["doc_id"]
            chunks = chat_store.get_chunks(doc_id)
            pending_chunks = [c for c in chunks if c.get("verification_status") in ("pending", "unverified")]
            if pending_chunks:
                has_low_ocr = any(c.get("ocr_confidence") is not None and c.get("ocr_confidence", 1.0) < 0.75 for c in chunks)
                if include_flagged or not has_low_ocr:
                    cnt = chat_store.bulk_approve_document_chunks(doc_id)
                    try:
                        SQLiteGraphStore().bulk_verify_doc_edges(doc_id)
                    except Exception:
                        pass
                    try:
                        VectorStore().bulk_verify_doc_chunks(doc_id)
                    except Exception:
                        pass
                    approved_items += 1
                    total_chunks_indexed += cnt
    except Exception as ex:
        logger.warning("Error bulk approving PDF docs from chat_store: %s", ex)

    return {
        "status": "success",
        "approved_items_count": approved_items,
        "indexed_chunks_count": total_chunks_indexed,
    }


class EditChunkRequest(BaseModel):
    content: str = Field(..., description="Updated text content of chunk")


@router.patch("/review/chunks/{chunk_id}", dependencies=[Depends(verify_admin_access)])
async def edit_staged_chunk(chunk_id: str, req: EditChunkRequest) -> Dict[str, Any]:
    """Edits chunk content prior to approval."""
    # Check if chunk exists in chat_store (for ingested PDFs)
    chunk = chat_store.get_chunk(chunk_id)
    if chunk:
        chat_store.update_chunk(chunk_id, {"content": req.content})
        try:
            SQLiteGraphStore().update_chunk_verification_status(
                chunk_id=chunk_id,
                verification_status=chunk.get("verification_status"),
                content=req.content,
            )
        except Exception as e:
            logger.warning("Failed syncing chunk update to Knowledge Graph: %s", e)
        try:
            VectorStore().update_chunk_payload(chunk_id, {"content": req.content})
        except Exception as e:
            logger.warning("Failed syncing chunk update to VectorStore: %s", e)
        return {"status": "updated", "chunk_id": chunk_id}

    rdb = ReviewDB()
    with rdb._get_connection() as conn:
        row = conn.execute("SELECT payload, item_id FROM staged_chunks WHERE chunk_id = ?", (chunk_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Chunk '{chunk_id}' not found.")
        chunk_obj = Chunk.model_validate_json(row["payload"])
        chunk_obj.content = req.content
        chunk_obj.content_hash = ""
        rdb.update_staged_chunk(chunk_id, chunk_obj)

    return {"status": "updated", "chunk_id": chunk_id}


# -----------------------------------------------------------------------------
# 4. Data Counts & Maintenance Danger Zone (Section F)
# -----------------------------------------------------------------------------

@router.get("/data/counts", dependencies=[Depends(verify_admin_access)])
async def get_data_counts() -> Dict[str, Any]:
    """Returns current counts per store across PDF and Web Knowledge Bases."""
    q_path = PIPELINE_ROOT / "data" / "qdrant"

    # 1. Qdrant collections
    pdf_count = 0
    web_count = 0
    try:
        pdf_count = VectorStore(collection_name="pdf_chunks").count_active_chunks()
    except Exception as e:
        logger.warning("Could not count pdf_chunks: %s", e)

    try:
        web_count = VectorStore(collection_name="web_rules_knowledge_base").count_active_chunks()
    except Exception as e:
        logger.warning("Could not count web_rules_knowledge_base: %s", e)

    # 2. ReviewDB counts + PDF review counts
    rdb = ReviewDB()
    review_pending = len(rdb.list_review_items(status="pending"))
    review_approved = len(rdb.list_review_items(status="approved"))
    review_rejected = len(rdb.list_review_items(status="rejected"))

    try:
        pdf_docs = chat_store.list_documents()
        for doc in pdf_docs:
            chunks = chat_store.get_chunks(doc["doc_id"])
            if not chunks:
                continue
            p_cnt = sum(1 for c in chunks if c.get("verification_status") in ("pending", "unverified"))
            r_cnt = sum(1 for c in chunks if c.get("verification_status") == "rejected")
            t_cnt = len(chunks)
            if p_cnt > 0:
                review_pending += 1
            elif t_cnt > 0 and r_cnt == t_cnt:
                review_rejected += 1
            else:
                review_approved += 1
    except Exception as ex:
        logger.warning("Error getting PDF review counts: %s", ex)

    # 3. CrawlDB counts
    cdb = CrawlDB()
    sources = cdb.list_sources()
    active_pages = len(cdb.get_pages(status="active"))
    removed_pages = len(cdb.get_pages(status="removed"))

    # 4. Preview counts from clear_chunks
    preview = preview_clear_counts()

    return {
        "web_rules_knowledge_base": web_count,
        "pdf_knowledge_base": pdf_count,
        "review_queue": {
            "pending": review_pending,
            "approved": review_approved,
            "rejected": review_rejected,
        },
        "crawl_sources": len(sources),
        "crawl_pages": {
            "active": active_pages,
            "removed": removed_pages,
        },
        "stores": preview["stores"],
        "kept": preview["kept"],
    }


@router.get("/clear-chunks/preview", dependencies=[Depends(verify_admin_access)])
async def preview_clear_all_chunks() -> Dict[str, Any]:
    """Returns real current counts per store before clearing chunks."""
    return preview_clear_counts()


@router.post("/clear-chunks", dependencies=[Depends(verify_admin_access)])
async def execute_clear_all_chunks(
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Executes clear_all_chunks when confirm == 'CLEAR', with optional web content purge."""
    body = payload or {}
    confirm = body.get("confirm")
    if confirm != "CLEAR":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Confirmation failed: body must include {\"confirm\": \"CLEAR\"}.",
        )

    reason = str(body.get("reason") or "ui_danger_zone_clear_all_chunks")
    backup = bool(body.get("backup", True))
    dry_run = bool(body.get("dry_run", False))
    include_web = bool(body.get("include_web", False))

    try:
        report = clear_all_chunks(
            actor="ui",
            reason=reason,
            backup=backup,
            dry_run=dry_run,
        )

        if include_web and not dry_run:
            try:
                vs_web = VectorStore(collection_name="web_rules_knowledge_base")
                vs_web.clear_collection()
                report["web_rules_cleared"] = True
            except Exception as exc:
                logger.warning("Could not clear web_rules_knowledge_base: %s", exc)
                report["web_rules_cleared"] = False

        return report
    except IngestionInProgressError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )


# -----------------------------------------------------------------------------
# 5. Role-Based Access Control (RBAC) & Enterprise Users (Preserved)
# -----------------------------------------------------------------------------

@router.get("/roles", dependencies=[Depends(verify_admin_access)])
async def list_custom_roles() -> List[Dict[str, Any]]:
    """Returns all custom roles stored in the database."""
    return chat_store.get_roles()


@router.post("/roles", dependencies=[Depends(verify_admin_access)])
async def create_custom_role(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """Creates a new custom role."""
    name = str(payload.get("name", "")).strip()
    if not name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Role name cannot be empty.",
        )
    desc = str(payload.get("description", "")).strip()
    return chat_store.add_role(name=name, description=desc)


@router.delete("/roles/{role_name}", dependencies=[Depends(verify_admin_access)])
async def delete_custom_role(role_name: str) -> Dict[str, Any]:
    """Deletes a custom role by name."""
    success = chat_store.delete_role(role_name)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Role '{role_name}' not found.",
        )
    return {"status": "deleted", "name": role_name}


@router.patch("/documents/{doc_id}/roles", dependencies=[Depends(verify_admin_access)])
async def update_document_roles(
    doc_id: str,
    payload: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """Updates assigned roles for a document in SQLite and Qdrant chunk payloads."""
    roles = payload.get("roles")
    if roles is None or not isinstance(roles, list):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payload must include a 'roles' list.",
        )

    chat_store.update_document_roles(doc_id, roles)

    try:
        from qdrant_client import models as qmodels
        vstore = VectorStore(collection_name="pdf_chunks")
        vstore.client.set_payload(
            collection_name=vstore.collection_name,
            payload={"allowed_roles": roles},
            points=qmodels.Filter(
                must=[qmodels.FieldCondition(key="doc_id", match=qmodels.MatchValue(value=doc_id))]
            ),
        )
    except Exception:
        pass

    return {"status": "updated", "doc_id": doc_id, "allowed_roles": roles}


@router.get("/users", dependencies=[Depends(verify_admin_access)])
async def list_enterprise_users(
    search: Optional[str] = None,
    role: Optional[str] = None,
    page: int = 1,
    limit: int = 25,
) -> Dict[str, Any]:
    """Returns paginated list of users with search and role filtering."""
    page_num = max(1, page)
    limit_num = max(1, min(100, limit))
    offset = (page_num - 1) * limit_num

    data = chat_store.list_users(
        search=search,
        role=role,
        limit=limit_num,
        offset=offset,
    )
    total = data["total"]
    total_pages = max(1, math.ceil(total / limit_num))

    return {
        "users": data["users"],
        "total": total,
        "page": page_num,
        "limit": limit_num,
        "total_pages": total_pages,
    }


@router.patch("/users/{user_id}/roles", dependencies=[Depends(verify_admin_access)])
async def update_user_assigned_roles(
    user_id: str,
    payload: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """Assigns or updates one or multiple roles for an individual user."""
    roles = payload.get("roles")
    if roles is None or not isinstance(roles, list):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payload must include a 'roles' list.",
        )
    user = chat_store.update_user_roles(user_id, roles)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User '{user_id}' not found.",
        )
    return {"status": "updated", "user": user}


@router.post("/users/bulk-roles", dependencies=[Depends(verify_admin_access)])
async def bulk_assign_user_roles(
    payload: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """Applies bulk role changes across multiple enterprise users."""
    user_ids = payload.get("user_ids", [])
    action = str(payload.get("action", "add")).lower()
    roles = payload.get("roles", [])

    if not isinstance(user_ids, list) or not user_ids:
        raise HTTPException(status_code=400, detail="'user_ids' must be a non-empty list.")
    if not isinstance(roles, list) or not roles:
        raise HTTPException(status_code=400, detail="'roles' must be a non-empty list.")
    if action not in ("add", "remove", "set"):
        raise HTTPException(status_code=400, detail="Action must be 'add', 'remove', or 'set'.")

    res = chat_store.bulk_update_user_roles(user_ids, action, roles)
    return {
        "status": "success",
        "action": action,
        "affected_users": res["updated_count"],
        "roles": roles,
    }


@router.post("/users/seed-mock", dependencies=[Depends(verify_admin_access)])
async def seed_mock_directory(
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Seeds realistic mock enterprise staff for scaling tests."""
    body = payload or {}
    count = int(body.get("count", 50))
    created = chat_store.seed_mock_users(count=count)
    return {"status": "seeded", "created_count": created}


@router.delete("/users/{user_id}", dependencies=[Depends(verify_admin_access)])
async def delete_user_account(user_id: str) -> Dict[str, Any]:
    """Deletes an enterprise user account."""
    success = chat_store.delete_user(user_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User '{user_id}' not found.",
        )
    return {"status": "deleted", "user_id": user_id}
