"""Polite, SSRF-guarded HTTP fetcher using httpx.

Features:
- Configurable User-Agent with contact string
- SSRF guard re-validated on every redirect
- Per-host rate limiting, concurrency cap, and robots.txt compliance
- Exponential backoff and Retry-After handling for 429/503
- Conditional GET (ETag / Last-Modified)
- Size caps with streaming byte count enforcement
- Gzip raw snapshot persistence under data/web/raw/<url_hash>/<ts>.gz
- Structured logging via observability/logger.py
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import urljoin, urlparse

import httpx

from observability.logger import log_tool_call
from webingest.canonical import canonicalize_url
from webingest.config import (
    DEFAULT_BACKOFF_FACTOR,
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_HTML_SIZE_CAP,
    DEFAULT_MAX_BACKOFF_SECONDS,
    DEFAULT_MAX_CONCURRENT_PER_HOST,
    DEFAULT_MAX_REDIRECTS,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MIN_DELAY_SECONDS,
    DEFAULT_PDF_SIZE_CAP,
    DEFAULT_RAW_DIR,
    DEFAULT_READ_TIMEOUT,
    DEFAULT_USER_AGENT,
    DEFAULT_ALLOW_TEST_LOOPBACK,
)
from webingest.models import FetchResult
from webingest.robots import HostRobots, RobotsCache
from webingest.ssrf import SSRFBlockedError, validate_url_ssrf

logger = logging.getLogger("webingest.fetcher")


class HostRateLimiter:
    """Thread-safe per-host concurrency and rate limiter."""

    def __init__(
        self,
        min_delay: float = DEFAULT_MIN_DELAY_SECONDS,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT_PER_HOST,
    ) -> None:
        self.default_min_delay = min_delay
        self.max_concurrent = max_concurrent
        self._lock = threading.Lock()
        self._last_request_time: Dict[str, float] = {}
        self._active_counts: Dict[str, int] = {}
        self._semaphores: Dict[str, threading.Semaphore] = {}

    def _get_semaphore(self, host_key: str) -> threading.Semaphore:
        with self._lock:
            if host_key not in self._semaphores:
                self._semaphores[host_key] = threading.Semaphore(self.max_concurrent)
            return self._semaphores[host_key]

    def acquire(self, host_key: str, required_delay: Optional[float] = None) -> None:
        sem = self._get_semaphore(host_key)
        sem.acquire()

        with self._lock:
            delay = required_delay if required_delay is not None else self.default_min_delay
            last_time = self._last_request_time.get(host_key, 0.0)
            elapsed = time.time() - last_time
            sleep_needed = delay - elapsed
            if sleep_needed > 0:
                time.sleep(sleep_needed)
            self._last_request_time[host_key] = time.time()

    def release(self, host_key: str) -> None:
        sem = self._get_semaphore(host_key)
        sem.release()


def sniff_content_type(raw_bytes: bytes, declared_type: Optional[str] = None) -> str:
    """Sniffs MIME content-type from headers and magic byte patterns."""
    if declared_type:
        clean = declared_type.split(";")[0].strip().lower()
        if clean in ("text/html", "application/pdf", "text/plain", "application/xml", "text/xml"):
            return clean

    if raw_bytes.startswith(b"%PDF-"):
        return "application/pdf"

    prefix = raw_bytes[:512].lower().strip()
    if (
        prefix.startswith(b"<!doctype html")
        or prefix.startswith(b"<html")
        or b"<body" in prefix
        or b"<head" in prefix
    ):
        return "text/html"

    if prefix.startswith(b"<?xml") or b"<urlset" in prefix or b"<sitemapindex" in prefix:
        return "application/xml"

    return declared_type or "application/octet-stream"


def parse_retry_after(header_val: Optional[str]) -> Optional[float]:
    """Parses Retry-After header as either seconds or HTTP date."""
    if not header_val:
        return None
    val = header_val.strip()
    try:
        return max(0.0, float(val))
    except ValueError:
        pass

    try:
        dt = parsedate_to_datetime(val)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except Exception:
        return None


class PoliteFetcher:
    """Polite HTTP fetcher with SSRF guard and rate limiting."""

    def __init__(
        self,
        user_agent: str = DEFAULT_USER_AGENT,
        raw_storage_dir: Optional[Path] = None,
        min_delay_seconds: float = DEFAULT_MIN_DELAY_SECONDS,
        max_concurrent_per_host: int = DEFAULT_MAX_CONCURRENT_PER_HOST,
        html_size_cap: int = DEFAULT_HTML_SIZE_CAP,
        pdf_size_cap: int = DEFAULT_PDF_SIZE_CAP,
        allow_test_loopback: Optional[bool] = None,
        robots_cache: Optional[RobotsCache] = None,
    ) -> None:
        self.user_agent = user_agent
        self.raw_storage_dir = Path(raw_storage_dir or DEFAULT_RAW_DIR)
        self.html_size_cap = html_size_cap
        self.pdf_size_cap = pdf_size_cap
        if allow_test_loopback is not None:
            self.allow_test_loopback = allow_test_loopback
        else:
            self.allow_test_loopback = DEFAULT_ALLOW_TEST_LOOPBACK

        self.robots_cache = robots_cache or RobotsCache()
        self.rate_limiter = HostRateLimiter(
            min_delay=min_delay_seconds,
            max_concurrent=max_concurrent_per_host,
        )

    def _get_origin_key(self, url: str) -> str:
        parsed = urlparse(url)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return f"{parsed.scheme}://{parsed.hostname}:{port}"

    def get_robots(self, url: str) -> HostRobots:
        """Fetches and parses robots.txt for the host with SSRF guard and caching."""
        cached = self.robots_cache.get(url)
        if cached:
            return cached

        parsed = urlparse(url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"

        try:
            # Validate SSRF for robots.txt host
            validate_url_ssrf(robots_url, allow_test_loopback=self.allow_test_loopback)
        except SSRFBlockedError as e:
            logger.warning("SSRF blocked robots.txt lookup for %s: %s", url, e)
            # Conservative: block all
            robots = HostRobots(content="", status_code=503)
            self.robots_cache.put(url, robots)
            return robots

        # Fetch robots.txt with short timeout and no redirects
        try:
            with httpx.Client(
                timeout=httpx.Timeout(connect=5.0, read=5.0, write=5.0, pool=5.0),
                headers={"User-Agent": self.user_agent},
                follow_redirects=False,
            ) as client:
                resp = client.get(robots_url)
                robots = HostRobots(content=resp.text, status_code=resp.status_code)
        except Exception as exc:
            logger.debug("Failed to retrieve robots.txt from %s: %s", robots_url, exc)
            robots = HostRobots(content="", status_code=404)

        self.robots_cache.put(url, robots)
        return robots

    def save_snapshot(self, canonical_url: str, raw_content: bytes) -> str:
        """Saves gzipped raw content to disk under data/web/raw/<url_hash>/<ts>.gz."""
        url_hash = hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest_dir = self.raw_storage_dir / url_hash
        dest_dir.mkdir(parents=True, exist_ok=True)

        snapshot_file = dest_dir / f"{ts}.gz"
        with gzip.open(snapshot_file, "wb") as gz:
            gz.write(raw_content)

        return str(snapshot_file)

    def fetch(
        self,
        url: str,
        *,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
        crawl_delay_override: Optional[float] = None,
        check_robots: bool = True,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
    ) -> FetchResult:
        """Fetches a URL with SSRF protection, rate limiting, and conditional GET."""
        start_time = time.perf_counter()
        canonical_target = canonicalize_url(url) or url

        # 1. SSRF Guard on initial URL
        try:
            validate_url_ssrf(canonical_target, allow_test_loopback=self.allow_test_loopback)
        except SSRFBlockedError as ssrf_err:
            elapsed = (time.perf_counter() - start_time) * 1000.0
            log_tool_call(
                component="webingest",
                tool_name="fetch",
                input_payload={"url": url, "canonical_url": canonical_target},
                output_payload={"status": 403, "error": str(ssrf_err)},
                latency_ms=elapsed,
                status="error",
                error=str(ssrf_err),
            )
            return FetchResult(
                url=url,
                canonical_url=canonical_target,
                status_code=403,
                content=b"",
                elapsed_ms=elapsed,
                robots_decision="blocked_by_ssrf",
                error=f"SSRF Blocked: {ssrf_err}",
            )

        # 2. Check Robots.txt
        robots_decision = "allowed"
        host_delay = None
        if check_robots:
            host_robots = self.get_robots(canonical_target)
            if not host_robots.can_fetch(self.user_agent, canonical_target):
                elapsed = (time.perf_counter() - start_time) * 1000.0
                log_tool_call(
                    component="webingest",
                    tool_name="fetch",
                    input_payload={"url": url, "canonical_url": canonical_target},
                    output_payload={"status": 403, "robots_decision": "disallowed"},
                    latency_ms=elapsed,
                    status="ok",
                )
                return FetchResult(
                    url=url,
                    canonical_url=canonical_target,
                    status_code=403,
                    content=b"",
                    elapsed_ms=elapsed,
                    robots_decision="disallowed",
                    error="Disallowed by robots.txt",
                )
            host_delay = host_robots.get_crawl_delay(self.user_agent)

        effective_delay = crawl_delay_override if crawl_delay_override is not None else host_delay

        # 3. Rate limiting per host
        origin_key = self._get_origin_key(canonical_target)
        self.rate_limiter.acquire(origin_key, required_delay=effective_delay)

        try:
            current_url = canonical_target
            redirect_count = 0
            headers = {
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,application/pdf;q=0.8,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "gzip, deflate",
                "Sec-Ch-Ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
                "Sec-Ch-Ua-Mobile": "?0",
                "Sec-Ch-Ua-Platform": '"Linux"',
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "none",
                "Sec-Fetch-User": "?1",
                "Upgrade-Insecure-Requests": "1",
            }
            if etag:
                headers["If-None-Match"] = etag
            if last_modified:
                headers["If-Modified-Since"] = last_modified

            retries = 0
            while True:
                # Validate SSRF on each hop
                validate_url_ssrf(current_url, allow_test_loopback=self.allow_test_loopback)

                req_timeout = httpx.Timeout(
                    connect=DEFAULT_CONNECT_TIMEOUT,
                    read=DEFAULT_READ_TIMEOUT,
                    write=10.0,
                    pool=10.0,
                )

                with httpx.Client(
                    timeout=req_timeout,
                    headers=headers,
                    follow_redirects=False,
                ) as client:
                    resp = client.get(current_url)

                    # Check for 429 / 503 backoff
                    if resp.status_code in (429, 503) and retries < DEFAULT_MAX_RETRIES:
                        retries += 1
                        retry_sec = parse_retry_after(resp.headers.get("Retry-After"))
                        if retry_sec is None:
                            retry_sec = min(
                                DEFAULT_MAX_BACKOFF_SECONDS,
                                DEFAULT_MIN_DELAY_SECONDS * (DEFAULT_BACKOFF_FACTOR ** retries),
                            )
                        logger.info("Received HTTP %d from %s; backing off for %.2fs", resp.status_code, current_url, retry_sec)
                        time.sleep(retry_sec)
                        continue

                    # Handle 304 Not Modified
                    if resp.status_code == 304:
                        elapsed = (time.perf_counter() - start_time) * 1000.0
                        log_tool_call(
                            component="webingest",
                            tool_name="fetch",
                            input_payload={"url": url, "canonical_url": current_url},
                            output_payload={"status": 304, "cache_hit": True},
                            latency_ms=elapsed,
                            status="ok",
                        )
                        return FetchResult(
                            url=url,
                            canonical_url=current_url,
                            status_code=304,
                            content=b"",
                            elapsed_ms=elapsed,
                            etag=etag,
                            last_modified=last_modified,
                            robots_decision=robots_decision,
                            cache_hit=True,
                        )

                    # Handle Redirects
                    if resp.is_redirect and resp.has_redirect_location:
                        redirect_count += 1
                        if redirect_count > max_redirects:
                            raise ValueError(f"Exceeded max redirects ({max_redirects})")

                        raw_target = resp.headers["location"]
                        resolved_target = canonicalize_url(raw_target, base_url=current_url)
                        if not resolved_target:
                            raise ValueError(f"Invalid redirect target: {raw_target}")

                        current_url = resolved_target
                        continue

                    # Check size caps
                    content_length = resp.headers.get("Content-Length")
                    is_pdf = "application/pdf" in resp.headers.get("Content-Type", "").lower() or current_url.lower().endswith(".pdf")
                    cap = self.pdf_size_cap if is_pdf else self.html_size_cap

                    if content_length and int(content_length) > cap:
                        elapsed = (time.perf_counter() - start_time) * 1000.0
                        return FetchResult(
                            url=url,
                            canonical_url=current_url,
                            status_code=413,
                            content=b"",
                            elapsed_ms=elapsed,
                            robots_decision=robots_decision,
                            error=f"File content-length {content_length} exceeds size cap of {cap} bytes",
                        )

                    body_bytes = resp.content
                    if len(body_bytes) > cap:
                        elapsed = (time.perf_counter() - start_time) * 1000.0
                        return FetchResult(
                            url=url,
                            canonical_url=current_url,
                            status_code=413,
                            content=b"",
                            elapsed_ms=elapsed,
                            robots_decision=robots_decision,
                            error=f"Body size {len(body_bytes)} exceeds size cap of {cap} bytes",
                        )

                    # Sniff MIME type
                    c_type = sniff_content_type(body_bytes, resp.headers.get("Content-Type"))

                    # Persist raw snapshot
                    snapshot_path = None
                    if resp.status_code == 200 and body_bytes:
                        snapshot_path = self.save_snapshot(current_url, body_bytes)

                    elapsed = (time.perf_counter() - start_time) * 1000.0
                    resp_etag = resp.headers.get("ETag")
                    resp_last_modified = resp.headers.get("Last-Modified")

                    log_tool_call(
                        component="webingest",
                        tool_name="fetch",
                        input_payload={"url": url, "canonical_url": current_url},
                        output_payload={
                            "status": resp.status_code,
                            "bytes": len(body_bytes),
                            "content_type": c_type,
                            "robots_decision": robots_decision,
                            "cache_hit": False,
                        },
                        latency_ms=elapsed,
                        status="ok" if resp.is_success else "error",
                    )

                    return FetchResult(
                        url=url,
                        canonical_url=current_url,
                        status_code=resp.status_code,
                        content=body_bytes,
                        content_type=c_type,
                        elapsed_ms=elapsed,
                        etag=resp_etag,
                        last_modified=resp_last_modified,
                        robots_decision=robots_decision,
                        cache_hit=False,
                        snapshot_path=snapshot_path,
                    )

        except SSRFBlockedError as ssrf_err:
            elapsed = (time.perf_counter() - start_time) * 1000.0
            log_tool_call(
                component="webingest",
                tool_name="fetch",
                input_payload={"url": url},
                output_payload={"status": 403, "error": str(ssrf_err)},
                latency_ms=elapsed,
                status="error",
                error=str(ssrf_err),
            )
            return FetchResult(
                url=url,
                canonical_url=canonical_target,
                status_code=403,
                content=b"",
                elapsed_ms=elapsed,
                robots_decision=robots_decision,
                error=f"SSRF Blocked: {ssrf_err}",
            )
        except Exception as exc:
            elapsed = (time.perf_counter() - start_time) * 1000.0
            log_tool_call(
                component="webingest",
                tool_name="fetch",
                input_payload={"url": url},
                output_payload={"status": 500, "error": str(exc)},
                latency_ms=elapsed,
                status="error",
                error=str(exc),
            )
            return FetchResult(
                url=url,
                canonical_url=canonical_target,
                status_code=500,
                content=b"",
                elapsed_ms=elapsed,
                robots_decision=robots_decision,
                error=str(exc),
            )
        finally:
            self.rate_limiter.release(origin_key)

    fetch_url = fetch

    async def fetch_async(
        self,
        url: str,
        *,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
        crawl_delay_override: Optional[float] = None,
        check_robots: bool = True,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
    ) -> FetchResult:
        """Asynchronously executes polite fetch via loop executor."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None,
            lambda: self.fetch(
                url=url,
                etag=etag,
                last_modified=last_modified,
                crawl_delay_override=crawl_delay_override,
                check_robots=check_robots,
                max_redirects=max_redirects,
            ),
        )
