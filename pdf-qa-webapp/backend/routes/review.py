"""Review Queue API: human-in-the-loop chunk verification endpoints.

Exposes endpoints for listing, inspecting, editing, approving, and rejecting
chunks produced by the ingestion pipeline before they are considered trusted.
"""

import logging
import os
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from chat_store import chat_store
from observability import log_step, trace_context
from graph.store import SQLiteGraphStore

logger = logging.getLogger(__name__)

router = APIRouter()


class ChunkUpdateRequest(BaseModel):
    """Payload to update a single chunk during review."""
    verification_status: Optional[str] = Field(
        None,
        description="New status: 'verified', 'rejected', 'pending', or 'unverified'",
    )
    content: Optional[str] = Field(None, description="Edited chunk content")
    block_type: Optional[str] = Field(
        None, description="Re-classified type: 'text', 'table', or 'figure'"
    )


@router.get("/queue")
async def get_review_queue() -> dict[str, Any]:
    """Returns all chunks needing human review, grouped by document."""
    chunks = chat_store.get_review_queue()
    # Group by doc_id for frontend rendering
    docs: dict[str, dict] = {}
    for chunk in chunks:
        did = chunk["doc_id"]
        if did not in docs:
            docs[did] = {
                "doc_id": did,
                "filename": chunk.get("filename", "Unknown"),
                "version": chunk.get("version", 1),
                "chunks": [],
            }
        docs[did]["chunks"].append(chunk)
    return {"documents": list(docs.values()), "total_chunks": len(chunks)}


@router.get("/stats")
async def get_review_stats() -> dict[str, Any]:
    """Returns chunk verification statistics."""
    return chat_store.get_review_stats()


@router.get("/document/{doc_id}")
async def get_document_review_chunks(doc_id: str) -> dict[str, Any]:
    """Returns all chunks for a specific document in review context."""
    doc = chat_store.get_document(doc_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document '{doc_id}' not found.",
        )
    chunks = chat_store.get_chunks(doc_id)
    return {
        "document": doc,
        "chunks": chunks,
        "stats": {
            "pending": sum(1 for c in chunks if c["verification_status"] == "pending"),
            "unverified": sum(1 for c in chunks if c["verification_status"] == "unverified"),
            "verified": sum(1 for c in chunks if c["verification_status"] == "verified"),
            "rejected": sum(1 for c in chunks if c["verification_status"] == "rejected"),
            "total": len(chunks),
        },
    }


@router.get("/chunk/{chunk_id}")
async def get_chunk_details(chunk_id: str) -> dict[str, Any]:
    """Retrieves full chunk details including document metadata."""
    chunk = chat_store.get_chunk(chunk_id)
    if not chunk:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chunk '{chunk_id}' not found.",
        )
    return {"chunk": chunk}


@router.patch("/chunk/{chunk_id}")
async def update_chunk(chunk_id: str, req: ChunkUpdateRequest) -> dict[str, Any]:
    """Updates a single chunk's status, content, or block_type during review."""
    updates = req.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No fields to update. Provide verification_status, content, or block_type.",
        )
    # Validate enum values
    if "verification_status" in updates and updates["verification_status"] not in (
        "pending", "unverified", "verified", "rejected"
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="verification_status must be one of: pending, unverified, verified, rejected",
        )
    if "block_type" in updates and updates["block_type"] not in ("text", "table", "figure"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="block_type must be one of: text, table, figure",
        )
    success = chat_store.update_chunk(chunk_id, updates)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chunk '{chunk_id}' not found.",
        )

    # Sync verification_status and edited content to the Knowledge Graph and Qdrant VectorStore
    graph_edges_updated = 0
    try:
        gstore = SQLiteGraphStore()
        graph_edges_updated = gstore.update_chunk_verification_status(
            chunk_id=chunk_id,
            verification_status=updates.get("verification_status"),
            content=updates.get("content"),
        )
    except Exception as e:
        logger.warning("Failed syncing chunk update to Knowledge Graph: %s", e)

    try:
        from retrieval.vector_store import VectorStore
        VectorStore().update_chunk_payload(chunk_id, updates)
    except Exception as e:
        logger.warning("Failed syncing chunk update to VectorStore: %s", e)

    log_step(
        component="webapp.review",
        step_name="review_update_chunk",
        input_payload={"chunk_id": chunk_id, "updates": updates},
        output_payload={"status": "updated", "graph_edges_updated": graph_edges_updated},
    )

    return {"status": "updated", "chunk_id": chunk_id, "updates": updates}


