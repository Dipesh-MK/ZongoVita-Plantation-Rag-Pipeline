"""Graph construction pipeline: build_graph(chunks) -> extract -> resolve -> store.

Features:
- Idempotent on re-run for the same doc_id (deterministic node_id and edge_id).
- Superseded chunks' edges are marked inactive (active=0, verification_status='superseded'), never deleted.
- Chunks with verification_status='rejected' are skipped (and any prior edges deactivated).
- Table chunks (block_type='table') are skipped.
- Wrapped in observability trace_context so all nested LLM extraction calls and build steps
  share a single trace_id in data/logs.db.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Optional, Sequence

from observability import log_data_change, log_step, trace_context
from storage.models import Chunk
from graph.extractor import extract_from_chunk
from graph.resolver import EntityResolver
from graph.store import GraphStore, SQLiteGraphStore


def build_graph(
    chunks: Sequence[Chunk],
    *,
    store: Optional[GraphStore] = None,
    db_path: Optional[Path | str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
) -> dict[str, Any]:
    """Builds or incrementally updates the knowledge graph for the given chunks.

    Args:
        chunks: Sequence of `storage.models.Chunk` objects.
        store: Optional `GraphStore` instance (defaults to `SQLiteGraphStore(db_path)`).
        db_path: Optional SQLite file path override when `store` is not provided.
        model: Optional LLM model override for extraction.
        provider: Optional LLM provider override for extraction.

    Returns:
        Summary dictionary with counts of processed chunks, skipped chunks,
        deactivated edges, and upserted nodes/edges.
    """
    graph_store = store or SQLiteGraphStore(db_path=db_path)
    resolver = EntityResolver(graph_store)

    doc_ids = sorted({c.doc_id for c in chunks if c.doc_id})

    with trace_context(
        component="graph.build",
        step_name="build_graph",
        input_payload={"doc_ids": doc_ids, "chunk_count": len(chunks)},
        log_root_step=True,
    ) as trace_id:
        nodes_before = len(graph_store.list_nodes(active_only=False))
        edges_before = len(graph_store.list_edges(active_only=True))

        active_chunks_by_doc: dict[str, list[str]] = defaultdict(list)
        superseded_chunk_ids: list[str] = []
        rejected_chunk_ids: list[str] = []
        processable_chunks: list[Chunk] = []
        skipped_tables = 0

        for chunk in chunks:
            # Always persist chunk metadata for citation lookup
            graph_store.save_chunk_metadata(
                chunk_id=chunk.chunk_id,
                doc_id=chunk.doc_id,
                page=chunk.page,
                content=chunk.content,
                verification_status=chunk.verification_status,
                status=chunk.status,
            )

            if chunk.verification_status == "rejected":
                rejected_chunk_ids.append(chunk.chunk_id)
                continue

            if chunk.status == "superseded":
                superseded_chunk_ids.append(chunk.chunk_id)
                continue

            active_chunks_by_doc[chunk.doc_id].append(chunk.chunk_id)

            if chunk.block_type == "table":
                skipped_tables += 1
                continue

            if chunk.block_type in ("text", "figure"):
                processable_chunks.append(chunk)

        # Mark explicitly superseded or rejected chunks' edges inactive (never deleted)
        deactivated_count = 0
        if superseded_chunk_ids:
            deactivated_count += graph_store.mark_chunk_edges_inactive(superseded_chunk_ids)
        if rejected_chunk_ids:
            deactivated_count += graph_store.mark_chunk_edges_inactive(rejected_chunk_ids)

        # For each doc_id being built, mark any prior edges from chunks no longer in active set as inactive
        for doc_id in doc_ids:
            active_ids = active_chunks_by_doc.get(doc_id, [])
            if active_ids:
                deactivated_count += graph_store.mark_edges_inactive_for_doc(
                    doc_id, exclude_chunk_ids=active_ids
                )
            else:
                deactivated_count += graph_store.mark_edges_inactive_for_doc(doc_id)

        upserted_node_ids: set[str] = set()
        upserted_edge_ids: set[str] = set()
        extracted_triples_count = 0

        for chunk in processable_chunks:
            triples = extract_from_chunk(chunk, model=model, provider=provider)
            extracted_triples_count += len(triples)

            # Confidence derived from chunk ocr_confidence if available, else 1.0
            edge_confidence = (
                float(chunk.ocr_confidence)
                if chunk.ocr_confidence is not None
                else 1.0
            )

            for triple in triples:
                try:
                    src_node = resolver.resolve(
                        triple["subject"], triple["subject_type"]
                    )
                    dst_node = resolver.resolve(
                        triple["object"], triple["object_type"]
                    )
                except ValueError:
                    continue

                if src_node["node_id"] == dst_node["node_id"]:
                    continue

                edge = graph_store.upsert_edge(
                    src_node_id=src_node["node_id"],
                    relation=triple["relation"],
                    dst_node_id=dst_node["node_id"],
                    chunk_id=chunk.chunk_id,
                    doc_id=chunk.doc_id,
                    page=chunk.page,
                    verification_status=chunk.verification_status,
                    confidence=edge_confidence,
                    active=True,
                )
                upserted_node_ids.add(src_node["node_id"])
                upserted_node_ids.add(dst_node["node_id"])
                upserted_edge_ids.add(edge["edge_id"])

        nodes_after = len(graph_store.list_nodes(active_only=False))
        edges_after = len(graph_store.list_edges(active_only=True))

        if upserted_node_ids:
            log_data_change(
                store="graph_nodes",
                operation="insert",
                count_before=nodes_before,
                count_after=nodes_after,
                affected_count=len(upserted_node_ids),
                affected_ids_sample=sorted(upserted_node_ids)[:20],
                actor="ingestion",
                reason="build_graph",
                component="graph.build",
                trace_id=trace_id,
            )
        if upserted_edge_ids:
            log_data_change(
                store="graph_edges",
                operation="insert",
                count_before=edges_before,
                count_after=edges_after,
                affected_count=len(upserted_edge_ids),
                affected_ids_sample=sorted(upserted_edge_ids)[:20],
                actor="ingestion",
                reason="build_graph",
                component="graph.build",
                trace_id=trace_id,
            )

        summary = {
            "trace_id": trace_id,
            "doc_ids": doc_ids,
            "total_input_chunks": len(chunks),
            "processed_chunks": len(processable_chunks),
            "skipped_rejected_chunks": len(rejected_chunk_ids),
            "superseded_chunks": len(superseded_chunk_ids),
            "skipped_table_chunks": skipped_tables,
            "extracted_triples": extracted_triples_count,
            "upserted_nodes": len(upserted_node_ids),
            "upserted_edges": len(upserted_edge_ids),
            "deactivated_edges": deactivated_count,
        }

        log_step(
            component="graph.build",
            step_name="build_graph_summary",
            input_payload={"doc_ids": doc_ids, "chunk_count": len(chunks)},
            output_payload=summary,
        )

        return summary
