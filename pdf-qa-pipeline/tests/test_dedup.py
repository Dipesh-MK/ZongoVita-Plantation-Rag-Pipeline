# tests/test_dedup.py
from ingestion.dedup.service import DedupService

def test_exact_duplicate():
    svc = DedupService()
    pdf_bytes = b"fake pdf content"
    svc.check(pdf_bytes, "some extracted text")
    result = svc.check(pdf_bytes, "some extracted text")
    assert result.action == "reject_exact"

def test_near_duplicate_flags_revision():
    svc = DedupService()
    svc.check(b"pdf v1", "the compressor discharge pressure must not exceed 10 bar")
    result = svc.check(b"pdf v2", "the compressor discharge pressure must not exceed 12 bar")
    assert result.action == "revision_candidate"

def test_genuinely_new():
    svc = DedupService()
    svc.check(b"pdf v1", "chiller principle and construction")
    result = svc.check(b"pdf v2", "boiler operation and safety")
    assert result.action == "new"