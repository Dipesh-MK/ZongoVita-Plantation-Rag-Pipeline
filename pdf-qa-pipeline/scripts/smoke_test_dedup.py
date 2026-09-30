# scripts/smoke_test_dedup.py
import pymupdf
from ingestion.dedup.service import DedupService

def extract_text(pdf_path: str) -> tuple[bytes, str]:
    with open(pdf_path, "rb") as f:
        file_bytes = f.read()
    doc = pymupdf.open(pdf_path)
    text = "\n".join(page.get_text() for page in doc)
    return file_bytes, text

svc = DedupService()

# Test 1: your two real, genuinely different PDFs
b1, t1 = extract_text("data/uploads/OSD MANUFACTURING AND SUPPORTING EQUIPMENTS (1).pdf")
b2, t2 = extract_text("data/uploads/OSD MANUFACTURING PROCESS.pdf")

r1 = svc.check(b1, t1)
print("Doc 1:", r1.action, r1.doc_id)   # expect "new"

r2 = svc.check(b2, t2)
print("Doc 2:", r2.action, r2.doc_id)   # expect "new" (different content)

# Test 2: exact re-upload of doc 1
r3 = svc.check(b1, t1)
print("Re-upload doc 1:", r3.action)    # expect "reject_exact"

# Test 3: simulate a small-margin correction — same text with one detail changed
# Test 3: simulate a small-margin correction — different file bytes, near-identical text
t1_corrected = t1.replace("10 bar", "12 bar") if "10 bar" in t1 else t1 + " (corrected)"
b1_corrected = b1 + b"\x00"  # simulates a re-saved/re-exported PDF: different bytes, same-ish content

r4 = svc.check(b1_corrected, t1_corrected)
print("Corrected version:", r4.action, r4.matched_doc_id)  # expect "revision_candidate"

near = svc.near_dup
match = near.find_near_duplicate(t1_corrected)
print("Raw similarity score:", match[1] if match else "below threshold entirely")