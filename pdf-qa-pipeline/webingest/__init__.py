"""URL-agnostic web ingestion pipeline package.

Modules:
- canonical: Canonicalization, normalization, link rel=canonical extraction
- ssrf: DNS resolution and private network / metadata address protection
- robots: RFC 9309 compliance, crawl-delay, and per-host cache
- fetcher: Polite HTTP fetcher using httpx with rate limiting and snapshots
- sitemap: XML sitemap and sitemap index parsing
- relevance: Keyword and semantic relevance evaluation
- discovery: Scoped BFS candidate discovery engine
- db: SQLite crawl.db registry and state manager
"""

from __future__ import annotations

from webingest.boilerplate import BoilerplateDetector
from webingest.canonical import canonicalize_url, extract_canonical_link
from webingest.chunker import WebChunker
from webingest.db import CrawlDB, init_crawl_db
from webingest.diff import ChunkDiffResult, diff_chunks
from webingest.discovery import DiscoveryEngine
from webingest.extractor import ExtractedPage, ExtractedTable, WebExtractor
from webingest.fetcher import PoliteFetcher
from webingest.injection import check_injection_suspect, sanitize_text
from webingest.models import FetchResult, Scope, Source, UrlRecord
from webingest.pdf_runner import process_linked_pdf
from webingest.refresher import RefreshItemResult, WebRefresher
from webingest.relevance import RelevanceScorer
from webingest.ssrf import SSRFBlockedError, validate_url_ssrf

__all__ = [
    "BoilerplateDetector",
    "ChunkDiffResult",
    "CrawlDB",
    "DiscoveryEngine",
    "ExtractedPage",
    "ExtractedTable",
    "FetchResult",
    "PoliteFetcher",
    "RefreshItemResult",
    "RelevanceScorer",
    "SSRFBlockedError",
    "Scope",
    "Source",
    "UrlRecord",
    "WebChunker",
    "WebExtractor",
    "WebRefresher",
    "canonicalize_url",
    "check_injection_suspect",
    "diff_chunks",
    "extract_canonical_link",
    "init_crawl_db",
    "process_linked_pdf",
    "sanitize_text",
    "validate_url_ssrf",
]
