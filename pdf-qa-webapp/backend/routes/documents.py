"""Document ingestion, deduplication, revision handling, and live progress streaming.

This module handles:
1. Document upload and Tier-1 (exact SHA-256) & Tier-2 (fuzzy near-duplicate) checks
2. Human-in-the-loop revision candidate prompt handling (confirm/reject/force-new)
3. Step-by-step layout detection and per-region extraction (text, table, figure VLM)
4. Streaming real-time progress via Server-Sent Events (SSE) or WebSocket so the UI
   shows live granular status ("processing figure 3/8...") rather than a stuck spinner
5. Storing resulting Chunk models in SQLite via chat_store

Imports from ../pdf-qa-pipeline/:
- storage.models -> Document, Chunk
- ingestion.dedup.service -> DedupService, DedupResult
- ingestion.dedup.versioning -> VersioningService
- ingestion.layout.detector -> detect_regions, Region
- ingestion.hierarchy.section_detector -> detect_section_headers, _find_section
- ingestion.hierarchy.chunker -> chunk_text, chunk_table, chunk_figure
- ingestion.extractors.ocr_extractor -> extract_text_region
- ingestion.extractors.table_extractor -> extract_table_region
- ingestion.extractors.figure_extractor -> extract_figure_region
- ingestion.hierarchy.assembler -> assemble_chunks
"""

import asyncio
import json
import logging
import os
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any, AsyncGenerator, Optional

import pymupdf
from fastapi import APIRouter, Body, File, Form, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

# Ensure pipeline root is in sys.path
PIPELINE_ROOT = str(Path(__file__).resolve().parents[3] / "pdf-qa-pipeline")
if PIPELINE_ROOT not in sys.path:
    sys.path.insert(0, PIPELINE_ROOT)

# Imports from ../pdf-qa-pipeline/
from storage.models import Chunk, Document as PipelineDocument
from ingestion.dedup.service import DedupService, DedupResult
from ingestion.dedup.versioning import VersioningService
from ingestion.layout.detector import detect_regions, Region
from ingestion.hierarchy.section_detector import detect_section_headers, _find_section
from ingestion.hierarchy.chunker import chunk_text, chunk_table, chunk_figure
from ingestion.extractors.ocr_extractor import extract_text_region
from ingestion.extractors.table_extractor import extract_table_region
from ingestion.extractors.figure_extractor import extract_figure_region
from ingestion.hierarchy.assembler import assemble_chunks
from maintenance.clear_chunks import (
    clear_all_chunks,
    ingestion_job_lock,
    register_dedup_service,
)
from observability import log_data_change, log_step, trace_context

from chat_store import chat_store

logger = logging.getLogger(__name__)

router = APIRouter()

# Directories for document storage and staging
UPLOAD_DIR = Path(__file__).resolve().parent.parent / "data" / "uploads"
STAGING_DIR = Path(__file__).resolve().parent.parent / "data" / "staging"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
STAGING_DIR.mkdir(parents=True, exist_ok=True)

# Staged files registry for revision candidates: staged_id -> metadata
_staged_revisions: dict[str, dict[str, Any]] = {}

# Global DedupService instance
dedup_service = DedupService()
register_dedup_service(dedup_service)


def _init_dedup_service() -> None:
    """Synchronizes DedupService with existing SQLite documents."""
    try:
        existing_docs = chat_store.list_documents()
        sql_doc_ids = {d["doc_id"] for d in existing_docs}
        # Remove any in-memory entries that were cleared from SQLite (e.g. via CLI clear_chunks)
        for h, did in list(dedup_service.hasher._hashes.items()):
            if did not in sql_doc_ids:
                dedup_service.hasher._hashes.pop(h, None)
        for did in list(dedup_service._docs.keys()):
            if did not in sql_doc_ids:
                dedup_service._docs.pop(did, None)
        for did in list(dedup_service.near_dup._doc_embeddings.keys()):
            if did not in sql_doc_ids:
                dedup_service.near_dup._doc_embeddings.pop(did, None)

        for doc in existing_docs:
            doc_id = doc["doc_id"]
            fhash = doc["file_hash"]
            dedup_service.hasher.register(fhash, doc_id)
            dedup_service._docs[doc_id] = PipelineDocument(
                doc_id=doc_id,
                file_hash=fhash,
                version=doc.get("version", 1),
                status=doc.get("status", "active"),
            )
    except Exception as e:
        logger.warning("Could not sync dedup service from SQLite: %s", e)


