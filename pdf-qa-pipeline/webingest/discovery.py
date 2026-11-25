"""Discovery engine: sitemap ingestion and scoped BFS link crawler.

Operates in shallow inspection mode (extracting title, meta, headings, and links)
without content chunking or embedding. Respects scope, robots, and rate limits.
"""

from __future__ import annotations

import logging
import re
from html.parser import HTMLParser
from typing import List, Optional, Set, Tuple
from urllib.parse import urlparse

from observability.logger import log_data_change
from webingest.canonical import canonicalize_url, extract_canonical_link
from webingest.db import CrawlDB
from webingest.fetcher import PoliteFetcher
from webingest.models import Source, UrlRecord, utc_now_iso
from webingest.relevance import RelevanceScorer
from webingest.sitemap import discover_sitemap_urls

logger = logging.getLogger("webingest.discovery")


class ShallowPageParser(HTMLParser):
    """Streaming parser extracting title, meta description, headings, and anchor hrefs."""

    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self.title_parts: List[str] = []
        self.meta_description: str = ""
        self.headings: List[str] = []
        self.links: List[str] = []
        self.canonical_url: Optional[str] = None

        self._in_title = False
        self._in_heading = False
        self._current_heading: List[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_dict = {k.lower(): (v or "") for k, v in attrs}

        if t == "title":
            self._in_title = True
        elif t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._in_heading = True
            self._current_heading = []
        elif t == "meta":
            name = attr_dict.get("name", "").lower()
            prop = attr_dict.get("property", "").lower()
            if name in ("description", "og:description") or prop == "og:description":
                self.meta_description = attr_dict.get("content", "").strip()
        elif t == "link":
            rel = attr_dict.get("rel", "").lower().split()
            if "canonical" in rel and attr_dict.get("href"):
                self.canonical_url = canonicalize_url(attr_dict["href"], base_url=self.base_url)
        elif t == "a":
            href = attr_dict.get("href")
            if href:
                norm = canonicalize_url(href, base_url=self.base_url)
                if norm and norm not in self.links:
                    self.links.append(norm)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
        elif t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._in_heading = False
            heading_text = " ".join("".join(self._current_heading).split())
            if heading_text:
                self.headings.append(heading_text)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        elif self._in_heading:
            self._current_heading.append(data)

    def get_title(self) -> str:
        return " ".join("".join(self.title_parts).split()).strip()


def check_scope(url: str, source: Source) -> Tuple[bool, str]:
    """Verifies whether url satisfies the source scope and regex patterns."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    path = parsed.path or "/"

    scope = source.scope
    mode = scope.mode.lower()

    if mode == "same_host":
        seed_hosts = {urlparse(s).hostname for s in source.seed_urls if urlparse(s).hostname}
        if host not in seed_hosts:
            return False, f"Host '{host}' outside seed host set {seed_hosts}"
    elif mode == "path_prefix":
        matches_prefix = any(path.startswith(p) for p in scope.prefixes)
        if not matches_prefix:
            return False, f"Path '{path}' does not match prefixes {scope.prefixes}"
    elif mode == "allowlist":
        if host not in scope.allow_hosts:
            return False, f"Host '{host}' not in allowlist {scope.allow_hosts}"

    # Check regex exclusions
    for pattern in source.exclude_patterns:
        if pattern and re.search(pattern, url):
            return False, f"URL matches exclude pattern '{pattern}'"

    # Check regex inclusions
    if source.include_patterns:
        matches_include = any(re.search(p, url) for p in source.include_patterns if p)
        if not matches_include:
            return False, "URL did not match any include pattern"

    return True, "in_scope"


def warn_broad_scope_if_needed(source: Source) -> None:
    """Emits a loud warning if the source targets a whole host root."""
    if source.scope.mode == "same_host" and not source.scope.prefixes:
        for s in source.seed_urls:
            p = urlparse(s).path
            if p in ("", "/"):
                logger.warning(
                    "[WARNING] Source '%s' (%s) scope is a whole host root (very broad). "
                    "Consider configuring path_prefix or include_patterns.",
                    source.name,
                    source.source_id,
                )
                print(
                    f"\n[WARNING] Scope for source '{source.name}' ({source.source_id}) is a whole host root ('very broad').\n"
                    f"Discovery will traverse the entire host up to max_pages={source.max_pages}.\n"
                )
                break


class DiscoveryEngine:
    """Orchestrates sitemap and scoped BFS discovery."""

    def __init__(
        self,
        db: CrawlDB,
        fetcher: PoliteFetcher,
        scorer: Optional[RelevanceScorer] = None,
        domain_terms: Optional[List[str]] = None,
    ) -> None:
        self.db = db
        self.fetcher = fetcher
        self.scorer = scorer or RelevanceScorer()
        self.domain_terms = list(domain_terms or [])

    def run_discovery(self, source_id: str) -> dict[str, int]:
        """Runs discovery for a source: sitemaps + shallow BFS link expansion."""
        source = self.db.get_source(source_id)
        if not source:
            raise ValueError(f"Source with id '{source_id}' not found")

        warn_broad_scope_if_needed(source)

        discovered_count = 0
        skipped_count = 0

        visited_urls: Set[str] = set()
        queue: List[Tuple[str, int, Optional[str]]] = []  # (url, depth, parent_url)

        # 1. Initialize queue with canonical seed URLs
        for seed in source.seed_urls:
            canon = canonicalize_url(seed)
            if canon:
                queue.append((canon, 0, None))

        # 2. Check sitemaps from robots.txt and /sitemap.xml
        for seed in source.seed_urls:
            parsed = urlparse(seed)
            host_robots = self.fetcher.get_robots(seed)
            sitemap_candidates = list(host_robots.sitemaps)
            default_sitemap = f"{parsed.scheme}://{parsed.netloc}/sitemap.xml"
            if default_sitemap not in sitemap_candidates:
                sitemap_candidates.append(default_sitemap)

            sitemap_urls = discover_sitemap_urls(self.fetcher, sitemap_candidates)
            for sm_url in sitemap_urls:
                in_scope, reason = check_scope(sm_url, source)
                if in_scope and sm_url not in visited_urls:
                    queue.append((sm_url, 1, default_sitemap))

        # 3. BFS traversal
        while queue and len(visited_urls) < source.max_pages:
            target_url, depth, parent_url = queue.pop(0)
            if target_url in visited_urls:
                continue
            visited_urls.add(target_url)

            # Scope validation
            in_scope, reason = check_scope(target_url, source)
            if not in_scope:
                record = UrlRecord(
                    url_id=f"{source_id}:{target_url}",
                    source_id=source_id,
                    canonical_url=target_url,
                    status="skipped",
                    depth=depth,
                    parent_url=parent_url,
                    reason=f"out_of_scope: {reason}",
                )
                self.db.upsert_url(record)
                skipped_count += 1
                continue

            # Detect file type
            is_pdf = target_url.lower().endswith(".pdf")
            c_type = "pdf" if is_pdf else "html"

            # Check if PDF content-type is allowed by source
            if is_pdf and "pdf" not in source.content_types:
                record = UrlRecord(
                    url_id=f"{source_id}:{target_url}",
                    source_id=source_id,
                    canonical_url=target_url,
                    status="skipped",
                    depth=depth,
                    parent_url=parent_url,
                    type="pdf",
                    reason="content_type_pdf_not_enabled",
                )
                self.db.upsert_url(record)
                skipped_count += 1
                continue

            # Fetch page in shallow discover mode
            fetch_res = self.fetcher.fetch(target_url, check_robots=True)
            if fetch_res.status_code != 200 or not fetch_res.content:
                record = UrlRecord(
                    url_id=f"{source_id}:{target_url}",
                    source_id=source_id,
                    canonical_url=fetch_res.canonical_url or target_url,
                    status="failed" if fetch_res.status_code >= 400 else "skipped",
                    depth=depth,
                    parent_url=parent_url,
                    type=c_type,
                    reason=fetch_res.error or f"HTTP {fetch_res.status_code}",
                )
                self.db.upsert_url(record)
                skipped_count += 1
                continue

            # Handle PDF vs HTML
            if fetch_res.content_type == "application/pdf" or is_pdf:
                # PDF relevance: simple filename/URL keywords
                relevance_score, is_rel = self.scorer.score(
                    title=target_url.split("/")[-1],
                    headings=[],
                    meta_description="",
                    keywords=source.relevance.keywords,
                    domain_terms=self.domain_terms,
                    min_score=source.relevance.min_score,
                )
                status = "discovered" if is_rel else "skipped"
                record = UrlRecord(
                    url_id=f"{source_id}:{fetch_res.canonical_url}",
                    source_id=source_id,
                    canonical_url=fetch_res.canonical_url,
                    status=status,
                    depth=depth,
                    parent_url=parent_url,
                    title=target_url.split("/")[-1],
                    relevance=relevance_score,
                    type="pdf",
                    est_size=len(fetch_res.content),
                    etag=fetch_res.etag,
                    last_modified=fetch_res.last_modified,
                    reason="" if is_rel else "low_relevance",
                )
                self.db.upsert_url(record)
                if is_rel:
                    discovered_count += 1
                else:
                    skipped_count += 1
                continue

            # Parse HTML shallow metadata
            try:
                html_text = fetch_res.content.decode("utf-8", errors="replace")
            except Exception:
                html_text = ""

            parser = ShallowPageParser(base_url=fetch_res.canonical_url)
            try:
                parser.feed(html_text)
            except Exception:
                pass

            # Honor <link rel="canonical">
            effective_url = parser.canonical_url or fetch_res.canonical_url
            page_title = parser.get_title()

            relevance_score, is_rel = self.scorer.score(
                title=page_title,
                headings=parser.headings,
                meta_description=parser.meta_description,
                keywords=source.relevance.keywords,
                domain_terms=self.domain_terms,
                min_score=source.relevance.min_score,
            )

            status = "discovered" if is_rel else "skipped"
            record = UrlRecord(
                url_id=f"{source_id}:{effective_url}",
                source_id=source_id,
                canonical_url=effective_url,
                status=status,
                depth=depth,
                parent_url=parent_url,
                title=page_title,
                relevance=relevance_score,
                type="html",
                est_size=len(fetch_res.content),
                etag=fetch_res.etag,
                last_modified=fetch_res.last_modified,
                reason="" if is_rel else "low_relevance",
            )
            self.db.upsert_url(record)
            if is_rel:
                discovered_count += 1
            else:
                skipped_count += 1

            # Expand queue if depth < max_depth
            if depth < source.max_depth and is_rel:
                for child_link in parser.links:
                    if child_link not in visited_urls:
                        queue.append((child_link, depth + 1, effective_url))

        log_data_change(
            store="documents",
            operation="insert",
            count_before=0,
            count_after=discovered_count,
            affected_count=discovered_count,
            actor="cli",
            reason=f"Web discovery completed for source {source.name}",
            metadata={"source_id": source_id, "discovered": discovered_count, "skipped": skipped_count},
        )

        return {"discovered": discovered_count, "skipped": skipped_count}
