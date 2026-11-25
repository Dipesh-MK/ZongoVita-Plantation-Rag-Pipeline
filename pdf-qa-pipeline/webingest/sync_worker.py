"""On-demand sync worker subprocess managing single-sync execution locks, crawling, and indexing.

Features:
- Single active sync lock with PID validation (raises 409 Conflict if locked).
- Dry-run preview execution (titles, discovered links, counts, no vector writes).
- Automated indexing of validated web rules into web_rules_knowledge_base (Decision D4).
- Cross-KB contradiction scanning against PDF chunks (Decision D4).
- False-removal guard enforcement (<50% rule) and unified diff archiving.
"""

from __future__ import annotations

import asyncio
import logging
import hashlib
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from observability.logger import log_step, log_data_change
from retrieval.embedder import Embedder, get_embedder
from retrieval.vector_store import VectorStore
from review.db import ReviewDB
from review.models import ReviewItem
from domains.term_index import TermIndex, get_shared_term_index
from webingest.change_detector import ChangeDetector
from webingest.chunker import chunk_web_page
from webingest.conflict_detector import ConflictDetector
from webingest.crawler_backend import CrawlerBackend, Crawl4AIBackend, FakeBackend, derive_default_include_paths
from webingest.db import CrawlDB
from webingest.extractor import ExtractedPage
from webingest.models import Page, RunRecord, Source, utc_now_iso

logger = logging.getLogger("webingest.sync_worker")


class SyncConflictError(Exception):
    """Raised when a sync is already running."""
    def __init__(self, lock_info: Dict[str, Any]) -> None:
        super().__init__(f"Sync already running: locked by {lock_info.get('locked_by')} since {lock_info.get('locked_at')}")
        self.lock_info = lock_info