# Run sync on module load
_init_dedup_service()


def _extract_text_fast(pdf_path: str | Path) -> str:
    """Extracts fast text layer using PyMuPDF for dedup/near-dup evaluation."""
    doc = pymupdf.open(str(pdf_path))
    return "\n".join(page.get_text() for page in doc)


async def _assemble_chunks_with_progress(
    pdf_path: str, doc_id: str, allowed_roles: list[str] | None = None
) -> AsyncGenerator[dict[str, Any], list[Chunk]]:
    """Yields live progress updates while generating chunks.

    Handles layout detection, section headers, text OCR, tables, and sequential
    VLM figure processing, broadcasting progress like 'processing figure 3/8...'.
    Returns the assembled list of Chunk models.
    """
    with ingestion_job_lock(job_id=f"upload_{doc_id}"):
      with trace_context(
          component="webapp.documents",
          step_name="document_ingestion",
          input_payload={"doc_id": doc_id, "pdf_path": pdf_path},
          log_root_step=True,
      ):
        yield {
            "type": "progress",
            "stage": "sections",
            "percent": 10,
            "message": "Detecting section hierarchy and headers...",
        }
        await asyncio.sleep(0.01)
        headers = detect_section_headers(pdf_path)

        yield {
            "type": "progress",
            "stage": "layout",
            "percent": 25,
            "message": "Analyzing document layout and spatial regions...",
        }
        await asyncio.sleep(0.01)
        regions = detect_regions(pdf_path)

        # Detect if PDF is scanned (any page lacks text layer)
        import pymupdf as _mu
        _doc = _mu.open(pdf_path)
        is_scanned = any(not page.get_text().strip() for page in _doc)
        _doc.close()

        yield {
            "type": "progress",
            "stage": "scan_detection",
            "percent": 30,
            "is_scanned": is_scanned,
            "message": (
                "Scanned copy detected (image/visual pages) — routing through Vision Model & OCR..."
                if is_scanned
                else "Digital PDF detected with native text layer — extracting layout & text regions..."
            ),
        }

        # Count figures to report granular progress during sequential VLM captioning
        figure_regions = [r for r in regions if r.block_type == "figure"]
        total_figures = len(figure_regions)
        processed_figures = 0

        log_step(
            component="webapp.documents",
            step_name="layout_and_scan_detected",
            input_payload={"doc_id": doc_id, "pdf_path": pdf_path},
            output_payload={
                "is_scanned": is_scanned,
                "total_regions": len(regions),
                "total_figures": total_figures,
                "total_headers": len(headers),
            },
        )

        yield {
            "type": "progress",
            "stage": "regions_found",
            "percent": 35,
            "message": f"Found {len(regions)} regions (including {total_figures} figures to caption).",
        }

        all_chunks: list[Chunk] = []

        for idx, region in enumerate(regions):
            section_id = _find_section(region.page, region.bbox, headers)

            if region.block_type == "text":
                result = extract_text_region(pdf_path, region)
                new_chunks = chunk_text(
                    result["content"], doc_id, region.page, region.bbox, section_id
                )
                # Carry over ocr confidence
                for c in new_chunks:
                    c.ocr_confidence = result.get("ocr_confidence")
                    if c.ocr_confidence is not None and c.ocr_confidence < 0.70:
                        c.verification_status = "unverified"
                all_chunks.extend(new_chunks)

            elif region.block_type == "table":
                result = extract_table_region(pdf_path, region)
                all_chunks.extend(
                    chunk_table(result["content"], doc_id, region.page, region.bbox, section_id)
                )

            elif region.block_type == "figure":
                processed_figures += 1
                progress_pct = 40 + int((processed_figures / max(1, total_figures)) * 45)
                yield {
                    "type": "progress",
                    "stage": "figure_vlm",
                    "current": processed_figures,
                    "total": total_figures,
                    "percent": progress_pct,
                    "message": f"processing figure {processed_figures}/{total_figures} via VLM...",
                }
                await asyncio.sleep(0.01)

                # Sequential VLM call for diagram/image description
                try:
                    result = extract_figure_region(pdf_path, region, doc_id)
                    all_chunks.extend(
                        chunk_figure(
                            result["content"],
                            result["image_path"],
                            doc_id,
                            region.page,
                            region.bbox,
                            section_id,
                        )
                    )
                except Exception as e:
                    logger.warning("VLM figure extraction failed for region on page %s: %s", region.page, e)
                    # Fallback empty figure chunk so processing never halts
                    all_chunks.extend(
                        chunk_figure(
                            caption="[Technical diagram - caption unavailable]",
                            image_path="",
                            doc_id=doc_id,
                            page=region.page,
                            bbox=region.bbox,
                            section_id=section_id,
                        )
                    )

        # Set all chunks to pending for human review
        for c in all_chunks:
            if c.verification_status not in ("unverified",):
                c.verification_status = "pending"

        # Refine chunks (header merging, ~350-token merging with sentence overlap, embed_text)
        from ingestion.hierarchy.retrieval_chunker import refine
        from ingestion.hierarchy.section_detector import merge_section_headers
        from retrieval.embedder import get_embedder
        from retrieval.vector_store import VectorStore

        doc_title, _ = merge_section_headers(headers)
        refined_chunks = refine(all_chunks, headers)

        total_to_embed = len(refined_chunks)
        if total_to_embed > 0:
            embedder = get_embedder()
            texts_to_embed = [
                c.embed_text if c.embed_text else c.content for c in refined_chunks
            ]
            bs = embedder.batch_size
            all_vecs: list[list[float]] = []
            for start_idx in range(0, total_to_embed, bs):
                end_idx = min(start_idx + bs, total_to_embed)
                batch_vecs = await asyncio.to_thread(
                    embedder.encode_passages,
                    texts_to_embed[start_idx:end_idx],
                    batch_size=bs,
                )
                all_vecs.extend(batch_vecs)
                pct = 85 + int((end_idx / max(1, total_to_embed)) * 10)
                yield {
                    "type": "progress",
                    "stage": "embedding",
                    "current": end_idx,
                    "total": total_to_embed,
                    "percent": pct,
                    "message": f"embedding {end_idx}/{total_to_embed}",
                }
                await asyncio.sleep(0.01)

            roles_to_set = list(allowed_roles or ["all"])
            for ch, vec in zip(refined_chunks, all_vecs):
                ch.embedding = vec
                ch.allowed_roles = roles_to_set

            vstore = VectorStore()
            await asyncio.to_thread(
                vstore.upsert_chunks,
                refined_chunks,
                all_vecs,
                doc_title,
                True,
            )

        log_step(
            component="webapp.documents",
            step_name="chunks_assembled",
            input_payload={"doc_id": doc_id},
            output_payload={
                "raw_chunk_count": len(all_chunks),
                "refined_chunk_count": len(refined_chunks),
                "doc_title": doc_title,
                "is_scanned": is_scanned,
            },
        )

        yield {
            "type": "progress",
            "stage": "complete",
            "percent": 98,
            "message": f"Refined & indexed {len(refined_chunks)} chunks. Storing in database...",
        }

        # Yield final refined chunks for caller to persist
        yield {
            "type": "chunks_assembled",
            "chunks": refined_chunks,
            "is_scanned": is_scanned,
        }


