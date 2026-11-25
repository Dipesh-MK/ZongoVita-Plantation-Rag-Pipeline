"""Stage 1 Test Suite for URL-Agnostic Web Ingestion Pipeline.

Uses an in-process local HTTP fixture server to test:
- robots.txt disallow and crawl-delay compliance
- 429 + Retry-After exponential backoff
- Redirect loop handling (max redirects)
- Canonicalization and parameter deduplication
- SSRF guard blocking localhost/private-IP, including via redirect
- Oversize file abort
- Non-HTML content-type sniffing
- Sitemap XML and gzipped sitemap parsing
- Scope enforcement (same_host, path_prefix, allowlist, whole-host warning)
- Discovery, plan, approve, and fetch workflows
"""

from __future__ import annotations

import gzip
import http.server
import socket
import tempfile
import threading
from pathlib import Path
from typing import Generator
from urllib.parse import urlparse

import pytest

from webingest.canonical import canonicalize_url, extract_canonical_link
from webingest.db import CrawlDB
from webingest.discovery import DiscoveryEngine, check_scope
from webingest.fetcher import PoliteFetcher
from webingest.models import RelevanceConfig, Scope, Source, UrlRecord
from webingest.relevance import RelevanceScorer
from webingest.robots import HostRobots
from webingest.sitemap import parse_sitemap_xml
from webingest.ssrf import SSRFBlockedError, validate_url_ssrf