@router.post("/document/{doc_id}/approve-all")
async def approve_all_document_chunks(doc_id: str) -> dict[str, Any]:
    """Bulk-approves all pending/unverified chunks for a document."""
    doc = chat_store.get_document(doc_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document '{doc_id}' not found.",
        )
    count = chat_store.bulk_approve_document_chunks(doc_id)

    graph_edges_verified = 0
    try:
        gstore = SQLiteGraphStore()
        graph_edges_verified = gstore.bulk_verify_doc_edges(doc_id)
    except Exception as e:
        logger.warning("Failed bulk-verifying edges in Knowledge Graph: %s", e)

    try:
        from retrieval.vector_store import VectorStore
        VectorStore().bulk_verify_doc_chunks(doc_id)
    except Exception as e:
        logger.warning("Failed bulk-verifying chunks in VectorStore: %s", e)

    log_step(
        component="webapp.review",
        step_name="review_approve_all_chunks",
        input_payload={"doc_id": doc_id, "filename": doc.get("filename")},
        output_payload={
            "approved_chunks": count,
            "verified_graph_edges": graph_edges_verified,
        },
    )

    return {
        "status": "approved",
        "doc_id": doc_id,
        "approved_count": count,
        "message": f"Approved {count} chunks for document '{doc.get('filename', doc_id)}'.",
    }


class CreateChunkRequest(BaseModel):
    """Payload to create a missed chunk manually."""
    page: int = Field(default=0, description="Page number (0-indexed)")
    block_type: str = Field(default="text", description="'text', 'table', or 'figure'")
    content: str = Field(..., description="Chunk content")
    bbox: list[float] = Field(default=[0.0, 0.0, 0.0, 0.0])
    verification_status: str = Field(default="verified")


@router.post("/document/{doc_id}/chunk")
async def create_document_chunk(doc_id: str, req: CreateChunkRequest) -> dict[str, Any]:
    """Manually creates a new chunk for a document (e.g. for missed sections)."""
    doc = chat_store.get_document(doc_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document '{doc_id}' not found.",
        )
    if req.block_type not in ("text", "table", "figure"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="block_type must be one of: text, table, figure",
        )
    chunk = chat_store.create_chunk(
        doc_id=doc_id,
        content=req.content,
        block_type=req.block_type,
        page=req.page,
        bbox=req.bbox,
        verification_status=req.verification_status,
    )
    log_step(
        component="webapp.review",
        step_name="review_create_chunk",
        input_payload={"doc_id": doc_id, "page": req.page, "block_type": req.block_type},
        output_payload={"chunk_id": chunk["chunk_id"]},
    )
    return {"status": "created", "chunk": chunk}


@router.get("/chunk/{chunk_id}/image")
async def get_chunk_image(chunk_id: str):
    """Serves the cropped region image for a figure chunk."""
    with chat_store._get_connection() as conn:
        row = conn.execute(
            "SELECT image_path, block_type FROM chunks WHERE chunk_id = ?",
            (chunk_id,),
        ).fetchone()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chunk '{chunk_id}' not found.",
        )
    image_path = row["image_path"]
    if not image_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No image path specified for chunk '{chunk_id}'.",
        )
    resolved_path = None
    candidate_paths = [
        Path(image_path),
        Path(__file__).resolve().parents[2] / image_path,
        Path(__file__).resolve().parents[1] / image_path,
    ]
    for p in candidate_paths:
        if p.is_file():
            resolved_path = p
            break
    if not resolved_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No image file found on disk for chunk '{chunk_id}'.",
        )
    return FileResponse(
        path=str(resolved_path),
        media_type="image/png",
        content_disposition_type="inline",
    )


# -----------------------------------------------------------------------------
# Stage 3 Web Ingestion Review Queue Endpoints
# -----------------------------------------------------------------------------
class EditChunkTextRequest(BaseModel):
    new_content: str = Field(..., description="Edited chunk content")


class OverrideDocStatusRequest(BaseModel):
    doc_status: str = Field(..., description="Overridden doc_status (current, draft, etc.)")


class OverrideDomainsRequest(BaseModel):
    domain_ids: list[str] = Field(..., description="Overridden domain tags")