class SyncWorker:
    """Executes crawl sync runs for registered sources."""

    def __init__(
        self,
        db: Optional[CrawlDB] = None,
        backend: Optional[CrawlerBackend] = None,
        web_store: Optional[VectorStore] = None,
        pdf_store: Optional[VectorStore] = None,
        embedder: Optional[Embedder] = None,
        term_index: Optional[TermIndex] = None,
        review_db: Optional[ReviewDB] = None,
    ) -> None:
        self.db = db or CrawlDB()
        self.backend = backend or Crawl4AIBackend()
        self.web_store = web_store or VectorStore(collection_name="web_rules_knowledge_base")
        self.pdf_store = pdf_store or VectorStore(collection_name="pdf_chunks")
        self.embedder = embedder or get_embedder()
        self.term_index = term_index or get_shared_term_index()
        self.review_db = review_db or ReviewDB()
        self.change_detector = ChangeDetector(db=self.db)
        self.conflict_detector = ConflictDetector(
            pdf_store=self.pdf_store,
            web_store=self.web_store,
            review_db=self.review_db,
        )

    async def run_sync(
        self,
        source_name: str,
        dry_run: bool = False,
        actor: str = "worker",
        progress_callback: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Executes a full or dry-run sync for the specified source."""
        run_id = f"run_{uuid.uuid4().hex[:12]}"

        # 1. Acquire single sync lock
        acquired, lock_info = self.db.acquire_sync_lock(source=source_name, actor=actor, pid=os.getpid())
        if not acquired:
            raise SyncConflictError(lock_info or {})

        self.db.record_run_start(run_id=run_id, source=source_name, dry_run=dry_run)
        logger.info("Starting sync run %s (dry_run=%s) for source '%s'", run_id, dry_run, source_name)

        try:
            source = self.db.get_source_by_name(source_name)
            if not source:
                raise ValueError(f"Source '{source_name}' does not exist in registry.")

            if not source.enabled and not dry_run:
                raise ValueError(f"Source '{source_name}' is currently disabled.")

            seed_url = source.url
            include_paths = source.include_paths or derive_default_include_paths(seed_url)
            exclude_paths = source.exclude_paths

            crawled_pages: List[Page] = []

            # 2. Execute crawl through CrawlerBackend
            async for page in self.backend.crawl(
                seed_url=seed_url,
                max_depth=source.max_depth,
                limit=source.limit,
                include_paths=include_paths,
                exclude_paths=exclude_paths,
            ):
                crawled_pages.append(page)
                if progress_callback:
                    await progress_callback(len(crawled_pages), page.url)

            # 3. Change Detection & False-removal guard
            results = self.change_detector.process_crawled_pages(
                source_name=source_name,
                crawled_pages=crawled_pages,
                run_id=run_id,
                dry_run=dry_run,
            )

            counts = results["counts"]
            warning = results.get("warning")
            status = "removal_skipped" if results.get("removal_skipped") else "success"

            # 4. If Dry Run, stop here and report preview
            if dry_run:
                self.db.record_run_finish(run_id=run_id, counts=counts, status="dry_run_complete", warning=warning)
                return {
                    "run_id": run_id,
                    "source": source_name,
                    "dry_run": True,
                    "counts": counts,
                    "discovered_pages": [
                        {"url": p.url, "title": p.title, "length": len(p.markdown)}
                        for p in crawled_pages[:20]
                    ],
                    "status": "dry_run_complete",
                    "warning": warning,
                }

            # 5. Live Ingestion: Chunk and Stage NEW and CHANGED pages into Review Queue (Decision D4)
            all_staged_chunks = []
            pages_to_index = results["new_pages"] + results["changed_pages"]

            for page in pages_to_index:
                extracted = ExtractedPage(
                    url=page.url,
                    canonical_url=page.url,
                    title=page.title or "",
                    h1=page.metadata.get("h1") or "",
                    section_path=page.title or "",
                    language="en",
                    last_updated=(page.metadata.get("dates") or [None])[0] if page.metadata.get("dates") else None,
                    doc_status=page.metadata.get("doc_status", "current") if page.metadata.get("doc_status") in ("current", "draft", "archived", "withdrawn", "superseded", "unknown") else "current",
                    doc_class=page.metadata.get("doc_class") if page.metadata.get("doc_class") in ("guidance", "regulation", "faq", "news", "other") else "regulation",
                    ambiguous_doc_class=False,
                    content_hash=page.metadata.get("content_hash") or "",
                    retrieved_at=datetime.now(timezone.utc),
                    markdown_content=page.markdown,
                    injection_suspect=page.metadata.get("injection_suspect", False),
                )

                chunks = chunk_web_page(extracted, max_chunk_tokens=350, max_hard_tokens=500)

                for chk in chunks:
                    chk.verification_status = "staged"
                    chk.status = "active"

                item_id = f"rev_{hashlib.sha256(page.url.encode()).hexdigest()[:16]}"
                flags = []
                if page.metadata.get("injection_suspect"):
                    flags.append("injection_suspect")

                diff_summary = page.metadata.get("diff")
                if not diff_summary:
                    diff_summary = f"New crawled page ({len(chunks)} chunks, {len(page.markdown or '')} chars)"

                # Save ReviewItem and its staged chunks into ReviewDB
                rev_item = ReviewItem(
                    item_id=item_id,
                    kind="web",
                    source_id=source_name,
                    url_or_page=page.url,
                    version=1,
                    status="pending",
                    flags=flags,
                    created_at=datetime.now(timezone.utc),
                    page_title=page.title or page.url,
                    doc_status=page.metadata.get("doc_status", "current"),
                    doc_class=page.metadata.get("doc_class", "regulatory_rule"),
                    raw_content_preview=page.markdown[:1000] if page.markdown else "",
                    cleaned_markdown=page.markdown,
                    content_hash=page.metadata.get("content_hash") or "",
                    diff_summary=diff_summary,
                )
                self.review_db.save_item(rev_item, chunks=chunks)
                all_staged_chunks.extend(chunks)

                # Cross-KB conflict check against PDF knowledge base
                conflicts = self.conflict_detector.check_page_against_pdf_kb(
                    web_url=page.url,
                    web_title=page.title,
                    web_chunks=chunks,
                )
                if conflicts:
                    logger.warning("Detected %d cross-KB contradictions for %s", len(conflicts), page.url)

            counts["staged_chunks"] = len(all_staged_chunks)
            counts["staged_items"] = len(pages_to_index)
            self.db.record_run_finish(run_id=run_id, counts=counts, status=status, warning=warning)

            log_data_change(
                entity_type="web_sync_run",
                entity_id=run_id,
                action="completed",
                actor=actor,
                details={"source": source_name, "counts": counts},
            )

            return {
                "run_id": run_id,
                "source": source_name,
                "dry_run": False,
                "counts": counts,
                "status": status,
                "warning": warning,
            }

        finally:
            self.db.release_sync_lock(actor=actor)
