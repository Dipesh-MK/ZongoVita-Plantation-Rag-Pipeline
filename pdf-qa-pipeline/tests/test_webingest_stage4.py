"""Stage 4 Test Suite: Refresh change detection, conditional GET (304), content diff, and web sources."""

import hashlib
import http.server
import json
import os
import socketserver
import threading
from pathlib import Path
from typing import Generator
import pytest

from retrieval.embedder import Embedder
from retrieval.vector_store import VectorStore
from review.db import ReviewDB
from review.service import ReviewService
from storage.models import Chunk
from webingest.chunker import WebChunker
from webingest.db import CrawlDB
from webingest.diff import ChunkDiffResult, diff_chunks
from webingest.extractor import WebExtractor
from webingest.fetcher import PoliteFetcher
from webingest.models import RelevanceConfig, Scope, Source, UrlRecord
from webingest.refresher import WebRefresher


class MockRefreshHandler(http.server.BaseHTTPRequestHandler):
    """Fixture HTTP server simulating conditional GET and modified page payloads."""

    etag_val = '"v1-hash"'
    last_mod_val = "Thu, 01 Jan 2026 00:00:00 GMT"
    page_body = b"<html><body><h1>Title</h1><h2>Section</h2><p>Initial content text.</p></body></html>"

    def do_GET(self) -> None:
        if self.path == "/robots.txt":
            body = b"User-agent: *\nAllow: /\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # Check If-None-Match
        req_etag = self.headers.get("If-None-Match")
        if req_etag and req_etag.strip() == self.etag_val:
            self.send_response(304)
            self.send_header("ETag", self.etag_val)
            self.end_headers()
            return

        # Check If-Modified-Since
        req_ims = self.headers.get("If-Modified-Since")
        if req_ims and req_ims.strip() == self.last_mod_val:
            self.send_response(304)
            self.send_header("Last-Modified", self.last_mod_val)
            self.end_headers()
            return

        # Return 200 with current body
        body = self.page_body
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("ETag", self.etag_val)
        self.send_header("Last-Modified", self.last_mod_val)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def fixture_server() -> Generator[str, None, None]:
    """Runs local test fixture server."""
    os.environ["WEBINGEST_ALLOW_LOOPBACK"] = "1"
    server = socketserver.TCPServer(("127.0.0.1", 0), MockRefreshHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    try:
        yield base_url
    finally:
        server.shutdown()
        server.server_close()


def test_chunk_diff_unit():
    """Validates chunk-level diffing detection for added, deleted, modified, and unchanged."""
    c1 = Chunk(
        chunk_id="chk_1",
        doc_id="src1",
        page=1,
        content="Intro section original text.",
        heading_anchor="intro",
        section_path="Title > Intro",
    )
    c2 = Chunk(
        chunk_id="chk_2",
        doc_id="src1",
        page=1,
        content="Safety procedures original text.",
        heading_anchor="safety",
        section_path="Title > Safety",
    )
    c3 = Chunk(
        chunk_id="chk_3",
        doc_id="src1",
        page=1,
        content="Operational procedures text.",
        heading_anchor="operations",
        section_path="Title > Operations",
    )

    # 1. Unchanged
    res_same = diff_chunks([c1, c2], [c1, c2])
    assert len(res_same.unchanged_chunks) == 2
    assert len(res_same.added_chunks) == 0
    assert len(res_same.modified_chunks) == 0
    assert len(res_same.deleted_chunks) == 0
    assert res_same.summary == "No chunk changes"

    # 2. Modified (c2 content changes)
    c2_mod = c2.model_copy()
    c2_mod.content = "Safety procedures updated with goggles rule."
    c2_mod.content_hash = hashlib.sha256(c2_mod.content.encode("utf-8")).hexdigest()

    res_mod = diff_chunks([c1, c2], [c1, c2_mod])
    assert len(res_mod.unchanged_chunks) == 1
    assert len(res_mod.modified_chunks) == 1
    assert res_mod.summary == "~1 modified"

    # 3. Added and Deleted (c3 added, c2 deleted)
    res_add_del = diff_chunks([c1, c2], [c1, c3])
    assert len(res_add_del.unchanged_chunks) == 1
    assert len(res_add_del.added_chunks) == 1
    assert len(res_add_del.deleted_chunks) == 1
    assert "+1 chunks, -1 chunks" in res_add_del.summary

    # 4. Combo: 1 added, 1 deleted, 1 modified
    res_combo = diff_chunks([c1, c2, c3], [c1, c2_mod, Chunk(
        chunk_id="chk_4",
        doc_id="src1",
        page=1,
        content="New Maintenance section.",
        heading_anchor="maintenance",
        section_path="Title > Maintenance",
    )])
    assert len(res_combo.unchanged_chunks) == 1
    assert len(res_combo.modified_chunks) == 1
    assert len(res_combo.added_chunks) == 1
    assert len(res_combo.deleted_chunks) == 1
    assert "+1 chunks, -1 chunks, ~1 modified" == res_combo.summary


def test_conditional_get_304(tmp_path: Path, fixture_server: str):
    """4.1 Conditional GET re-fetch: when ETag matches, server returns 304 and no re-chunking occurs."""
    db = CrawlDB(tmp_path / "crawl.db")
    source = Source(
        source_id="src_304",
        name="Test 304 Source",
        seed_urls=[f"{fixture_server}/page.html"],
        refresh_days=0,
    )
    db.upsert_source(source)

    target_url = f"{fixture_server}/page.html"
    url_rec = UrlRecord(
        url_id="u_304",
        source_id="src_304",
        canonical_url=target_url,
        status="fetched",
        etag='"v1-hash"',
        last_modified="Thu, 01 Jan 2026 00:00:00 GMT",
        content_hash="some_hash",
        fetched_at="2026-01-01T00:00:00+00:00",
    )
    db.upsert_url(url_rec)

    fetcher = PoliteFetcher(allow_test_loopback=True)
    refresher = WebRefresher(crawl_db=db, fetcher=fetcher)

    # Perform refresh
    res = refresher.refresh_url(url_rec, source=source, force=True)
    assert res.status == "not_modified"
    assert res.http_status == 304

    # Verify last_checked updated
    updated_rec = db.get_url("u_304")
    assert updated_rec is not None
    assert updated_rec.last_checked is not None


def test_unchanged_content_hash_shortcut(tmp_path: Path, fixture_server: str):
    """4.2 Content diff: when 200 returned but content_hash is identical, update timestamps and skip re-chunking."""
    body_bytes = b"<html><body><h1>Guide</h1><h2>Chapter</h2><p>Identical text.</p></body></html>"
    body_hash = hashlib.sha256(body_bytes).hexdigest()

    MockRefreshHandler.etag_val = '"v-diff-etag"'  # Force 200 from server
    MockRefreshHandler.page_body = body_bytes

    db = CrawlDB(tmp_path / "crawl.db")
    source = Source(
        source_id="src_same_hash",
        name="Test Same Hash Source",
        seed_urls=[f"{fixture_server}/same.html"],
        refresh_days=0,
    )
    db.upsert_source(source)

    target_url = f"{fixture_server}/same.html"
    url_rec = UrlRecord(
        url_id="u_same",
        source_id="src_same_hash",
        canonical_url=target_url,
        status="fetched",
        etag='"old-etag"',
        content_hash=body_hash,  # Existing content_hash matches server body
        fetched_at="2026-01-01T00:00:00+00:00",
    )
    db.upsert_url(url_rec)

    fetcher = PoliteFetcher(allow_test_loopback=True)
    refresher = WebRefresher(crawl_db=db, fetcher=fetcher)

    res = refresher.refresh_url(url_rec, source=source, force=True)
    assert res.status == "unchanged"
    assert res.http_status == 200

    # Review DB should have 0 items created
    review_db = ReviewDB(tmp_path / "review.db")
    items = review_db.list_review_items()
    assert len(items) == 0


def test_modified_page_diff_and_version_lifecycle(tmp_path: Path, fixture_server: str):
    """4.2 & 4.3 Modified page stages v2 with diff summary while v1 stays active until approved."""
    # Step 1: Initial Page v1
    v1_body = b"""
    <html>
      <head><title>Machinery Operating Guide</title></head>
      <body>
        <h1>Machinery Operating Guide</h1>
        <h2>Safety Instructions</h2>
        <p>Operators must wear safety glasses at all times in the milling area.</p>
        <h2>Operation Protocol</h2>
        <p>Rotate lever A clockwise to engage feed mechanism.</p>
      </body>
    </html>
    """
    MockRefreshHandler.etag_val = '"v1-etag"'
    MockRefreshHandler.page_body = v1_body

    crawl_db = CrawlDB(tmp_path / "crawl.db")
    review_db = ReviewDB(tmp_path / "review.db")
    vector_store = VectorStore(
        path=tmp_path / "qdrant",
        collection_name=f"test_stage4_{tmp_path.name}",
    )
    embedder = Embedder()
    review_svc = ReviewService(db=review_db, vector_store=vector_store, embedder=embedder)

    target_url = f"{fixture_server}/operating-guide.html"
    source = Source(
        source_id="src_operating",
        name="Operating Guide Source",
        seed_urls=[target_url],
        refresh_days=0,
    )
    crawl_db.upsert_source(source)

    # Ingest v1 initial page
    extractor = WebExtractor()
    chunker = WebChunker()
    fetcher = PoliteFetcher(allow_test_loopback=True)

    page_v1 = extractor.extract(v1_body, url=target_url, etag='"v1-etag"')
    chunks_v1 = chunker.chunk_page(page_v1, source_id="src_operating")

    # Queue and approve v1
    item_v1 = review_svc.queue_page(page_v1, chunks_v1, source_id="src_operating", version=1)
    review_svc.approve_item(item_v1.item_id)

    # Initial check: v1 chunks active in vector store
    v1_results = vector_store.search(embedder.encode_query("safety glasses milling"), k=5)
    assert len(v1_results) > 0
    assert any("safety glasses" in r.get("content", "").lower() for r in v1_results)

    # Save url record in CrawlDB
    url_rec = UrlRecord(
        url_id="u_guide",
        source_id="src_operating",
        canonical_url=target_url,
        status="fetched",
        etag='"v1-etag"',
        content_hash=page_v1.content_hash,
        fetched_at="2026-01-01T00:00:00+00:00",
    )
    crawl_db.upsert_url(url_rec)

    # Step 2: Update Server to v2
    # Modified: Safety Instructions updated (added ear protection)
    # Deleted: Operation Protocol removed
    # Added: Emergency Stop section added
    v2_body = b"""
    <html>
      <head><title>Machinery Operating Guide</title></head>
      <body>
        <h1>Machinery Operating Guide</h1>
        <h2>Safety Instructions</h2>
        <p>Operators must wear safety glasses and ear protection at all times in the milling area.</p>
        <h2>Emergency Stop</h2>
        <p>Hit the red mushroom button to instantly halt all moving parts.</p>
      </body>
    </html>
    """
    MockRefreshHandler.etag_val = '"v2-etag"'
    MockRefreshHandler.page_body = v2_body

    refresher = WebRefresher(
        crawl_db=crawl_db,
        fetcher=fetcher,
        extractor=extractor,
        chunker=chunker,
        review_service=review_svc,
    )

    # Run refresh
    res_v2 = refresher.refresh_url(url_rec, source=source, force=True)
    assert res_v2.status == "modified"
    assert res_v2.diff_summary is not None
    # Summary should reflect changes: +1 chunks, -1 chunks, ~1 modified
    assert "+1 chunks" in res_v2.diff_summary
    assert "-1 chunks" in res_v2.diff_summary
    assert "~1 modified" in res_v2.diff_summary

    # Step 3: Verify Versioning & Staging Invariants
    # A new review item (version 2) is created with status "pending"
    latest_item = review_db.get_latest_item_for_url(target_url)
    assert latest_item is not None
    assert latest_item.version == 2
    assert latest_item.status == "pending"
    assert latest_item.diff_summary == res_v2.diff_summary

    # CRITICAL: Old verified v1 chunks MUST still remain active in VectorStore!
    pre_approval_search = vector_store.search(embedder.encode_query("lever A clockwise"), k=5)
    assert len(pre_approval_search) > 0
    assert any("lever a" in r.get("content", "").lower() for r in pre_approval_search)

    # Step 4: Approve Version 2
    ok = review_svc.approve_item(latest_item.item_id)
    assert ok is True

    # Now v2 is active in VectorStore and v1 has been superseded
    post_approval_search = vector_store.search(embedder.encode_query("red mushroom button halt"), k=5)
    assert len(post_approval_search) > 0
    assert any("red mushroom" in r.get("content", "").lower() for r in post_approval_search)

    # Deleted section from v1 (rotate lever A) should NO LONGER be returned in active search
    old_deleted_search = vector_store.search(embedder.encode_query("rotate lever A clockwise"), k=5)
    assert not any("rotate lever a clockwise" in r.get("content", "").lower() for r in old_deleted_search)
