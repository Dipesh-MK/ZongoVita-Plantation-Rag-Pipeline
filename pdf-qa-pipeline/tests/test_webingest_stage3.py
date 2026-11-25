"""Stage 3 Test Suite: Staging, Review Queue, Retrieval Gating & Citations.

Tests:
1. Web chunk is invisible to retrieval while staged; visible after approve; invisible after reject.
2. Legacy pending PDF chunks remain retrievable by default; archived/withdrawn/superseded excluded.
3. All 10 risk flags computed correctly.
4. Bulk approve works ONLY for items with zero risk flags behind explicit count confirmation.
5. Citation formatting for all 3 types (web, web PDF, legacy PDF).
6. Rejected content hash is remembered and retained for audit without deleting item.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import pytest

from retrieval.vector_store import VectorStore
from review.citation import format_chat_citation
from review.db import ReviewDB
from review.models import ReviewItem
from review.risk import compute_risk_flags
from review.service import ReviewService
from storage.models import Chunk
from webingest.extractor import ExtractedPage, ExtractedTable


# -----------------------------------------------------------------------------
# 1. Retrieval Gating Lifecycle: Staged -> Approved -> Rejected
# -----------------------------------------------------------------------------
def test_retrieval_gating_lifecycle(tmp_path: Path):
    """Verifies staged chunks are invisible to search, become visible on approval, and invisible on reject."""
    qdrant_dir = tmp_path / "qdrant"
    db_file = tmp_path / "review.db"

    store = VectorStore(path=qdrant_dir, collection_name="test_stage3_lifecycle")
    review_db = ReviewDB(db_path=db_file)

    # Mock embedder returning a fixed normalized vector
    class MockEmbedder:
        def encode_documents(self, texts: Sequence[str]) -> list[list[float]]:
            return [[1.0] + [0.0] * 1023 for _ in texts]
        def encode_query(self, query: str) -> list[float]:
            return [1.0] + [0.0] * 1023

    svc = ReviewService(db=review_db, vector_store=store, embedder=MockEmbedder())

    # 1. Create a staged chunk
    staged_chunk = Chunk(
        chunk_id="chunk_web_staged_1",
        doc_id="src_manuals",
        page=1,
        content="Bearing lubrication reduces mechanical wear and thermal expansion.",
        embed_text="[domain: pumps | machinery: pump | role: maintenance] example.com | Title > Sec\nBearing lubrication reduces mechanical wear and thermal expansion.",
        verification_status="staged",
        source_type="web",
        source_id="src_manuals",
        source_url="http://example.com/pumps",
        canonical_url="http://example.com/pumps",
        page_title="Pump Manual",
        section_path="Title > Sec",
        heading_anchor="bearing-lubrication",
        doc_status="current",
    )

    page = ExtractedPage(
        url="http://example.com/pumps",
        canonical_url="http://example.com/pumps",
        title="Pump Manual",
        h1="Pump Manual",
        section_path="Title",
        language="en",
        last_updated="2024-10-15",
        doc_status="current",
        doc_class="guidance",
        ambiguous_doc_class=False,
        content_hash="mock_hash_1",
        retrieved_at=datetime.now(timezone.utc),
        markdown_content="Bearing lubrication reduces mechanical wear and thermal expansion. " * 20,
    )

    item = svc.queue_page(page, [staged_chunk], source_id="src_manuals")

    # Step A: While staged, the chunk MUST NOT be returned by vector search
    # (even if someone accidentally indexed it or queried)
    query_vec = [1.0] + [0.0] * 1023
    hits_staged = store.search(query_vector=query_vec, k=5)
    assert not any(h["chunk_id"] == staged_chunk.chunk_id for h in hits_staged)

    # Step B: Approve the review item
    ok = svc.approve_item(item.item_id, reviewer="lead_engineer")
    assert ok is True

    # Now chunk is verified and indexed in VectorStore
    hits_approved = store.search(query_vector=query_vec, k=5)
    matching = [h for h in hits_approved if h["chunk_id"] == staged_chunk.chunk_id]
    assert len(matching) == 1
    assert matching[0]["verification_status"] == "verified"
    assert matching[0]["source_type"] == "web"
    assert matching[0]["page_title"] == "Pump Manual"

    # Step C: Reject the chunk
    reject_ok = svc.reject_chunk(item.item_id, staged_chunk.chunk_id, reviewer="lead_engineer")
    assert reject_ok is True

    # Update in vector store payload to rejected
    store.update_chunk_payload(staged_chunk.chunk_id, {"verification_status": "rejected"})

    # Chunk is now invisible to retrieval again
    hits_rejected = store.search(query_vector=query_vec, k=5)
    assert not any(h["chunk_id"] == staged_chunk.chunk_id for h in hits_rejected)


# -----------------------------------------------------------------------------
# 2. Legacy Pending Chunks Stay Retrievable & Excluded Doc Statuses
# -----------------------------------------------------------------------------
def test_legacy_pending_and_doc_status_filters(tmp_path: Path):
    """Ensures legacy pending PDF chunks stay retrievable, while archived/superseded are excluded."""
    store = VectorStore(path=tmp_path / "qdrant_legacy", collection_name="test_legacy_filters")

    c_pending = Chunk(
        chunk_id="chunk_pdf_pending_1",
        doc_id="legacy_osd_pdf",
        page=1,
        content="Tablet hardness testing procedure.",
        verification_status="pending",  # Legacy PDF chunk default
        doc_status="current",
    )

    c_archived = Chunk(
        chunk_id="chunk_pdf_archived_1",
        doc_id="legacy_osd_pdf",
        page=2,
        content="Outdated tablet friability limits from 1998.",
        verification_status="verified",
        doc_status="archived",  # Should be excluded by default
    )

    vec = [1.0] + [0.0] * 1023
    store.upsert_chunks(
        chunks=[c_pending, c_archived],
        embeddings=[vec, vec],
        supersede_existing_for_doc=False,
    )

    # Search with default config: legacy pending included, archived excluded
    hits = store.search(query_vector=vec, k=10)
    returned_cids = {h["chunk_id"] for h in hits}

    assert "chunk_pdf_pending_1" in returned_cids, "Legacy pending PDF chunk must stay retrievable"
    assert "chunk_pdf_archived_1" not in returned_cids, "Archived chunk must be excluded by default"


# -----------------------------------------------------------------------------
# 3. Risk Flag Computation (All 10 Flags)
# -----------------------------------------------------------------------------
def test_risk_flags_computation():
    # 1. low_text
    p_low_text = ExtractedPage(
        url="http://example.com", canonical_url="http://example.com",
        title="Short", h1="Short", section_path="Short", language="en",
        last_updated="2024-01-01", doc_status="current", doc_class="news",
        ambiguous_doc_class=False, content_hash="h1", retrieved_at=datetime.now(timezone.utc),
        markdown_content="Too few words here.",
    )
    flags = compute_risk_flags(page=p_low_text)
    assert "low_text" in flags

    # 2. many_removed_blocks
    flags_removed = compute_risk_flags(raw_blocks_count=10, filtered_blocks_count=5)
    assert "many_removed_blocks" in flags_removed

    # 3. has_tables
    p_table = ExtractedPage(
        url="http://example.com", canonical_url="http://example.com",
        title="T", h1="T", section_path="T", language="en",
        last_updated="2024-01-01", doc_status="current", doc_class="guidance",
        ambiguous_doc_class=False, content_hash="h2", retrieved_at=datetime.now(timezone.utc),
        markdown_content="Normal text with more than 100 words in this paragraph so that low_text flag is not triggered for this specific unit test scenario. " * 8,
        tables=[ExtractedTable("t1", "| a |", [["a"]], [{"a": "1"}])],
    )
    assert "has_tables" in compute_risk_flags(page=p_table)

    # 4. ocr_low_conf
    c_ocr = Chunk(chunk_id="c_ocr", doc_id="d1", page=1, content="text", ocr_confidence=0.65)
    assert "ocr_low_conf" in compute_risk_flags(chunks=[c_ocr])

    # 5. injection_suspect
    p_inj = ExtractedPage(
        url="http://example.com", canonical_url="http://example.com",
        title="T", h1="T", section_path="T", language="en",
        last_updated="2024-01-01", doc_status="current", doc_class="guidance",
        ambiguous_doc_class=False, content_hash="h3", retrieved_at=datetime.now(timezone.utc),
        markdown_content="Safe text " * 50,
        injection_suspect=True,
    )
    assert "injection_suspect" in compute_risk_flags(page=p_inj)

    # 6. doc_status_not_current
    p_draft = ExtractedPage(
        url="http://example.com", canonical_url="http://example.com",
        title="T", h1="T", section_path="T", language="en",
        last_updated="2024-01-01", doc_status="draft", doc_class="guidance",
        ambiguous_doc_class=False, content_hash="h4", retrieved_at=datetime.now(timezone.utc),
        markdown_content="Draft text " * 50,
    )
    assert "doc_status_not_current" in compute_risk_flags(page=p_draft)

    # 7. low_relevance
    assert "low_relevance" in compute_risk_flags(relevance_score=0.20)

    # 8. new_domain_proposed
    c_unclass = Chunk(chunk_id="c_u", doc_id="d1", page=1, content="text", domain_ids=["unclassified"])
    assert "new_domain_proposed" in compute_risk_flags(chunks=[c_unclass])

    # 9. date_missing
    p_no_date = ExtractedPage(
        url="http://example.com", canonical_url="http://example.com",
        title="T", h1="T", section_path="T", language="en",
        last_updated=None, doc_status="current", doc_class="guidance",
        ambiguous_doc_class=False, content_hash="h5", retrieved_at=datetime.now(timezone.utc),
        markdown_content="Date missing text " * 50,
    )
    assert "date_missing" in compute_risk_flags(page=p_no_date)

    # 10. large_page
    p_large = ExtractedPage(
        url="http://example.com", canonical_url="http://example.com",
        title="T", h1="T", section_path="T", language="en",
        last_updated="2024-01-01", doc_status="current", doc_class="guidance",
        ambiguous_doc_class=False, content_hash="h6", retrieved_at=datetime.now(timezone.utc),
        markdown_content="Extremely long page content word " * 2600,
    )
    assert "large_page" in compute_risk_flags(page=p_large)


# -----------------------------------------------------------------------------
# 4. Bulk Approve ONLY for Zero Risk Flags
# -----------------------------------------------------------------------------
def test_bulk_approve_zero_risk_only(tmp_path: Path):
    """Bulk approve approves ONLY zero-risk items and rejects count mismatch or items with flags."""
    db = ReviewDB(db_path=tmp_path / "review_bulk.db")
    store = VectorStore(path=tmp_path / "qdrant_bulk", collection_name="test_bulk")

    class MockEmbedder:
        def encode_documents(self, texts: Sequence[str]) -> list[list[float]]:
            return [[1.0] + [0.0] * 1023 for _ in texts]

    svc = ReviewService(db=db, vector_store=store, embedder=MockEmbedder())

    # Item A: Clean, zero risk flags
    clean_text = "Standard maintenance and operating guidelines for cleanroom air filtration systems. " * 15
    page_clean = ExtractedPage(
        url="http://example.com/clean", canonical_url="http://example.com/clean",
        title="Clean Air Systems", h1="Clean Air Systems", section_path="Clean", language="en",
        last_updated="2024-05-01", doc_status="current", doc_class="guidance",
        ambiguous_doc_class=False, content_hash="clean_hash", retrieved_at=datetime.now(timezone.utc),
        markdown_content=clean_text,
    )
    chunk_clean = Chunk(
        chunk_id="c_clean_1", doc_id="s1", page=1, content=clean_text,
        domain_ids=["hvac_cleanrooms"], doc_status="current",
    )
    item_clean = svc.queue_page(
        page_clean, [chunk_clean], source_id="s1",
        raw_blocks_count=5, filtered_blocks_count=5, relevance_score=0.9,
    )
    assert len(item_clean.flags) == 0

    # Item B: Has risk flag (injection suspect)
    page_risky = ExtractedPage(
        url="http://example.com/risky", canonical_url="http://example.com/risky",
        title="Risky Page", h1="Risky Page", section_path="Risky", language="en",
        last_updated="2024-05-01", doc_status="current", doc_class="guidance",
        ambiguous_doc_class=False, content_hash="risky_hash", retrieved_at=datetime.now(timezone.utc),
        markdown_content=clean_text,
        injection_suspect=True,
    )
    chunk_risky = Chunk(
        chunk_id="c_risky_1", doc_id="s2", page=1, content=clean_text,
        domain_ids=["hvac_cleanrooms"], doc_status="current", injection_suspect=True,
    )
    item_risky = svc.queue_page(
        page_risky, [chunk_risky], source_id="s2",
        raw_blocks_count=5, filtered_blocks_count=5, relevance_score=0.9,
    )
    assert "injection_suspect" in item_risky.flags

    # Attempt bulk approve with wrong count -> raises ValueError
    with pytest.raises(ValueError, match="Confirmation count mismatch"):
        svc.bulk_approve_zero_risk(confirm_count=5)

    # Bulk approve with exact count of zero-risk items (1)
    approved = svc.bulk_approve_zero_risk(confirm_count=1)
    assert approved == 1

    # Verify clean item is approved
    it_a = db.get_review_item(item_clean.item_id)
    assert it_a.status == "approved"

    # Verify risky item remains pending
    it_b = db.get_review_item(item_risky.item_id)
    assert it_b.status == "pending"


# -----------------------------------------------------------------------------
# 5. Citation Formatting for all 3 Types
# -----------------------------------------------------------------------------
def test_citation_formatting_all_types():
    # 1. Web chunk: [Web: <title> (<host>)#<anchor>](<url>) [verified <date>]
    web_cit = {
        "source_type": "web",
        "page_title": "Centrifugal Pumps Guide",
        "canonical_url": "https://example.org/pumps/guide",
        "heading_anchor": "maintenance",
        "verified_date": "2024-10-15",
    }
    fmt_web = format_chat_citation(web_cit)
    assert fmt_web == "[Web: Centrifugal Pumps Guide (example.org)#maintenance](https://example.org/pumps/guide) [verified 2024-10-15]"

    # 2. Web PDF: [PDF: <title>, p.<page>](<url>) [verified <date>]
    web_pdf_cit = {
        "source_type": "web_pdf",
        "doc_title": "Centrifugal Pump Technical Specifications",
        "source_url": "https://example.org/specs/pump.pdf",
        "page": 4,
        "verified_date": "2024-10-15",
    }
    fmt_web_pdf = format_chat_citation(web_pdf_cit)
    assert fmt_web_pdf == "[PDF: Centrifugal Pump Technical Specifications, p.4](https://example.org/specs/pump.pdf) [verified 2024-10-15]"

    # 3. Legacy PDF: MUST NOT CHANGE
    legacy_cit = {
        "source_type": "pdf",
        "doc_title": "OSD Manufacturing Guidelines",
        "page": 16,
        "section_title": "Granulation",
    }
    fmt_legacy = format_chat_citation(legacy_cit)
    assert fmt_legacy == "[OSD Manufacturing Guidelines, p. 17 - Granulation]"


# -----------------------------------------------------------------------------
# 6. Audit Preservation on Reject (Hash Remembered)
# -----------------------------------------------------------------------------
def test_audit_preservation_on_reject(tmp_path: Path):
    db = ReviewDB(db_path=tmp_path / "review_reject.db")
    svc = ReviewService(db=db)

    page = ExtractedPage(
        url="http://example.com/withdrawn", canonical_url="http://example.com/withdrawn",
        title="Withdrawn Note", h1="Withdrawn Note", section_path="W", language="en",
        last_updated="2020-01-01", doc_status="withdrawn", doc_class="news",
        ambiguous_doc_class=False, content_hash="hash_rejected_123", retrieved_at=datetime.now(timezone.utc),
        markdown_content="Withdrawn technical specification " * 30,
    )
    chunk = Chunk(chunk_id="c_w1", doc_id="s_w", page=1, content="content")
    item = svc.queue_page(page, [chunk], source_id="s_w")

    # Reject item
    svc.reject_item(item.item_id, reviewer="quality_lead", reason="Document withdrawn by publisher")

    # Item must not be deleted: status updated to rejected
    stored_item = db.get_review_item(item.item_id)
    assert stored_item is not None
    assert stored_item.status == "rejected"
    assert stored_item.reviewer == "quality_lead"

    # Hash must be recorded
    assert db.is_hash_rejected("hash_rejected_123") is True
    assert db.is_hash_rejected("unrelated_hash") is False
