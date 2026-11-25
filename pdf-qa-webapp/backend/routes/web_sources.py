"""API routes for Web Sources management, refresh triggers, and crawl pausing/resuming."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from webingest.db import CrawlDB
from webingest.models import RelevanceConfig, Scope, Source
from webingest.refresher import WebRefresher

logger = logging.getLogger("pdf_qa_webapp.web_sources")

router = APIRouter()


class CreateSourceRequest(BaseModel):
    name: str = Field(..., description="Human-readable source name")
    seed_urls: List[str] = Field(..., description="Initial seed URLs")
    scope_mode: str = Field("same_host", description="same_host, path_prefix, or allowlist")
    prefixes: List[str] = Field(default_factory=list)
    allow_hosts: List[str] = Field(default_factory=list)
    include_patterns: List[str] = Field(default_factory=list)
    exclude_patterns: List[str] = Field(default_factory=list)
    max_depth: int = Field(2, ge=0, le=10)
    max_pages: int = Field(200, ge=1, le=5000)
    content_types: List[str] = Field(default_factory=lambda: ["html", "pdf"])
    keywords: List[str] = Field(default_factory=list)
    min_relevance: float = Field(0.0, ge=0.0, le=1.0)
    render: str = Field("off", description="off, auto, or always")
    languages: List[str] = Field(default_factory=lambda: ["en"])
    crawl_delay_override: Optional[float] = None
    license_note: str = ""
    refresh_days: int = Field(14, ge=1)


@router.get("/sources")
async def list_sources() -> dict[str, Any]:
    """Lists all registered crawl sources with URL statistics."""
    db = CrawlDB()
    sources = db.list_sources()
    data = []
    for s in sources:
        stats = db.get_source_stats(s.source_id)
        s_dict = s.to_row()
        s_dict["stats"] = stats
        data.append(s_dict)
    return {"sources": data, "count": len(data)}


@router.post("/sources")
async def create_source(req: CreateSourceRequest) -> dict[str, Any]:
    """Registers a new web crawl source."""
    db = CrawlDB()
    source_id = str(uuid.uuid4())
    source = Source(
        source_id=source_id,
        name=req.name,
        seed_urls=req.seed_urls,
        scope=Scope(
            mode=req.scope_mode,
            prefixes=req.prefixes,
            allow_hosts=req.allow_hosts,
        ),
        include_patterns=req.include_patterns,
        exclude_patterns=req.exclude_patterns,
        max_depth=req.max_depth,
        max_pages=req.max_pages,
        content_types=req.content_types,
        relevance=RelevanceConfig(keywords=req.keywords, min_score=req.min_relevance),
        render=req.render,
        languages=req.languages,
        crawl_delay_override=req.crawl_delay_override,
        license_note=req.license_note,
        refresh_days=req.refresh_days,
        status="active",
    )
    db.upsert_source(source)
    return {"status": "created", "source_id": source_id, "source": source.to_row()}


@router.post("/sources/{source_id}/refresh")
async def refresh_source(source_id: str, force: bool = True) -> dict[str, Any]:
    """Triggers a conditional GET refresh check for all fetched URLs of a source."""
    db = CrawlDB()
    source = db.get_source(source_id)
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source '{source_id}' not found.",
        )

    refresher = WebRefresher(crawl_db=db)
    try:
        results = refresher.refresh_source(source_id=source_id, force=force)
        return {
            "source_id": source_id,
            "refreshed_count": len(results),
            "results": [
                {
                    "canonical_url": r.canonical_url,
                    "status": r.status,
                    "http_status": r.http_status,
                    "diff_summary": r.diff_summary,
                    "error": r.error,
                }
                for r in results
            ],
        }
    except Exception as e:
        logger.error("Refresh failed for source %s: %s", source_id, e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Refresh execution error: {str(e)}",
        )


@router.post("/sources/{source_id}/toggle-pause")
async def toggle_pause_source(source_id: str) -> dict[str, Any]:
    """Toggles a source status between active and paused."""
    db = CrawlDB()
    source = db.get_source(source_id)
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source '{source_id}' not found.",
        )

    new_status = "paused" if source.status == "active" else "active"
    db.update_source_status(source_id, new_status)
    return {"source_id": source_id, "status": new_status}


@router.post("/refresh-all")
async def refresh_all_sources(force: bool = False) -> dict[str, Any]:
    """Triggers refresh for all active sources."""
    db = CrawlDB()
    refresher = WebRefresher(crawl_db=db)
    summary = refresher.refresh_all_active_sources(force=force)
    total_urls = sum(len(items) for items in summary.values())
    return {
        "status": "completed",
        "active_sources_count": len(summary),
        "total_urls_checked": total_urls,
    }


@router.delete("/sources/{source_id}")
async def delete_source(source_id: str) -> dict[str, Any]:
    """Deletes a crawl source and its associated URLs."""
    db = CrawlDB()
    source = db.get_source(source_id)
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source '{source_id}' not found.",
        )
    ok = db.delete_source(source_id)
    return {"status": "deleted" if ok else "failed", "source_id": source_id}


@router.post("/sources/{source_id}/discover")
async def discover_source(source_id: str) -> dict[str, Any]:
    """Runs sitemap parsing and scoped BFS link discovery for a source."""
    db = CrawlDB()
    source = db.get_source(source_id)
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source '{source_id}' not found.",
        )
    if source.status == "paused":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot discover while source is paused. Please resume first.",
        )

    try:
        from webingest.discovery import DiscoveryEngine
        engine = DiscoveryEngine(db=db)
        discovered_urls = engine.discover(source_id)
        stats = db.get_source_stats(source_id)
        return {
            "status": "completed",
            "source_id": source_id,
            "discovered_count": len(discovered_urls),
            "stats": stats,
        }
    except Exception as e:
        logger.error("Discovery failed for source %s: %s", source_id, e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Discovery error: {str(e)}",
        )


@router.post("/sources/{source_id}/approve")
async def approve_source_urls(
    source_id: str,
    min_relevance: float = 0.0,
    max_pages: Optional[int] = None,
) -> dict[str, Any]:
    """Approves discovered URLs meeting relevance threshold for fetching."""
    db = CrawlDB()
    source = db.get_source(source_id)
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source '{source_id}' not found.",
        )

    limit = max_pages or source.max_pages
    discovered = db.list_urls(source_id=source_id, status="discovered")
    eligible = [u for u in discovered if (u.relevance or 0.0) >= min_relevance][:limit]

    for u in eligible:
        db.update_url_status(u.url_id, status="approved", reason=f"min_relevance>={min_relevance}")

    stats = db.get_source_stats(source_id)
    return {
        "status": "approved",
        "source_id": source_id,
        "approved_count": len(eligible),
        "stats": stats,
    }


@router.post("/sources/{source_id}/fetch")
async def fetch_source_urls(source_id: str) -> dict[str, Any]:
    """Fetches approved URLs, extracts content, chunks, and stages in Review Queue."""
    db = CrawlDB()
    source = db.get_source(source_id)
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source '{source_id}' not found.",
        )
    if source.status == "paused":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot fetch while source is paused.",
        )

    approved = db.list_urls(source_id=source_id, status="approved")
    if not approved:
        return {
            "status": "noop",
            "message": "No approved URLs found to fetch. Run discover and approve first.",
            "fetched_count": 0,
        }

    from webingest.fetcher import PoliteFetcher
    from webingest.extractor import WebExtractor
    from webingest.chunker import WebChunker
    from review.service import ReviewService

    fetcher = PoliteFetcher(
        min_delay_seconds=source.crawl_delay_override if source.crawl_delay_override is not None else 2.0,
    )
    extractor = WebExtractor()
    chunker = WebChunker()
    review_svc = ReviewService()

    success_count = 0
    fail_count = 0
    total_chunks = 0

    for u in approved:
        res = fetcher.fetch(
            url=u.canonical_url,
            etag=u.etag,
            last_modified=u.last_modified,
            crawl_delay_override=source.crawl_delay_override,
        )
        if res.status_code in (200, 304):
            db.update_url_status(
                url_id=u.url_id,
                status="fetched",
                etag=res.etag,
                last_modified=res.last_modified,
                reason="fetch_successful",
            )
            success_count += 1
            try:
                page = extractor.extract(
                    html_bytes=res.content,
                    url=res.canonical_url or u.canonical_url,
                    etag=res.etag,
                    last_modified=res.last_modified,
                )
                chunks = chunker.chunk_page(
                    page=page,
                    source_id=source.source_id,
                    license_note=source.license_note,
                )
                review_svc.queue_page(
                    page=page,
                    chunks=chunks,
                    source_id=source.source_id,
                    relevance_score=u.relevance,
                )
                total_chunks += len(chunks)
            except Exception as ex:
                logger.warning("Extraction error for %s: %s", u.canonical_url, ex)
        else:
            db.update_url_status(
                url_id=u.url_id,
                status="failed",
                reason=res.error or f"HTTP {res.status_code}",
            )
            fail_count += 1

    stats = db.get_source_stats(source_id)
    return {
        "status": "completed",
        "source_id": source_id,
        "fetched_count": success_count,
        "failed_count": fail_count,
        "chunks_staged": total_chunks,
        "stats": stats,
    }


@router.get("/sources/{source_id}/urls")
async def list_source_urls(source_id: str, limit: int = 100) -> dict[str, Any]:
    """Lists URLs discovered/fetched for a source with title, status, and relevance score."""
    db = CrawlDB()
    source = db.get_source(source_id)
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Source '{source_id}' not found.",
        )
    urls = db.list_urls(source_id=source_id)
    out = [
        {
            "url_id": u.url_id,
            "canonical_url": u.canonical_url,
            "status": u.status,
            "depth": u.depth,
            "title": u.title,
            "relevance": u.relevance,
            "reason": u.reason,
            "fetched_at": u.fetched_at,
            "last_checked": u.last_checked,
        }
        for u in urls[:limit]
    ]
    return {"source_id": source_id, "total": len(urls), "urls": out}

