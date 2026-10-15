"""Pipeline indexing entrypoint: assemble_chunks -> refine -> embed -> upsert."""

from __future__ import annotations

from typing import Any, Callable, Optional, Sequence

from ingestion.hierarchy.assembler import assemble_chunks
from ingestion.hierarchy.domain_chunker import process_domain_chunks
from ingestion.hierarchy.retrieval_chunker import refine
from ingestion.hierarchy.section_detector import (
    SectionHeader,
    detect_section_headers,
    merge_section_headers,
)
from maintenance.clear_chunks import ingestion_job_lock
from observability.logger import log_step, trace_context
from retrieval.embedder import Embedder, get_embedder
from retrieval.vector_store import VectorStore
from storage.models import Chunk


def _emit_progress(
    cb: Optional[Callable[..., Any]],
    message: str,
    *,
    stage: str = "indexing",
    current: Optional[int] = None,
    total: Optional[int] = None,
) -> None:
    if cb is None:
        return
    try:
        cb(message, stage=stage, current=current, total=total)
    except TypeError:
        cb(message)


def index_refined_chunks(
    refined_chunks: list[Chunk],
    *,
    doc_title: Optional[str] = None,
    progress_callback: Optional[Callable[..., Any]] = None,
    embedder: Optional[Embedder] = None,
    vector_store: Optional[VectorStore] = None,
    batch_size: int = 16,
) -> list[Chunk]:
    """Embeds refined chunks (using embed_text) and upserts them into Qdrant, emitting progress callbacks."""
    if not refined_chunks:
        return []

    # Ensure all chunks are domain- and machinery-aware
    if any(c.domain_ids is None for c in refined_chunks):
        refined_chunks = process_domain_chunks(refined_chunks)

    emb = embedder or get_embedder()
    store = vector_store or VectorStore()

    texts_to_embed = [
        c.embed_text if c.embed_text else c.content for c in refined_chunks
    ]
    total = len(texts_to_embed)

    def _on_batch(done: int, tot: int) -> None:
        _emit_progress(
            progress_callback,
            f"embedding {done}/{tot}",
            stage="embedding",
            current=done,
            total=tot,
        )

    _emit_progress(
        progress_callback,
        f"embedding 0/{total}",
        stage="embedding",
        current=0,
        total=total,
    )
    vectors = emb.encode_passages(
        texts_to_embed,
        batch_size=batch_size,
        progress_callback=_on_batch,
    )

    for ch, vec in zip(refined_chunks, vectors):
        ch.embedding = vec

    _emit_progress(
        progress_callback,
        f"upserting {total} chunks to vector store",
        stage="upserting",
        current=total,
        total=total,
    )
    store.upsert_chunks(
        refined_chunks,
        embeddings=vectors,
        doc_title=doc_title,
        supersede_existing_for_doc=True,
    )

    # Link matched terms to chunk IDs in Technical Term Memory
    try:
        from domains.term_index import get_shared_term_index

        tindex = get_shared_term_index()
        for ch in refined_chunks:
            if ch.topic_tags:
                counts = {
                    t: ch.content.lower().count(t.lower())
                    for t in ch.topic_tags
                    if t.lower() in ch.content.lower()
                }
                tindex.link_chunk_terms(ch.chunk_id, counts)
    except Exception:
        pass

    return refined_chunks


def index_document(
    pdf_path: str,
    doc_id: str,
    *,
    progress_callback: Optional[Callable[..., Any]] = None,
    embedder: Optional[Embedder] = None,
    vector_store: Optional[VectorStore] = None,
    batch_size: int = 16,
    raw_chunks: Optional[Sequence[Chunk]] = None,
    raw_headers: Optional[Sequence[SectionHeader]] = None,
) -> list[Chunk]:
    """Full pipeline entrypoint: assemble_chunks -> refine -> domain_chunker -> embed -> upsert.

    Emits progress callbacks (e.g. "embedding 120/340") so the web upload SSE
    stream or CLI callers can report live progress.
    """
    with ingestion_job_lock(job_id=f"index_{doc_id}"):
        with trace_context(
            component="retrieval.indexer",
            step_name="index_document",
            input_payload={"pdf_path": pdf_path, "doc_id": doc_id},
            log_root_step=True,
        ):
            headers = (
                list(raw_headers)
                if raw_headers is not None
                else detect_section_headers(pdf_path)
            )
            doc_title, _ = merge_section_headers(headers)

            if raw_chunks is None:
                _emit_progress(
                    progress_callback,
                    "assembling chunks...",
                    stage="assembling",
                )
                assembled = assemble_chunks(pdf_path, doc_id)
            else:
                assembled = list(raw_chunks)

            _emit_progress(
                progress_callback,
                f"refining {len(assembled)} chunks...",
                stage="refining",
            )
            refined = refine(assembled, headers)

            _emit_progress(
                progress_callback,
                f"domain and machinery chunking for {len(refined)} chunks...",
                stage="domain_chunking",
            )
            domain_tagged = process_domain_chunks(refined)

            indexed = index_refined_chunks(
                domain_tagged,
                doc_title=doc_title,
                progress_callback=progress_callback,
                embedder=embedder,
                vector_store=vector_store,
                batch_size=batch_size,
            )

            log_step(
                component="retrieval.indexer",
                step_name="index_document_complete",
                input_payload={"doc_id": doc_id, "pdf_path": pdf_path},
                output_payload={
                    "raw_chunks": len(assembled),
                    "refined_chunks": len(refined),
                    "domain_chunks": len(indexed),
                    "doc_title": doc_title,
                },
            )
            return indexed
