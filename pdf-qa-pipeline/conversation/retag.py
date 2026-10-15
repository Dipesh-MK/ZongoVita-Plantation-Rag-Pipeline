"""CLI and programmatic utility to re-tag existing chunks with domain and machinery metadata.

Usage:
    python -m conversation.retag [--dry-run (default)] [--reembed] [--apply]

Options:
    --dry-run       Simulate re-tagging without persisting changes (default).
    --apply         Persist re-tagging metadata into Qdrant and TermIndex.
    --reembed       Re-compute embeddings for chunks whose embed_text changed (requires --apply).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional, Sequence

PIPELINE_ROOT = Path(__file__).resolve().parents[1]
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

from domains.taxonomy import DomainTaxonomy, get_shared_taxonomy
from domains.term_index import TermIndex, get_shared_term_index
from ingestion.hierarchy.domain_chunker import process_domain_chunks
from observability.logger import log_data_change, log_step, trace_context
from retrieval.embedder import Embedder, get_embedder
from retrieval.vector_store import VectorStore
from storage.models import Chunk

logger = logging.getLogger("conversation.retag")


def run_retag(
    *,
    dry_run: bool = True,
    reembed: bool = False,
    vector_store: Optional[VectorStore] = None,
    embedder: Optional[Embedder] = None,
    taxonomy: Optional[DomainTaxonomy] = None,
    term_index: Optional[TermIndex] = None,
    actor: str = "cli",
    reason: str = "taxonomy_retag",
) -> dict[str, Any]:
    """Re-tags existing chunks in the vector store and reports domain/machinery statistics."""
    store = vector_store or VectorStore()
    tax = taxonomy or get_shared_taxonomy()
    tindex = term_index or get_shared_term_index()

    with trace_context(
        component="conversation.retag",
        step_name="retag_chunks",
        input_payload={"dry_run": dry_run, "reembed": reembed, "actor": actor},
        log_root_step=True,
    ) as trace_id:
        raw_points = store.scroll_all_active_chunks(with_vectors=True)
        if not raw_points:
            report = {
                "status": "ok",
                "dry_run": dry_run,
                "total_chunks": 0,
                "chunks_per_domain": {},
                "chunks_per_machinery": {},
                "chunks_per_role": {},
                "ambiguity_groups": {},
                "unclassified_count": 0,
                "embed_text_changed_count": 0,
            }
            return report

        # Convert raw points to Chunk models preserving existing IDs
        existing_chunks: list[Chunk] = []
        old_embed_texts: dict[str, str] = {}
        for p in raw_points:
            cid = str(p.get("chunk_id", ""))
            old_embed = str(p.get("embed_text") or "")
            old_embed_texts[cid] = old_embed

            c = Chunk(
                chunk_id=cid,
                doc_id=str(p.get("doc_id", "")),
                page=int(p.get("page", 1)),
                page_end=p.get("page_end"),
                bbox=tuple(p.get("bbox", (0.0, 0.0, 0.0, 0.0))),
                block_type=str(p.get("block_type", "text")),
                parent_section_id=p.get("parent_section_id"),
                section_title=p.get("section_title"),
                verification_status=str(p.get("verification_status", "pending")),
                ocr_confidence=p.get("ocr_confidence"),
                content=str(p.get("content", "")),
                image_path=p.get("image_path"),
                is_ai_generated=bool(p.get("is_ai_generated", False)),
                domain_ids=p.get("domain_ids"),
                machinery=p.get("machinery") or [],
                equipment_class=p.get("equipment_class"),
                chunk_role=p.get("chunk_role"),
                topic_tags=p.get("topic_tags") or [],
                ambiguity_group_id=p.get("ambiguity_group_id"),
                meta_version=p.get("meta_version"),
                embed_text=p.get("embed_text"),
                status=str(p.get("status", "active")),
            )
            existing_chunks.append(c)

        # Process through domain_chunker (rules a-h)
        tagged_chunks = process_domain_chunks(
            existing_chunks,
            taxonomy=tax,
            term_index=tindex,
        )

        # Compute stats
        chunks_per_domain: Counter[str] = Counter()
        chunks_per_machinery: Counter[str] = Counter()
        chunks_per_role: Counter[str] = Counter()
        ambiguity_groups: dict[str, set[str]] = defaultdict(set)
        unclassified_count = 0
        changed_embed_chunks: list[Chunk] = []

        for ch in tagged_chunks:
            # Domain counts
            if not ch.domain_ids or ch.domain_ids == ["unclassified"]:
                unclassified_count += 1
                chunks_per_domain["unclassified"] += 1
            else:
                for d in ch.domain_ids:
                    chunks_per_domain[d] += 1

            # Machinery counts
            if ch.machinery:
                for m in ch.machinery:
                    chunks_per_machinery[m] += 1
            else:
                chunks_per_machinery["(none)"] += 1

            # Role counts
            chunks_per_role[ch.chunk_role or "other"] += 1

            # Ambiguity groups
            if ch.ambiguity_group_id:
                mach_name = ch.machinery[0] if ch.machinery else "unknown"
                ambiguity_groups[ch.ambiguity_group_id].add(mach_name)

            # embed_text change detection
            prev_emb = old_embed_texts.get(ch.chunk_id, "")
            if (ch.embed_text or "") != prev_emb:
                changed_embed_chunks.append(ch)

        # Serializable ambiguity groups representation
        amb_groups_serializable = {
            grp: sorted(list(members))
            for grp, members in sorted(ambiguity_groups.items())
        }

        report = {
            "status": "dry_run" if dry_run else "applied",
            "dry_run": dry_run,
            "reembed": reembed,
            "trace_id": trace_id,
            "total_chunks": len(tagged_chunks),
            "chunks_per_domain": dict(chunks_per_domain.most_common()),
            "chunks_per_machinery": dict(chunks_per_machinery.most_common()),
            "chunks_per_role": dict(chunks_per_role.most_common()),
            "ambiguity_groups": amb_groups_serializable,
            "unclassified_count": unclassified_count,
            "embed_text_changed_count": len(changed_embed_chunks),
        }

        if dry_run:
            log_step(
                component="conversation.retag",
                step_name="retag_dry_run",
                input_payload={"total_chunks": len(tagged_chunks), "reembed": reembed},
                output_payload=report,
                trace_id=trace_id,
            )
            return report

        # APPLY changes
        count_before = store.count_active_chunks()

        newly_created = [c for c in tagged_chunks if c.chunk_id not in old_embed_texts]
        targets_to_embed: list[Chunk] = []
        if reembed:
            targets_to_embed = list(changed_embed_chunks)
            for nc in newly_created:
                if nc not in targets_to_embed:
                    targets_to_embed.append(nc)
        elif newly_created:
            targets_to_embed = newly_created

        if targets_to_embed:
            emb = embedder or get_embedder()
            texts = [c.embed_text if c.embed_text else c.content for c in targets_to_embed]
            new_vectors = emb.encode_passages(texts)
            for c, vec in zip(targets_to_embed, new_vectors):
                c.embedding = vec

            store.upsert_chunks(
                targets_to_embed,
                embeddings=new_vectors,
                supersede_existing_for_doc=False,
                actor=actor,
                reason=reason,
            )

        # For remaining chunks or all tagged chunks, update payload fields
        for ch in tagged_chunks:
            updates = {
                "domain_ids": list(ch.domain_ids) if ch.domain_ids else None,
                "machinery": list(ch.machinery) if ch.machinery else [],
                "equipment_class": ch.equipment_class,
                "chunk_role": ch.chunk_role,
                "topic_tags": list(ch.topic_tags) if ch.topic_tags else [],
                "ambiguity_group_id": ch.ambiguity_group_id,
                "meta_version": ch.meta_version or "v1",
                "embed_text": ch.embed_text,
            }
            store.update_chunk_payload(ch.chunk_id, updates, actor=actor, reason=reason)

            # Link terms into TermIndex
            if ch.topic_tags:
                counts = {
                    t: ch.content.lower().count(t.lower())
                    for t in ch.topic_tags
                    if t.lower() in ch.content.lower()
                }
                tindex.link_chunk_terms(ch.chunk_id, counts)

        count_after = store.count_active_chunks()
        log_data_change(
            store="vector_store",
            operation="retag",
            count_before=count_before,
            count_after=count_after,
            affected_count=len(tagged_chunks),
            affected_ids_sample=[c.chunk_id for c in tagged_chunks[:20]],
            actor=actor,
            reason=reason,
            component="conversation.retag",
            trace_id=trace_id,
        )

        log_step(
            component="conversation.retag",
            step_name="retag_apply_complete",
            input_payload={"actor": actor, "reason": reason, "reembed": reembed},
            output_payload=report,
            trace_id=trace_id,
        )

        return report


def print_report(report: dict[str, Any]) -> None:
    """Pretty prints the retag report to stdout."""
    print("=" * 80)
    mode = "DRY-RUN (Simulated, no changes written)" if report.get("dry_run") else "APPLIED (Persisted to Qdrant & TermIndex)"
    print(f"RE-TAGGING REPORT [{mode}]")
    print("=" * 80)
    print(f"Total chunks processed: {report.get('total_chunks', 0)}")
    print(f"Embed text changed count: {report.get('embed_text_changed_count', 0)}")
    print(f"Unclassified count: {report.get('unclassified_count', 0)}")
    print()

    print("--- CHUNKS PER DOMAIN ---")
    for dom, count in report.get("chunks_per_domain", {}).items():
        print(f"  {dom:<35}: {count}")
    print()

    print("--- CHUNKS PER MACHINERY ---")
    for mach, count in report.get("chunks_per_machinery", {}).items():
        print(f"  {mach:<35}: {count}")
    print()

    print("--- CHUNKS PER ROLE ---")
    for role, count in report.get("chunks_per_role", {}).items():
        print(f"  {role:<35}: {count}")
    print()

    amb_grps = report.get("ambiguity_groups", {})
    print(f"--- AMBIGUITY GROUPS ({len(amb_grps)} groups detected) ---")
    for grp, members in amb_grps.items():
        print(f"  {grp}: {', '.join(members)}")
    print("=" * 80)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Re-tag existing chunks with domain_ids, machinery, chunk_role, topic_tags, and ambiguity_group_id."
    )
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=True,
        help="Simulate re-tagging without writing changes (default).",
    )
    parser.add_argument(
        "--apply",
        dest="dry_run",
        action="store_false",
        help="Execute re-tagging and persist changes to Qdrant and TermIndex.",
    )
    parser.add_argument(
        "--reembed",
        action="store_true",
        default=False,
        help="Re-compute embeddings for chunks whose embed_text changed (only active when --apply is passed).",
    )
    args = parser.parse_args(argv)

    report = run_retag(dry_run=args.dry_run, reembed=args.reembed)
    print_report(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