class RevisionConfirmRequest(BaseModel):
    """Payload to confirm or reject a detected revision candidate."""
    staged_id: str = Field(..., description="ID of the staged file returned by the 202 response")
    action: str = Field(
        ...,
        description="'supersede' to accept revision, 'force_new' to upload as separate doc, or 'reject' to cancel",
        examples=["supersede", "force_new", "reject"],
    )


@router.post("/upload")
async def upload_document(
    file: UploadFile = File(...),
    stream: bool = Query(
        default=False,
        description="Set to true to stream live ingestion progress as Server-Sent Events (SSE)",
    ),
    roles: Optional[str] = Form(
        default=None,
        description="JSON array or comma-separated list of allowed roles",
    ),
):
    """Uploads a PDF, runs deduplication checks, and handles ingestion.

    Dedup Actions:
    1. Exact Match (reject_exact):
       - Returns HTTP 409 Conflict with message indicating existing doc_id.
    2. Fuzzy Near-Duplicate (revision_candidate):
       - Returns HTTP 202 Accepted with matched doc_id, similarity score, and staged_id.
       - Leaves decision to the user via UI confirm/reject prompt.
    3. Genuinely New:
       - If `stream=true`: Streams live SSE events as chunks are extracted
         ("processing figure 3/8..."), finishing with HTTP 200 payload.
       - If `stream=false`: Processes synchronously and returns document metadata + chunk count.
    """
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only PDF files are supported.",
        )

    file_bytes = await file.read()
    temp_save_path = STAGING_DIR / f"temp_{uuid.uuid4().hex[:8]}_{file.filename}"
    temp_save_path.write_bytes(file_bytes)

    # 1. Fast text extraction for dedup
    try:
        extracted_text = _extract_text_fast(temp_save_path)
    except Exception as e:
        temp_save_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unable to read PDF file structure: {str(e)}",
        )

    # 2. Check deduplication service (sync with SQLite first so external CLI clears are respected)
    _init_dedup_service()
    dedup_before = len(dedup_service._docs)
    dedup_res = dedup_service.check(file_bytes, extracted_text)
    if dedup_res.action == "new":
        log_data_change(
            store="dedup_registry",
            operation="insert",
            count_before=dedup_before,
            count_after=len(dedup_service._docs),
            affected_count=1,
            affected_ids_sample=[dedup_res.doc_id],
            actor="ingestion",
            reason="register_new_document",
            component="webapp.documents",
        )

    # Case A: Exact duplicate -> 409 Conflict
    if dedup_res.action == "reject_exact":
        temp_save_path.unlink(missing_ok=True)
        log_step(
            component="webapp.documents",
            step_name="upload_rejected_exact_duplicate",
            input_payload={"filename": file.filename},
            output_payload={"action": "reject_exact", "existing_doc_id": dedup_res.doc_id},
        )
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "status": "rejected",
                "action": "reject_exact",
                "doc_id": dedup_res.doc_id,
                "message": f"Exact duplicate detected. Document already exists with ID: {dedup_res.doc_id}",
            },
        )

    # Case B: Revision candidate -> 202 Accepted (Human Decision Point)
    if dedup_res.action == "revision_candidate":
        staged_id = str(uuid.uuid4())
        # Find exact similarity score
        match = dedup_service.near_dup.find_near_duplicate(extracted_text)
        score = round(float(match[1]), 4) if match else 0.95

        _staged_revisions[staged_id] = {
            "temp_path": str(temp_save_path),
            "filename": file.filename,
            "file_bytes": file_bytes,
            "extracted_text": extracted_text,
            "matched_doc_id": dedup_res.matched_doc_id,
            "target_version": dedup_res.version,
            "similarity_score": score,
        }

        log_step(
            component="webapp.documents",
            step_name="upload_staged_revision_candidate",
            input_payload={"filename": file.filename, "staged_id": staged_id},
            output_payload={
                "matched_doc_id": dedup_res.matched_doc_id,
                "target_version": dedup_res.version,
                "similarity_score": score,
            },
        )

        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={
                "status": "revision_candidate",
                "action": "revision_candidate",
                "staged_id": staged_id,
                "matched_doc_id": dedup_res.matched_doc_id,
                "version": dedup_res.version,
                "similarity_score": score,
                "filename": file.filename,
                "message": (
                    f"Near-duplicate of existing document '{dedup_res.matched_doc_id}' detected "
                    f"with {score:.1%} similarity. Please confirm if this is a new revision or separate document."
                ),
            },
        )

    # Case C: Genuinely New Document -> Proceed with ingestion
    doc_id = dedup_res.doc_id
    final_pdf_path = UPLOAD_DIR / f"{doc_id}_{file.filename}"
    shutil.move(str(temp_save_path), str(final_pdf_path))
    file_hash = dedup_service.hasher.compute(file_bytes)

    # Parse allowed_roles list
    role_list = ["all"]
    if roles:
        try:
            parsed = json.loads(roles)
            role_list = parsed if isinstance(parsed, list) else [str(parsed)]
        except Exception:
            role_list = [r.strip() for r in roles.split(",") if r.strip()]
    if not role_list:
        role_list = ["all"]

    from graph import build_graph

    # If streaming progress requested via SSE
    if stream:
        async def progress_stream() -> AsyncGenerator[str, None]:
            yield f"data: {json.dumps({'type': 'start', 'doc_id': doc_id, 'filename': file.filename, 'roles': role_list})}\n\n"

            chunks: list[Chunk] = []
            is_scanned = False
            async for event in _assemble_chunks_with_progress(str(final_pdf_path), doc_id, allowed_roles=role_list):
                if event.get("type") == "chunks_assembled":
                    chunks = event.get("chunks", [])
                    is_scanned = event.get("is_scanned", False)
                else:
                    yield f"data: {json.dumps(event)}\n\n"

            # Save document and chunks in SQLite
            chat_store.save_document(
                doc_id=doc_id,
                filename=file.filename,
                file_hash=file_hash,
                version=1,
                status="active",
                chunk_count=len(chunks),
                doc_type="scanned" if is_scanned else "digital",
                allowed_roles=role_list,
            )
            chat_store.save_chunks(chunks)

            # Trigger non-blocking knowledge graph build in background
            asyncio.create_task(asyncio.to_thread(build_graph, chunks))

            yield f"data: {json.dumps({'type': 'complete', 'doc_id': doc_id, 'chunks_count': len(chunks), 'roles': role_list, 'is_scanned': is_scanned, 'message': 'Document ingested successfully. Chunks are ready for review.'})}\n\n"

        return StreamingResponse(progress_stream(), media_type="text/event-stream")

    # Non-streaming fallback: runs assembly and returns final result
    chunks: list[Chunk] = []
    is_scanned = False
    async for event in _assemble_chunks_with_progress(str(final_pdf_path), doc_id, allowed_roles=role_list):
        if event.get("type") == "chunks_assembled":
            chunks = event.get("chunks", [])
            is_scanned = event.get("is_scanned", False)

    chat_store.save_document(
        doc_id=doc_id,
        filename=file.filename,
        file_hash=file_hash,
        version=1,
        status="active",
        chunk_count=len(chunks),
        doc_type="scanned" if is_scanned else "digital",
        allowed_roles=role_list,
    )
    chat_store.save_chunks(chunks)

    # Trigger non-blocking knowledge graph build in background
    asyncio.create_task(asyncio.to_thread(build_graph, chunks))

    return {
        "status": "success",
        "action": "new",
        "doc_id": doc_id,
        "filename": file.filename,
        "chunks_count": len(chunks),
        "is_scanned": is_scanned,
        "message": "Document ingested successfully. Chunks are ready for review.",
    }


