"""Web crawl refresh coordinator with conditional GET and chunk-level diffing."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import urlparse

from observability.logger import log_data_change, log_tool_call
from storage.models import Chunk
from webingest.chunker import WebChunker
from webingest.db import CrawlDB
from webingest.diff import diff_chunks
from webingest.extractor import WebExtractor
from webingest.fetcher import PoliteFetcher
from webingest.models import Source, UrlRecord, utc_now_iso

logger = logging.getLogger(__name__)


@dataclass
class RefreshItemResult:
    """Result of refreshing a single URL."""

    canonical_url: str
    status: str  # "not_modified", "unchanged", "modified", "skipped", "error"
    diff_summary: Optional[str] = None
    http_status: Optional[int] = None
    chunks_count: int = 0
    error: Optional[str] = None


class WebRefresher:
    """Handles polite conditional re-fetching, content hashing, and staging with chunk diffs."""

    def __init__(
        self,
        crawl_db: Optional[CrawlDB] = None,
        fetcher: Optional[PoliteFetcher] = None,
        extractor: Optional[WebExtractor] = None,
        chunker: Optional[WebChunker] = None,
        review_service: Optional[Any] = None,
    ) -> None:
        self.crawl_db = crawl_db or CrawlDB()
        self.fetcher = fetcher or PoliteFetcher()
        self.extractor = extractor or WebExtractor()
        self.chunker = chunker or WebChunker()
        self._review_service = review_service

    @property
    def review_service(self):
        if self._review_service is None:
            from review.service import ReviewService
            self._review_service = ReviewService()
        return self._review_service

    def refresh_url(
        self,
        url_record: UrlRecord,
        source: Source,
        force: bool = False,
    ) -> RefreshItemResult:
        """Refreshes a single URL using conditional GET and content hash checking."""
        if source.status == "paused":
            return RefreshItemResult(
                canonical_url=url_record.canonical_url,
                status="skipped",
                error="Source crawl is currently paused.",
            )

        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()

        # Check crawl interval if not forced
        if not force and url_record.fetched_at:
            try:
                dt_fetched = datetime.fromisoformat(url_record.fetched_at)
                days_since = (now - dt_fetched).days
                if days_since < source.refresh_days:
                    return RefreshItemResult(
                        canonical_url=url_record.canonical_url,
                        status="skipped",
                        error=f"Not due for refresh ({days_since}d < {source.refresh_days}d).",
                    )
            except Exception:
                pass

        # 4.1 Conditional GET with ETag / If-Modified-Since
        resp = self.fetcher.fetch(
            url=url_record.canonical_url,
            etag=url_record.etag,
            last_modified=url_record.last_modified,
            crawl_delay_override=source.crawl_delay_override,
        )

        # Handle 304 Not Modified
        if resp.status_code == 304:
            self.crawl_db.update_url_last_checked(url_record.url_id, now_iso)
            log_tool_call(
                component="webingest",
                tool_name="refresh_fetch",
                input_payload={"url": url_record.canonical_url, "etag": url_record.etag},
                output_payload={"status": 304, "cache_hit": True},
                latency_ms=resp.elapsed_ms,
                status="ok",
            )
            return RefreshItemResult(
                canonical_url=url_record.canonical_url,
                status="not_modified",
                http_status=304,
            )

        if resp.status_code != 200 or not resp.content:
            err_msg = resp.error or f"HTTP {resp.status_code}"
            return RefreshItemResult(
                canonical_url=url_record.canonical_url,
                status="error",
                http_status=resp.status_code,
                error=err_msg,
            )

        # 4.2 Content diff: compare content_hash
        new_hash = hashlib.sha256(resp.content).hexdigest()
        if url_record.content_hash and new_hash == url_record.content_hash:
            # Unchanged content shortcut: update timestamps and headers only, do NOT re-chunk
            self.crawl_db.update_url_fetch_metadata(
                url_id=url_record.url_id,
                etag=resp.etag or url_record.etag,
                last_modified=resp.last_modified or url_record.last_modified,
                content_hash=new_hash,
                fetched_at=now_iso,
                last_checked=now_iso,
                status="fetched",
            )
            return RefreshItemResult(
                canonical_url=url_record.canonical_url,
                status="unchanged",
                http_status=200,
            )

        # Content changed: extract and chunk
        text_content = resp.content.decode("utf-8", errors="replace")
        page = self.extractor.extract(
            html_bytes=text_content,
            url=resp.canonical_url,
            etag=resp.etag,
            last_modified=resp.last_modified,
        )

        new_chunks = self.chunker.chunk_page(
            page=page,
            source_id=source.source_id,
            license_note=source.license_note,
        )

        # Retrieve prior version's chunks to compute diff
        old_chunks = self.review_service.db.get_approved_chunks_for_url(page.canonical_url)
        diff_res = diff_chunks(old_chunks=old_chunks, new_chunks=new_chunks)

        latest_item = self.review_service.db.get_latest_item_for_url(page.canonical_url)
        new_version = (latest_item.version if latest_item else 1) + 1

        # Stage new chunks in Review Queue (old verified chunks stay active in retrieval until approved)
        self.review_service.queue_page(
            page=page,
            chunks=new_chunks,
            source_id=source.source_id,
            relevance_score=url_record.relevance,
            version=new_version,
            diff_summary=diff_res.summary,
        )

        # Update CrawlDB url metadata
        self.crawl_db.update_url_fetch_metadata(
            url_id=url_record.url_id,
            etag=resp.etag,
            last_modified=resp.last_modified,
            content_hash=new_hash,
            fetched_at=now_iso,
            last_checked=now_iso,
            status="fetched",
        )

        log_data_change(
            store="webingest",
            operation="refresh_modified",
            count_before=len(old_chunks),
            count_after=len(new_chunks),
            affected_count=len(new_chunks),
            affected_ids_sample=[c.chunk_id for c in new_chunks[:10]],
            actor="local",
            reason=f"content_changed: {diff_res.summary}",
        )

        return RefreshItemResult(
            canonical_url=url_record.canonical_url,
            status="modified",
            diff_summary=diff_res.summary,
            http_status=200,
            chunks_count=len(new_chunks),
        )

    def refresh_source(self, source_id: str, force: bool = False) -> List[RefreshItemResult]:
        """Runs refresh across all eligible URLs for a given source."""
        source = self.crawl_db.get_source(source_id)
        if not source:
            raise ValueError(f"Source '{source_id}' does not exist.")

        if source.status == "paused":
            return [
                RefreshItemResult(
                    canonical_url="",
                    status="skipped",
                    error="Source is paused.",
                )
            ]

        urls = self.crawl_db.list_urls(source_id=source_id)
        results: List[RefreshItemResult] = []

        # Refresh URLs that have already been fetched or approved
        target_urls = [u for u in urls if u.status in ("fetched", "approved")]
        for u in target_urls:
            res = self.refresh_url(url_record=u, source=source, force=force)
            results.append(res)

        return results

    def refresh_all_active_sources(self, force: bool = False) -> Dict[str, List[RefreshItemResult]]:
        """Refreshes all active sources in the database."""
        sources = self.crawl_db.list_sources()
        out: Dict[str, List[RefreshItemResult]] = {}
        for s in sources:
            if s.status == "active":
                out[s.source_id] = self.refresh_source(source_id=s.source_id, force=force)
        return out
