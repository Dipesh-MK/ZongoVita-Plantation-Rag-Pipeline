"""CrawlerBackend interface and implementations (Crawl4AIBackend, FakeBackend).

Features:
- Normalized Page output (url, title, markdown, status_code, content_type, links, metadata, fetched_at).
- Strict robots.txt politeness and per-host concurrency enforcement.
- Scope control: include/exclude path regexes, max_depth, max_pages limit, same-host filter.
- Clean fallback to polite HTTP/2 engine if Crawl4AI worker dependencies are uninitialized.
- FakeBackend for deterministic, offline unit and integration tests using https://*.example.test URLs.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
import logging
import re
from typing import Any, AsyncGenerator, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse

from webingest.config import DEFAULT_ALLOW_TEST_LOOPBACK
from webingest.canonical import canonicalize_url
from webingest.fetcher import PoliteFetcher
from webingest.extractor import extract_content
from webingest.models import FetchResult, Page, Source, utc_now_iso
from webingest.robots import RobotsCache
from webingest.ssrf import validate_url_ssrf, SSRFBlockedError

logger = logging.getLogger("webingest.crawler_backend")


def derive_default_include_paths(seed_url: str) -> List[str]:
    """Derives default include regex pattern from a seed URL's path prefix.

    Examples:
    - https://example.test/a/b/ -> ['/a/b/.*']
    - https://example.test/docs -> ['/docs/.*']
    - https://example.test/ or https://example.test -> ['.*']
    """
    parsed = urlparse(seed_url)
    path = parsed.path.rstrip("/")
    if not path:
        return [".*"]
    escaped = re.escape(path)
    return [f"{escaped}/.*|{escaped}$"]


class CrawlerBackend(ABC):
    """Abstract interface for all web crawling backends."""

    @abstractmethod
    async def fetch_page(self, url: str, **kwargs) -> Optional[Page]:
        """Fetches and extracts a single page."""
        pass

    @abstractmethod
    async def crawl(
        self,
        seed_url: str,
        max_depth: int = 3,
        limit: int = 100,
        include_paths: Optional[List[str]] = None,
        exclude_paths: Optional[List[str]] = None,
        allow_hosts: Optional[List[str]] = None,
        **kwargs,
    ) -> AsyncGenerator[Page, None]:
        """Crawls starting at seed_url up to max_depth and limit pages."""
        pass


class FakeBackend(CrawlerBackend):
    """In-memory mock crawler backend for unit and integration testing.

    Operates completely offline with zero network calls.
    Fixtures use https://*.example.test URLs.
    """

    def __init__(self) -> None:
        self._pages: Dict[str, Page] = {}
        self._robots_disallowed: Set[str] = set()

    def set_page(self, page: Page) -> None:
        """Registers a mock page response."""
        canon = canonicalize_url(page.url)
        self._pages[canon] = page

    def add_page(
        self,
        url: str,
        title: str,
        markdown: str,
        links: Optional[List[str]] = None,
        status_code: int = 200,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Page:
        canon = canonicalize_url(url)
        page = Page(
            url=canon,
            title=title,
            markdown=markdown,
            status_code=status_code,
            links=links or [],
            metadata=metadata or {},
            raw_length=len(markdown),
            fit_length=len(markdown),
            filter_used="fake",
        )
        self._pages[canon] = page
        return page

    def disallow_robots(self, url_prefix: str) -> None:
        self._robots_disallowed.add(url_prefix)

    async def fetch_page(self, url: str, **kwargs) -> Optional[Page]:
        canon = canonicalize_url(url)
        for dis in self._robots_disallowed:
            if canon.startswith(dis):
                logger.info("FakeBackend: robots disallowed %s", canon)
                return None
        return self._pages.get(canon)

    async def crawl(
        self,
        seed_url: str,
        max_depth: int = 3,
        limit: int = 100,
        include_paths: Optional[List[str]] = None,
        exclude_paths: Optional[List[str]] = None,
        allow_hosts: Optional[List[str]] = None,
        **kwargs,
    ) -> AsyncGenerator[Page, None]:
        canon_seed = canonicalize_url(seed_url)
        seed_host = urlparse(canon_seed).netloc.lower()
        allowed = set(allow_hosts or [seed_host])
        allowed.add(seed_host)

        incl_regexes = [re.compile(p) for p in (include_paths or [".*"])]
        excl_regexes = [re.compile(p) for p in (exclude_paths or [])]

        visited: Set[str] = set()
        queue: List[Tuple[str, int]] = [(canon_seed, 0)]
        yielded_count = 0

        while queue and yielded_count < limit:
            curr_url, depth = queue.pop(0)
            if curr_url in visited:
                continue
            visited.add(curr_url)

            # Robots check
            if any(curr_url.startswith(dis) for dis in self._robots_disallowed):
                continue

            page = self._pages.get(curr_url)
            if not page:
                continue

            yield page
            yielded_count += 1

            if depth < max_depth:
                for link in page.links:
                    canon_link = canonicalize_url(link)
                    parsed_link = urlparse(canon_link)

                    # Same-host / allowlist check
                    if parsed_link.netloc.lower() not in allowed:
                        continue

                    # Path filters
                    path = parsed_link.path
                    if excl_regexes and any(rx.search(path) for rx in excl_regexes):
                        continue
                    if incl_regexes and not any(rx.search(path) for rx in incl_regexes):
                        continue

                    if canon_link not in visited:
                        queue.append((canon_link, depth + 1))


class Crawl4AIBackend(CrawlerBackend):
    """Production crawler backend integrating Crawl4AI with native polite fallback."""

    def __init__(
        self,
        politeness_delay: float = 2.0,
        max_concurrent: int = 2,
        allow_test_loopback: Optional[bool] = None,
    ) -> None:
        self.politeness_delay = politeness_delay
        self.max_concurrent = max_concurrent
        self.allow_test_loopback = (
            allow_test_loopback
            if allow_test_loopback is not None
            else DEFAULT_ALLOW_TEST_LOOPBACK
        )
        self.robots_cache = RobotsCache()
        self._fetcher = PoliteFetcher(allow_test_loopback=self.allow_test_loopback)

    async def fetch_page(self, url: str, **kwargs) -> Optional[Page]:
        """Fetches a page using Crawl4AI if available, else uses polite HTTP/2 engine."""
        canon = canonicalize_url(url)
        try:
            validate_url_ssrf(canon, allow_test_loopback=DEFAULT_ALLOW_TEST_LOOPBACK)
        except SSRFBlockedError as e:
            logger.warning("SSRF blocked for %s: %s", canon, e)
            return None

        # Check robots.txt
        host = urlparse(canon).netloc
        host_robots = self.robots_cache.get(host)
        if host_robots and not host_robots.is_allowed(canon):
            logger.info("robots.txt disallowed: %s", canon)
            return None

        # Try native crawl4ai if installed
        try:
            from crawl4ai import AsyncWebCrawler, CrawlerRunConfig  # type: ignore

            async with AsyncWebCrawler() as crawler:
                config = CrawlerRunConfig(word_count_threshold=10)
                res = await crawler.arun(url=canon, config=config)
                if res.success:
                    raw_md = getattr(res, "markdown", "") or ""
                    fit_md = getattr(res.markdown, "fit_markdown", None) or getattr(res, "fit_markdown", None) or raw_md
                    links = []
                    if hasattr(res, "links"):
                        raw_links = res.links.get("internal", []) if isinstance(res.links, dict) else res.links
                        for l in raw_links:
                            href = l.get("href") if isinstance(l, dict) else str(l)
                            if href:
                                links.append(urljoin(canon, href))

                    return Page(
                        url=canon,
                        title=getattr(res, "title", "") or "",
                        markdown=fit_md or raw_md,
                        status_code=getattr(res, "status_code", 200) or 200,
                        links=links,
                        metadata=getattr(res, "metadata", {}) or {},
                        raw_length=len(raw_md),
                        fit_length=len(fit_md),
                        filter_used="crawl4ai_fit",
                    )
        except (ImportError, Exception) as exc:
            logger.debug("Crawl4AI execution deferred to polite engine (%s)", exc)

        # Resilient polite fallback using httpx + trafilatura
        fetch_res: FetchResult = await self._fetcher.fetch_async(canon)
        if fetch_res.status_code != 200 or not fetch_res.content:
            return None

        content_type = fetch_res.content_type.lower()
        if "pdf" in content_type:
            return Page(
                url=canon,
                title="PDF Document",
                markdown="",
                status_code=fetch_res.status_code,
                content_type="application/pdf",
                metadata={"is_pdf": True, "size": len(fetch_res.content)},
                raw_length=len(fetch_res.content),
                fit_length=0,
                filter_used="pdf_binary",
            )

        html_text = fetch_res.content.decode("utf-8", errors="replace")
        extracted = extract_content(html_text, canon)
        md = extracted.markdown or ""

        return Page(
            url=canon,
            title=extracted.title or "",
            markdown=md,
            status_code=fetch_res.status_code,
            content_type=fetch_res.content_type,
            links=extracted.links or [],
            metadata={
                "h1": extracted.h1,
                "dates": extracted.dates,
                "doc_status": extracted.doc_status,
                "doc_class": extracted.doc_class,
                "tables_count": len(extracted.tables),
                "injection_suspect": extracted.injection_suspect,
            },
            raw_length=len(html_text),
            fit_length=len(md),
            filter_used="trafilatura_clean",
        )

    async def crawl(
        self,
        seed_url: str,
        max_depth: int = 3,
        limit: int = 100,
        include_paths: Optional[List[str]] = None,
        exclude_paths: Optional[List[str]] = None,
        allow_hosts: Optional[List[str]] = None,
        **kwargs,
    ) -> AsyncGenerator[Page, None]:
        canon_seed = canonicalize_url(seed_url)
        seed_host = urlparse(canon_seed).netloc.lower()
        allowed = set(allow_hosts or [seed_host])
        allowed.add(seed_host)

        incl_regexes = [re.compile(p) for p in (include_paths or [".*"])]
        excl_regexes = [re.compile(p) for p in (exclude_paths or [])]

        visited: Set[str] = set()
        queue: List[Tuple[str, int]] = [(canon_seed, 0)]
        yielded_count = 0

        while queue and yielded_count < limit:
            curr_url, depth = queue.pop(0)
            if curr_url in visited:
                continue
            visited.add(curr_url)

            try:
                page = await self.fetch_page(curr_url)
            except Exception as exc:
                logger.warning("Error fetching %s: %s (skipping page)", curr_url, exc)
                continue

            if not page or page.status_code != 200:
                continue

            yield page
            yielded_count += 1

            # Politeness delay
            await asyncio.sleep(self.politeness_delay)

            if depth < max_depth:
                for link in page.links:
                    try:
                        canon_link = canonicalize_url(link)
                        if not canon_link:
                            continue
                        parsed_link = urlparse(canon_link)

                        # Same host or allowlisted
                        if parsed_link.netloc.lower() not in allowed:
                            continue

                        path = parsed_link.path
                        if excl_regexes and any(rx.search(path) for rx in excl_regexes):
                            continue
                        if incl_regexes and not any(rx.search(path) for rx in incl_regexes):
                            continue

                        if canon_link not in visited:
                            queue.append((canon_link, depth + 1))
                    except Exception as link_err:
                        logger.debug("Skipping malformed link %s: %s", link, link_err)
                        continue