@router.post("/revision/confirm")
async def confirm_revision(req: RevisionConfirmRequest):
    """Processes user decision on a revision candidate (supersede, force_new, or reject).

    - 'supersede': Marks old document version as superseded, ingests new version with incremented number.
    - 'force_new': Bypasses revision linking and registers as a brand new independent document.
    - 'reject': Discards the staged file and cancels upload.
    """
    staged = _staged_revisions.pop(req.staged_id, None)
    if not staged:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Staged revision session '{req.staged_id}' expired or not found.",
        )

    temp_path = Path(staged["temp_path"])
    filename = staged["filename"]
    file_bytes = staged["file_bytes"]
    matched_doc_id = staged["matched_doc_id"]
    version = staged["target_version"]

    from graph import build_graph

    if req.action == "reject":
        temp_path.unlink(missing_ok=True)
        log_step(
            component="webapp.documents",
            step_name="revision_rejected",
            input_payload={"staged_id": req.staged_id, "filename": filename, "matched_doc_id": matched_doc_id},
            output_payload={"status": "cancelled"},
        )
        return {"status": "cancelled", "message": "Revision upload discarded by user."}

    if req.action == "supersede":
        # Supersede existing doc in SQLite
        doc_id = matched_doc_id
        final_pdf_path = UPLOAD_DIR / f"{doc_id}_v{version}_{filename}"
        shutil.move(str(temp_path), str(final_pdf_path))
        file_hash = dedup_service.hasher.compute(file_bytes)

        # Assemble new chunks
        chunks: list[Chunk] = []
        async for event in _assemble_chunks_with_progress(str(final_pdf_path), doc_id):
            if event.get("type") == "chunks_assembled":
                chunks = event.get("chunks", [])

        # Update old chunks/doc status
        chat_store.save_document(
            doc_id=doc_id,
            filename=filename,
            file_hash=file_hash,
            version=version,
            status="active",
            chunk_count=len(chunks),
        )
        chat_store.save_chunks(chunks)

        asyncio.create_task(asyncio.to_thread(build_graph, chunks))

        log_step(
            component="webapp.documents",
            step_name="revision_superseded",
            input_payload={"doc_id": doc_id, "filename": filename, "version": version},
            output_payload={"chunks_count": len(chunks)},
        )

        return {
            "status": "superseded",
            "doc_id": doc_id,
            "version": version,
            "chunks_count": len(chunks),
            "message": f"Document {doc_id} successfully updated to version {version}.",
        }

    if req.action == "force_new":
        # Force registration as completely new document identity
        new_doc_id = str(uuid.uuid4())
        final_pdf_path = UPLOAD_DIR / f"{new_doc_id}_{filename}"
        shutil.move(str(temp_path), str(final_pdf_path))
        file_hash = dedup_service.hasher.compute(file_bytes)

        chunks: list[Chunk] = []
        async for event in _assemble_chunks_with_progress(str(final_pdf_path), new_doc_id):
            if event.get("type") == "chunks_assembled":
                chunks = event.get("chunks", [])

        chat_store.save_document(
            doc_id=new_doc_id,
            filename=filename,
            file_hash=file_hash,
            version=1,
            status="active",
            chunk_count=len(chunks),
        )
        chat_store.save_chunks(chunks)

        asyncio.create_task(asyncio.to_thread(build_graph, chunks))

        log_step(
            component="webapp.documents",
            step_name="revision_force_new",
            input_payload={"doc_id": new_doc_id, "filename": filename},
            output_payload={"chunks_count": len(chunks)},
        )

        return {
            "status": "success",
            "action": "force_new",
            "doc_id": new_doc_id,
            "chunks_count": len(chunks),
            "message": f"Ingested as new independent document with ID: {new_doc_id}.",
        }

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Unknown action '{req.action}'. Expected 'supersede', 'force_new', or 'reject'.",
    )