class BulkApproveRequest(BaseModel):
    confirm_count: int = Field(..., description="Explicit confirmation of zero-risk items count")


@router.get("/items")
async def list_review_items(
    status: Optional[str] = None,
    source_id: Optional[str] = None,
    flag: Optional[str] = None,
) -> dict[str, Any]:
    """Lists web review items with risk flags."""
    from review.service import ReviewService
    svc = ReviewService()
    items = svc.list_items(status=status, source_id=source_id, flag=flag)
    return {
        "items": [it.model_dump() for it in items],
        "count": len(items),
    }


@router.get("/items/{item_id}")
async def get_review_item_detail(item_id: str) -> dict[str, Any]:
    """Retrieves full item detail including cleaned markdown, raw preview, and staged chunks."""
    from review.service import ReviewService
    svc = ReviewService()
    detail = svc.get_item_detail(item_id)
    if not detail:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Review item '{item_id}' not found.",
        )
    return detail


@router.post("/items/{item_id}/approve")
async def approve_review_item(item_id: str) -> dict[str, Any]:
    """Approves a review item, verified its chunks, and indexes them into VectorStore."""
    from review.service import ReviewService
    svc = ReviewService()
    ok = svc.approve_item(item_id, reviewer="local")
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Review item '{item_id}' not found.",
        )
    return {"status": "approved", "item_id": item_id}


@router.post("/items/{item_id}/reject")
async def reject_review_item(item_id: str, reason: Optional[str] = None) -> dict[str, Any]:
    """Rejects a review item and records its content hash to prevent re-crawling."""
    from review.service import ReviewService
    svc = ReviewService()
    ok = svc.reject_item(item_id, reviewer="local", reason=reason or "user_rejected")
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Review item '{item_id}' not found.",
        )
    return {"status": "rejected", "item_id": item_id}


@router.patch("/items/{item_id}/chunk/{chunk_id}")
async def edit_review_chunk(item_id: str, chunk_id: str, req: EditChunkTextRequest) -> dict[str, Any]:
    """Edits chunk text in the review queue and logs the change to chunk_edits."""
    from review.service import ReviewService
    svc = ReviewService()
    ok = svc.edit_chunk(item_id, chunk_id, req.new_content, reviewer="local")
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chunk '{chunk_id}' not found in review item '{item_id}'.",
        )
    return {"status": "updated", "chunk_id": chunk_id}


@router.post("/items/{item_id}/chunk/{chunk_id}/reject")
async def reject_single_chunk(item_id: str, chunk_id: str) -> dict[str, Any]:
    """Rejects a single chunk within an item."""
    from review.service import ReviewService
    svc = ReviewService()
    ok = svc.reject_chunk(item_id, chunk_id, reviewer="local")
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Chunk '{chunk_id}' not found in review item '{item_id}'.",
        )
    return {"status": "rejected", "chunk_id": chunk_id}


@router.post("/items/{item_id}/override-status")
async def override_item_status(item_id: str, req: OverrideDocStatusRequest) -> dict[str, Any]:
    """Overrides the doc_status of an item and its staged chunks."""
    from review.service import ReviewService
    svc = ReviewService()
    ok = svc.override_doc_status(item_id, req.doc_status, reviewer="local")
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Review item '{item_id}' not found.",
        )
    return {"status": "overridden", "doc_status": req.doc_status}


@router.post("/items/{item_id}/override-domains")
async def override_item_domains(item_id: str, req: OverrideDomainsRequest) -> dict[str, Any]:
    """Overrides the domain tags of staged chunks."""
    from review.service import ReviewService
    svc = ReviewService()
    ok = svc.override_domain_tags(item_id, req.domain_ids, reviewer="local")
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Review item '{item_id}' not found.",
        )
    return {"status": "overridden", "domain_ids": req.domain_ids}


@router.post("/bulk-approve-zero-risk")
async def bulk_approve_zero_risk(req: BulkApproveRequest) -> dict[str, Any]:
    """Bulk approves ONLY items with zero risk flags behind explicit count confirmation."""
    from review.service import ReviewService
    svc = ReviewService()
    try:
        approved_count = svc.bulk_approve_zero_risk(confirm_count=req.confirm_count, reviewer="local")
        return {"status": "approved", "approved_count": approved_count}
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