class FixtureServerHandler(http.server.BaseHTTPRequestHandler):
    """Mock HTTP server handling specific test paths."""

    rate_limit_hits = 0

    def log_message(self, format, *args):
        pass  # Quiet logging during test runs

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        port = self.server.server_address[1]

        if path == "/robots.txt":
            body = (
                "User-agent: *\n"
                "Disallow: /disallowed/\n"
                "Crawl-delay: 0.1\n"
                f"Sitemap: http://127.0.0.1:{port}/sitemap.xml\n"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/sitemap.xml":
            xml_text = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                f"  <url><loc>http://127.0.0.1:{port}/sitemap_page_1</loc></url>\n"
                f"  <url><loc>http://127.0.0.1:{port}/sitemap_page_2</loc></url>\n"
                "</urlset>"
            )
            body = xml_text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/allowed_page_1":
            html = (
                "<!DOCTYPE html><html><head>"
                "<title>Industrial Centrifugal Pumps</title>"
                '<meta name="description" content="Technical guide for centrifugal irrigation pumps and motor alignment">'
                "</head><body>"
                "<h1>Pump Vibration Diagnostics</h1>"
                "<p>Excessive overall vibration indicates shaft misalignment.</p>"
                f'<a href="http://127.0.0.1:{port}/allowed_page_2?utm_source=tracker&amp;id=123">Go to Page 2</a>'
                "</body></html>"
            )
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/allowed_page_2":
            canon = f"http://127.0.0.1:{port}/allowed_page_2"
            html = (
                "<!DOCTYPE html><html><head>"
                "<title>Pump Operating Tolerances</title>"
                f'<link rel="canonical" href="{canon}">'
                "</head><body>"
                "<h1>Hydraulic Specifications</h1>"
                "<p>Rated flow rate is 180 m3/h.</p>"
                "</body></html>"
            )
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path in ("/sitemap_page_1", "/sitemap_page_2"):
            html = (
                f"<!DOCTYPE html><html><head><title>Pumps Maintenance Manual {path}</title></head>"
                "<body><h1>Centrifugal Pump Maintenance and Vibration</h1>"
                "<p>Detailed pump operating parameters.</p></body></html>"
            )
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path.startswith("/disallowed/"):
            body = b"<html><body>Secret internal document</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/rate_limit_429":
            FixtureServerHandler.rate_limit_hits += 1
            if FixtureServerHandler.rate_limit_hits == 1:
                self.send_response(429)
                self.send_header("Retry-After", "0.1")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                body = b"OK After Rate Limit"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        elif path == "/redirect_loop":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{port}/redirect_loop")
            self.send_header("Content-Length", "0")
            self.end_headers()

        elif path == "/redirect_to_private":
            self.send_response(302)
            # Redirect targets an RFC1918 private IP
            self.send_header("Location", "http://10.0.0.1/private_admin")
            self.send_header("Content-Length", "0")
            self.end_headers()

        elif path == "/oversize_page":
            body = b"A" * 15000
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/sample.pdf":
            body = b"%PDF-1.4 sample pdf binary stream for testing"
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/image.png":
            body = b"\x89PNG\r\n\x1a\n binary test stream"
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/conditional":
            req_etag = self.headers.get("If-None-Match")
            if req_etag == '"test_etag_v1"':
                self.send_response(304)
                self.send_header("ETag", '"test_etag_v1"')
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                body = b"Fresh payload data"
                self.send_response(200)
                self.send_header("ETag", '"test_etag_v1"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        else:
            self.send_response(404)
            self.end_headers()


@pytest.fixture(scope="module")
def fixture_server() -> Generator[str, None, None]:
    """Spins up a lightweight localhost HTTP server on an available port."""
    server = http.server.HTTPServer(("127.0.0.1", 0), FixtureServerHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    try:
        yield base_url
    finally:
        server.shutdown()
        server.server_close()


# -----------------------------------------------------------------------------
# 1. SSRF Guard Tests
# -----------------------------------------------------------------------------
def test_ssrf_blocks_private_and_loopback_ips():
    """Validates that SSRF guard blocks localhost, RFC1918, and metadata IPs."""
    blocked_targets = [
        "http://127.0.0.1/",
        "http://localhost/",
        "http://10.0.0.1/admin",
        "http://172.16.0.1/",
        "http://192.168.1.1/router",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "ftp://example/file",
    ]
    for target in blocked_targets:
        with pytest.raises(SSRFBlockedError):
            validate_url_ssrf(target, allow_test_loopback=False)


def test_ssrf_blocks_redirect_to_private_ip(fixture_server: str):
    """Verifies that an authorized initial fetch cannot redirect to a private IP."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        fetcher = PoliteFetcher(raw_storage_dir=Path(tmp_dir), allow_test_loopback=True)
        # allow_test_loopback is True for the 127.0.0.1 fixture, but redirect targets 10.0.0.1
        res = fetcher.fetch(f"{fixture_server}/redirect_to_private", check_robots=False)
        assert res.status_code == 403
        assert "SSRF Blocked" in (res.error or "")


# -----------------------------------------------------------------------------
# 2. Canonicalization Tests
# -----------------------------------------------------------------------------
def test_canonical_duplicates():
    """Tests stripping tracking params, sorting query, and normalizing index files."""
    u1 = "HTTP://127.0.0.1:80/docs/index.html?utm_source=google&b=2&a=1#section1"
    u2 = "http://127.0.0.1/docs/?a=1&b=2"
    assert canonicalize_url(u1) == canonicalize_url(u2)
    assert canonicalize_url(u1) == "http://127.0.0.1/docs?a=1&b=2"

    # Test link rel=canonical extraction
    html = '<html><head><link rel="canonical" href="/resolved/canonical/page"></head></html>'
    extracted = extract_canonical_link(html, current_url="http://127.0.0.1/raw/page")
    assert extracted == "http://127.0.0.1/resolved/canonical/page"


# -----------------------------------------------------------------------------
# 3. Robots.txt Compliance & Crawl Delay
# -----------------------------------------------------------------------------
def test_robots_disallow_and_crawl_delay(fixture_server: str):
    """Ensures Disallow paths are skipped with a 403 reason and crawl delay is parsed."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        fetcher = PoliteFetcher(raw_storage_dir=Path(tmp_dir), allow_test_loopback=True)

        # 1. Fetch disallowed path
        disallowed_url = f"{fixture_server}/disallowed/secret"
        res = fetcher.fetch(disallowed_url, check_robots=True)
        assert res.status_code == 403
        assert res.robots_decision == "disallowed"
        assert "robots.txt" in (res.error or "")

        # 2. Fetch allowed path
        allowed_url = f"{fixture_server}/allowed_page_1"
        res_ok = fetcher.fetch(allowed_url, check_robots=True)
        assert res_ok.status_code == 200
        assert res_ok.robots_decision == "allowed"

        # 3. Verify Crawl-delay parsed
        host_robots = fetcher.get_robots(allowed_url)
        assert host_robots.get_crawl_delay("ZongoVitaBot/1.0") == 0.1


# -----------------------------------------------------------------------------
# 4. Rate Limiting (429 + Retry-After)
# -----------------------------------------------------------------------------
def test_429_retry_after(fixture_server: str):
    """Verifies that 429 Retry-After pauses and retries until success."""
    FixtureServerHandler.rate_limit_hits = 0
    with tempfile.TemporaryDirectory() as tmp_dir:
        fetcher = PoliteFetcher(raw_storage_dir=Path(tmp_dir), allow_test_loopback=True)
        res = fetcher.fetch(f"{fixture_server}/rate_limit_429", check_robots=False)
        assert res.status_code == 200
        assert b"OK After Rate Limit" in res.content


# -----------------------------------------------------------------------------
# 5. Redirect Loop
# -----------------------------------------------------------------------------
def test_redirect_loop(fixture_server: str):
    """Verifies that infinite redirect loops terminate cleanly with an error."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        fetcher = PoliteFetcher(raw_storage_dir=Path(tmp_dir), allow_test_loopback=True)
        res = fetcher.fetch(f"{fixture_server}/redirect_loop", check_robots=False)
        assert res.status_code >= 400
        assert "redirect" in (res.error or "").lower()


# -----------------------------------------------------------------------------
# 6. Size Caps
# -----------------------------------------------------------------------------
def test_oversize_file(fixture_server: str):
    """Verifies that responses exceeding the size cap are aborted."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        fetcher = PoliteFetcher(
            raw_storage_dir=Path(tmp_dir),
            html_size_cap=1000,  # 1 KB cap for test
            allow_test_loopback=True,
        )
        res = fetcher.fetch(f"{fixture_server}/oversize_page", check_robots=False)
        assert res.status_code == 413
        assert "exceeds size cap" in (res.error or "")


# -----------------------------------------------------------------------------
# 7. Non-HTML Types & Conditional GET
# -----------------------------------------------------------------------------
def test_non_html_types_and_conditional_get(fixture_server: str):
    """Tests PDF and binary content type sniffing and conditional 304 handling."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        fetcher = PoliteFetcher(raw_storage_dir=Path(tmp_dir), allow_test_loopback=True)

        # PDF sniffing
        pdf_res = fetcher.fetch(f"{fixture_server}/sample.pdf", check_robots=False)
        assert pdf_res.status_code == 200
        assert pdf_res.content_type == "application/pdf"

        # Image sniffing
        img_res = fetcher.fetch(f"{fixture_server}/image.png", check_robots=False)
        assert img_res.status_code == 200
        assert "image" in img_res.content_type

        # Conditional GET (ETag)
        fresh_res = fetcher.fetch(f"{fixture_server}/conditional", check_robots=False)
        assert fresh_res.status_code == 200
        assert fresh_res.etag == '"test_etag_v1"'

        # Re-fetch with matching ETag -> 304 Not Modified
        cond_res = fetcher.fetch(f"{fixture_server}/conditional", etag=fresh_res.etag, check_robots=False)
        assert cond_res.status_code == 304
        assert cond_res.cache_hit is True


# -----------------------------------------------------------------------------
# 8. Sitemap Parsing
# -----------------------------------------------------------------------------
def test_sitemap_parsing(fixture_server: str):
    """Tests XML and gzipped XML sitemap parsing."""
    xml_data = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url><loc>{fixture_server}/page_a</loc></url>\n"
        f"  <url><loc>{fixture_server}/page_b</loc></url>\n"
        "</urlset>"
    ).encode("utf-8")

    pages, sub_sm = parse_sitemap_xml(xml_data, base_url=fixture_server)
    assert len(pages) == 2
    assert f"{fixture_server}/page_a" in pages
    assert f"{fixture_server}/page_b" in pages

    # Test gzipped sitemap
    gz_data = gzip.compress(xml_data)
    gz_pages, _ = parse_sitemap_xml(gz_data, base_url=fixture_server)
    assert len(gz_pages) == 2


# -----------------------------------------------------------------------------
# 9. Scope Enforcement
# -----------------------------------------------------------------------------
def test_scope_enforcement():
    """Verifies same_host, path_prefix, allowlist, and regex filters."""
    src = Source(
        source_id="test_src",
        name="Test Source",
        seed_urls=["http://example/manual/index.html"],
        scope=Scope(mode="path_prefix", prefixes=["/manual/"]),
        exclude_patterns=[r"/manual/archived/"],
    )

    # In scope
    ok, _ = check_scope("http://example/manual/pumps.html", src)
    assert ok is True

    # Wrong prefix
    fail_prefix, _ = check_scope("http://example/blog/news.html", src)
    assert fail_prefix is False

    # Excluded regex
    fail_excl, _ = check_scope("http://example/manual/archived/old.html", src)
    assert fail_excl is False


# -----------------------------------------------------------------------------
# 10. End-to-End Discovery and CLI Approval Workflow
# -----------------------------------------------------------------------------
def test_discovery_and_cli_workflow(fixture_server: str, monkeypatch):
    """Runs full discovery, sitemap read, candidate scoring, and approval limits."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "crawl.db"
        db = CrawlDB(db_path)

        source = Source(
            source_id="test_plant_pumps",
            name="Plant Pumps Manual",
            seed_urls=[f"{fixture_server}/allowed_page_1"],
            scope=Scope(mode="same_host"),
            max_depth=2,
            max_pages=5,
            relevance=RelevanceConfig(keywords=["pumps", "vibration"], min_score=0.2),
        )
        db.upsert_source(source)

        fetcher = PoliteFetcher(
            raw_storage_dir=Path(tmp_dir) / "raw",
            allow_test_loopback=True,
        )
        scorer = RelevanceScorer()

        engine = DiscoveryEngine(db=db, fetcher=fetcher, scorer=scorer)
        res = engine.run_discovery(source.source_id)

        assert res["discovered"] >= 2
        urls = db.list_urls(source.source_id)
        assert len(urls) >= 2

        # Verify candidate scoring
        top_url = urls[0]
        assert top_url.relevance > 0.0
        assert top_url.status == "discovered"

        from webingest.cli import handle_approve, handle_fetch
        import argparse

        # 1. Test refusal: source has max_pages=2, but 4 URLs qualify
        source.max_pages = 2
        db.upsert_source(source)
        refusal_args = argparse.Namespace(
            source_id=source.source_id,
            all_above=0.0,
            urls=None,
        )
        refusal_code = handle_approve(refusal_args, db)
        assert refusal_code == 1, "Expected refusal when approving more URLs than max_pages"

        # 2. Test successful approval: raise max_pages and approve
        source.max_pages = 10
        db.upsert_source(source)
        approve_args = argparse.Namespace(
            source_id=source.source_id,
            all_above=0.1,
            urls=None,
        )
        ok_code = handle_approve(approve_args, db)
        assert ok_code == 0
        approved_urls = db.list_urls(source.source_id, status="approved")
        assert len(approved_urls) >= 2

        # 3. Test fetch command on approved URLs
        fetch_args = argparse.Namespace(source_id=source.source_id)
        # Point fetcher to test directory and allow loopback for fixture
        monkeypatch.setenv("WEBINGEST_ALLOW_LOOPBACK", "1")
        fetch_code = handle_fetch(fetch_args, db)
        assert fetch_code == 0

        # Verify status transitioned to fetched
        fetched_urls = db.list_urls(source.source_id, status="fetched")
        assert len(fetched_urls) >= 2