@router.get("")
async def list_documents() -> dict[str, Any]:
    """Lists all ingested documents stored in SQLite."""
    docs = chat_store.list_documents()
    return {"documents": docs}


@router.get("/{doc_id}")
async def get_document(doc_id: str) -> dict[str, Any]:
    """Retrieves metadata and chunks for a specific document."""
    doc = chat_store.get_document(doc_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document '{doc_id}' not found.",
        )
    chunks = chat_store.get_chunks(doc_id)
    return {"document": doc, "chunks": chunks}


@router.get("/{doc_id}/chunks")
async def get_document_chunks(doc_id: str) -> dict[str, Any]:
    """Retrieves all chunks for a document, including verification_status."""
    chunks = chat_store.get_chunks(doc_id)
    return {"doc_id": doc_id, "chunks": chunks, "total": len(chunks)}


@router.get("/{doc_id}/file")
async def get_document_file(doc_id: str):
    """Streams the raw PDF file for viewing directly in the browser."""
    doc = chat_store.get_document(doc_id)
    matched_files = list(UPLOAD_DIR.glob(f"{doc_id}_*")) + list(UPLOAD_DIR.glob(f"*{doc_id}*"))
    if not matched_files and doc and doc.get("filename"):
        fn = doc["filename"]
        matched_files = list(UPLOAD_DIR.glob(f"*{fn}*"))
        if not matched_files:
            pipe_upload = Path(__file__).resolve().parents[3] / "pdf-qa-pipeline" / "data" / "uploads"
            if pipe_upload.exists():
                matched_files = list(pipe_upload.glob(f"*{fn}*")) or list(pipe_upload.glob("*.pdf"))
    if not matched_files:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"PDF file for document '{doc_id}' not found on disk.",
        )
    file_path = sorted(matched_files, key=lambda p: p.stat().st_mtime, reverse=True)[0]
    filename = doc["filename"] if doc and "filename" in doc else file_path.name
    log_step(
        component="webapp.documents",
        step_name="view_document_pdf",
        input_payload={"doc_id": doc_id, "filename": filename},
        output_payload={"file_path": str(file_path)},
    )
    return FileResponse(
        path=str(file_path),
        media_type="application/pdf",
        filename=filename,
        content_disposition_type="inline",
    )


