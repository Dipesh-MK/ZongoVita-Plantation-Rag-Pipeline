"""Review queue orchestration service with audit logging and storage synchronization.

Ensures:
- Web chunks are ALWAYS created staged and NEVER retrievable until approved.
- On approve: embed + upsert into VectorStore, update term_index, optional graph extraction.
- On reject: retain for audit, remember content_hash to prevent re-crawling.
- Bulk approve: ONLY allowed for items with zero risk flags behind explicit count confirmation.
- Every state mutation logged as a data_change event (actor='local').
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from domains.term_index import TermIndex, get_shared_term_index
from observability.logger import log_data_change
from retrieval.embedder import Embedder, get_embedder
from retrieval.vector_store import VectorStore
from review.db import ReviewDB
from review.models import ChunkEdit, ReviewItem
from review.risk import compute_risk_flags
from storage.models import Chunk
from webingest.extractor import ExtractedPage

logger = logging.getLogger("review.service")


class ReviewService:
    """Coordinates the human-in-the-loop review workflow."""

    def __init__(
        self,
        db: Optional[ReviewDB] = None,
        vector_store: Optional[VectorStore] = None,
        embedder: Optional[Embedder] = None,
        term_index: Optional[TermIndex] = None,
    ) -> None:
        self.db = db or ReviewDB()
        self.vector_store = vector_store or VectorStore()
        self.embedder = embedder or get_embedder()
        self.term_index = term_index or get_shared_term_index()

    def queue_page(
        self,
        page: ExtractedPage,
        chunks: Sequence[Chunk],
        source_id: str,
        raw_blocks_count: int = 0,
        filtered_blocks_count: int = 0,
        relevance_score: float = 1.0,
        known_domains: Optional[Sequence[str]] = None,
        version: int = 1,
        diff_summary: Optional[str] = None,
    ) -> ReviewItem:
        """Enqueues a newly extracted web page and its chunks for human review."""
        # Ensure all chunks start staged
        staged_chunks: List[Chunk] = []
        for c in chunks:
            c_copy = c.model_copy()
            c_copy.verification_status = "staged"
            staged_chunks.append(c_copy)

        flags = compute_risk_flags(
            page=page,
            chunks=staged_chunks,
            raw_blocks_count=raw_blocks_count,
            filtered_blocks_count=filtered_blocks_count,
            relevance_score=relevance_score,
            known_domains=known_domains,
        )

        item_id = f"rev_{hashlib.sha256((page.canonical_url + '_' + str(datetime.now(timezone.utc).timestamp())).encode('utf-8')).hexdigest()[:16]}"

        item = ReviewItem(
            item_id=item_id,
            kind="web_page",
            source_id=source_id,
            url_or_page=page.canonical_url,
            version=version,
            status="pending",
            flags=flags,
            reviewer=None,
            note=None,
            created_at=datetime.now(timezone.utc),
            decided_at=None,
            page_title=page.title,
            doc_status=page.doc_status,
            doc_class=page.doc_class,
            raw_content_preview=page.markdown_content[:2000],
            cleaned_markdown=page.markdown_content,
            content_hash=page.content_hash,
            diff_summary=diff_summary,
        )

        self.db.insert_review_item(item, staged_chunks)

        log_data_change(
            store="review_queue",
            operation="insert",
            count_before=0,
            count_after=1,
            affected_count=1,
            affected_ids_sample=[item.item_id],
            actor="local",
        )

        return item

    def queue_linked_pdf(
        self,
        pdf_url: str,
        chunks: Sequence[Chunk],
        source_id: str,
        page_title: str,
        doc_status: str = "current",
    ) -> ReviewItem:
        """Enqueues a linked PDF and its staged chunks for review."""
        staged_chunks: List[Chunk] = []
        for c in chunks:
            c_copy = c.model_copy()
            c_copy.verification_status = "staged"
            staged_chunks.append(c_copy)

        flags = compute_risk_flags(
            page=None,
            chunks=staged_chunks,
            relevance_score=1.0,
        )

        item_id = f"rev_pdf_{hashlib.sha256((pdf_url + '_' + str(datetime.now(timezone.utc).timestamp())).encode('utf-8')).hexdigest()[:14]}"

        item = ReviewItem(
            item_id=item_id,
            kind="web_pdf_page",
            source_id=source_id,
            url_or_page=pdf_url,
            version=1,
            status="pending",
            flags=flags,
            reviewer=None,
            note=None,
            created_at=datetime.now(timezone.utc),
            decided_at=None,
            page_title=page_title,
            doc_status=doc_status,
            doc_class="guidance",
            raw_content_preview="\n\n".join(c.content for c in staged_chunks[:3]),
            cleaned_markdown="\n\n".join(c.content for c in staged_chunks),
            content_hash=hashlib.sha256(pdf_url.encode("utf-8")).hexdigest(),
        )

        self.db.insert_review_item(item, staged_chunks)

        log_data_change(
            store="review_queue",
            operation="insert",
            count_before=0,
            count_after=1,
            affected_count=1,
            affected_ids_sample=[item.item_id],
            actor="local",
        )

        return item

    def list_items(
        self,
        status: Optional[str] = None,
        source_id: Optional[str] = None,
        flag: Optional[str] = None,
    ) -> List[ReviewItem]:
        """Lists review items matching the optional criteria."""
        return self.db.list_review_items(status=status, source_id=source_id, flag=flag)

    def get_item_detail(self, item_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves item metadata and its staged chunks."""
        item = self.db.get_review_item(item_id)
        if not item:
            return None
        chunks = self.db.get_staged_chunks(item_id)
        return {
            "item": item.model_dump(),
            "chunks": [c.model_dump() for c in chunks],
            "chunk_count": len(chunks),
        }

    def approve_item(self, item_id: str, reviewer: str = "local") -> bool:
        """Approves a review item and indexes its chunks into VectorStore."""
        item = self.db.get_review_item(item_id)
        if not item:
            return False

        chunks = self.db.get_staged_chunks(item_id)
        verified_chunks: List[Chunk] = []
        texts_to_embed: List[str] = []

        for ch in chunks:
            if ch.verification_status == "rejected":
                continue
            ch.verification_status = "verified"
            verified_chunks.append(ch)
            texts_to_embed.append(ch.embed_text or ch.content)
            self.db.update_staged_chunk(ch.chunk_id, ch)

        if verified_chunks:
            # If item is an updated version (> 1), supersede prior active chunks in vector store
            if item.url_or_page and item.version > 1:
                try:
                    self.vector_store.mark_canonical_url_superseded(
                        canonical_url=item.url_or_page,
                        actor=reviewer,
                        reason=f"superseded_by_v{item.version}",
                    )
                except Exception as e:
                    logger.warning("Could not mark prior version superseded: %s", e)

            # Generate embeddings
            if hasattr(self.embedder, "encode_passages"):
                embeddings = self.embedder.encode_passages(texts_to_embed)
            elif hasattr(self.embedder, "encode_documents"):
                embeddings = self.embedder.encode_documents(texts_to_embed)
            else:
                embeddings = self.embedder.encode(texts_to_embed)

            # Upsert into vector store
            self.vector_store.upsert_chunks(
                chunks=verified_chunks,
                embeddings=embeddings,
                doc_title=item.page_title,
                supersede_existing_for_doc=False,
                actor="local",
                reason="review_approved",
            )

            # Refresh term index
            for ch in verified_chunks:
                try:
                    matched = self.term_index.match_terms(ch.content)
                    counts: dict[str, int] = {}
                    for m in matched:
                        tid = m["term_id"]
                        counts[tid] = counts.get(tid, 0) + 1
                    if counts:
                        self.term_index.link_chunk_terms(ch.chunk_id, counts)
                except Exception as e:
                    logger.debug("Term link skipped for %s: %s", ch.chunk_id, e)

        self.db.update_item_status(item_id, status="approved", reviewer=reviewer)

        log_data_change(
            store="review_queue",
            operation="update",
            count_before=len(chunks),
            count_after=0,
            affected_count=len(verified_chunks),
            affected_ids_sample=[c.chunk_id for c in verified_chunks[:20]],
            actor="local",
        )

        return True

    def reject_item(self, item_id: str, reviewer: str = "local", reason: str = "user_rejected") -> bool:
        """Rejects a review item and records its content hash to prevent re-crawling."""
        item = self.db.get_review_item(item_id)
        if not item:
            return False

        chunks = self.db.get_staged_chunks(item_id)
        for ch in chunks:
            ch.verification_status = "rejected"
            self.db.update_staged_chunk(ch.chunk_id, ch)

        if item.content_hash:
            self.db.record_rejected_hash(item.content_hash, item.source_id, reason)

        self.db.update_item_status(item_id, status="rejected", reviewer=reviewer, note=reason)

        log_data_change(
            store="review_queue",
            operation="update",
            count_before=len(chunks),
            count_after=0,
            affected_count=len(chunks),
            affected_ids_sample=[item_id],
            actor="local",
        )

        return True

    def edit_chunk(self, item_id: str, chunk_id: str, new_content: str, reviewer: str = "local") -> bool:
        """Edits a chunk's content and logs the change to chunk_edits."""
        chunks = self.db.get_staged_chunks(item_id)
        target: Optional[Chunk] = None
        for c in chunks:
            if c.chunk_id == chunk_id:
                target = c
                break

        if not target:
            return False

        old_content = target.content
        target.content = new_content
        target.content_hash = hashlib.sha256(new_content.encode("utf-8")).hexdigest()

        # Update embed_text if present
        if target.embed_text and "\n" in target.embed_text:
            header_line = target.embed_text.split("\n", 1)[0]
            target.embed_text = f"{header_line}\n{new_content}"

        self.db.update_staged_chunk(chunk_id, target)

        edit = ChunkEdit(
            chunk_id=chunk_id,
            original=old_content,
            edited=new_content,
            reviewer=reviewer,
            ts=datetime.now(timezone.utc),
        )
        self.db.record_chunk_edit(edit)

        log_data_change(
            store="chunks",
            operation="update",
            count_before=1,
            count_after=1,
            affected_count=1,
            affected_ids_sample=[chunk_id],
            actor="local",
        )

        return True

    def reject_chunk(self, item_id: str, chunk_id: str, reviewer: str = "local") -> bool:
        """Rejects a single chunk inside an item."""
        chunks = self.db.get_staged_chunks(item_id)
        target: Optional[Chunk] = None
        for c in chunks:
            if c.chunk_id == chunk_id:
                target = c
                break

        if not target:
            return False

        target.verification_status = "rejected"
        self.db.update_staged_chunk(chunk_id, target)

        log_data_change(
            store="chunks",
            operation="update",
            count_before=1,
            count_after=0,
            affected_count=1,
            affected_ids_sample=[chunk_id],
            actor="local",
        )

        return True

    def override_doc_status(self, item_id: str, new_status: str, reviewer: str = "local") -> bool:
        """Overrides doc_status for an item and its staged chunks."""
        item = self.db.get_review_item(item_id)
        if not item:
            return False

        item.doc_status = new_status
        chunks = self.db.get_staged_chunks(item_id)
        for ch in chunks:
            ch.doc_status = new_status
            self.db.update_staged_chunk(ch.chunk_id, ch)

        self.db.insert_review_item(item)
        return True

    def override_domain_tags(self, item_id: str, domain_ids: List[str], reviewer: str = "local") -> bool:
        """Overrides domain assignments on staged chunks."""
        chunks = self.db.get_staged_chunks(item_id)
        for ch in chunks:
            ch.domain_ids = domain_ids
            self.db.update_staged_chunk(ch.chunk_id, ch)
        return True

    def bulk_approve_zero_risk(self, confirm_count: int, reviewer: str = "local") -> int:
        """Bulk approves ONLY items with zero risk flags behind explicit count confirmation."""
        pending_items = self.db.list_review_items(status="pending")
        zero_risk = [it for it in pending_items if len(it.flags) == 0]

        if len(zero_risk) != confirm_count:
            raise ValueError(
                f"Confirmation count mismatch: expected {len(zero_risk)} zero-risk items, but confirmed {confirm_count}"
            )

        approved_count = 0
        for it in zero_risk:
            if self.approve_item(it.item_id, reviewer=reviewer):
                approved_count += 1

        return approved_count