@router.patch("/{doc_id}/roles")
async def update_document_roles_endpoint(
    doc_id: str,
    payload: dict[str, Any] = Body(...),
) -> dict[str, Any]:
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
        from retrieval.vector_store import VectorStore
        vstore = VectorStore()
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


@router.delete("/{doc_id}")
async def delete_document(doc_id: str) -> dict[str, Any]:
    """Permanently deletes an individual document from SQLite, VectorStore, Knowledge Graph, and disk."""
    doc = chat_store.get_document(doc_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document '{doc_id}' not found.",
        )
    filename = doc.get("filename", doc_id)

    # 1. Delete from SQLite webapp.db
    chat_store.delete_document(doc_id)

    # 2. Delete from Qdrant VectorStore
    deleted_vectors = 0
    try:
        from qdrant_client import models as qmodels
        from retrieval.vector_store import VectorStore
        vs = VectorStore()
        points, _ = vs.client.scroll(
            collection_name=vs.collection_name,
            scroll_filter=qmodels.Filter(
                must=[qmodels.FieldCondition(key="doc_id", match=qmodels.MatchValue(value=doc_id))]
            ),
            limit=10000,
            with_payload=False,
            with_vectors=False,
        )
        if points:
            vs.client.delete(
                collection_name=vs.collection_name,
                points_selector=qmodels.PointIdsList(points=[p.id for p in points]),
            )
            deleted_vectors = len(points)
    except Exception as e:
        logger.warning("Could not delete vectors for doc %s: %s", doc_id, e)

    # 3. Delete from Knowledge Graph
    deleted_edges = 0
    try:
        from graph.store import SQLiteGraphStore
        gstore = SQLiteGraphStore()
        with gstore._get_connection() as gconn:
            cur_e = gconn.execute("DELETE FROM edges WHERE doc_id = ?", (doc_id,))
            deleted_edges = cur_e.rowcount
            gconn.execute("DELETE FROM chunk_sources WHERE doc_id = ?", (doc_id,))
            gconn.execute("DELETE FROM nodes WHERE node_id NOT IN (SELECT src_node_id FROM edges UNION SELECT dst_node_id FROM edges)")
    except Exception as e:
        logger.warning("Could not delete graph data for doc %s: %s", doc_id, e)

    # 4. Remove physical PDF file from UPLOAD_DIR
    matched_files = list(UPLOAD_DIR.glob(f"{doc_id}_*")) + list(UPLOAD_DIR.glob(f"*{doc_id}*"))
    for f in matched_files:
        try:
            f.unlink()
        except Exception:
            pass

    return {
        "status": "deleted",
        "doc_id": doc_id,
        "filename": filename,
        "deleted_vectors": deleted_vectors,
        "deleted_edges": deleted_edges,
        "message": f"Permanently deleted document '{filename}' and associated chunks, vectors, and graph edges.",
    }


@router.delete("")
@router.post("/clear")
async def clear_all_documents() -> dict[str, Any]:
    """Clears all ingestion-derived stores via the universal maintenance.clear_chunks action."""
    from maintenance.clear_chunks import IngestionInProgressError, clear_all_chunks

    try:
        report = clear_all_chunks(
            actor="ui",
            reason="clear_all_documents_endpoint",
            backup=True,
            dry_run=False,
        )
    except IngestionInProgressError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )

    # Also clean up temporary staging files (never touch UPLOAD_DIR source PDFs)
    for f in STAGING_DIR.glob("*"):
        if f.is_file() and f.name != ".gitkeep":
            try:
                f.unlink()
            except Exception as e:
                logger.warning("Could not delete staging file %s: %s", f, e)

    cb = report.get("counts_before", {})
    return {
        "status": "cleared",
        "cleared_documents": cb.get("documents", 0),
        "deleted_pdf_files": 0,
        "deleted_vectors": cb.get("vector_store", 0),
        "deleted_graph_nodes": cb.get("graph_nodes", 0),
        "deleted_graph_edges": cb.get("graph_edges", 0),
        "deleted_chunks": cb.get("chunks", 0),
        "backup_path": report.get("backup_path"),
        "report": report,
        "message": (
            f"Successfully cleared {cb.get('documents', 0)} document(s), "
            f"{cb.get('chunks', 0)} chunk(s), and erased Knowledge Graph "
            f"({cb.get('graph_nodes', 0)} nodes, {cb.get('graph_edges', 0)} edges). "
            f"Uploaded source PDFs in data/uploads were preserved."
        ),
    }


@router.websocket("/ws/upload")
async def websocket_upload_progress(websocket: WebSocket):
    """WebSocket endpoint for real-time bidirectional ingestion tracking."""
    await websocket.accept()
    try:
        while True:
            data = await websocket.receive_json()
            command = data.get("command")
            if command == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        logger.info("Ingestion websocket client disconnected")
