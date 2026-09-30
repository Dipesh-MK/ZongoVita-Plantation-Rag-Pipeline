# scripts/smoke_test_chunking.py
from ingestion.hierarchy.assembler import assemble_chunks
from ingestion.hierarchy.section_detector import detect_section_headers

pdf_path = "data/uploads/OSD MANUFACTURING AND SUPPORTING EQUIPMENTS (1).pdf"
doc_id = "test-osd-equipment"

headers = detect_section_headers(pdf_path)
print(f"Detected {len(headers)} section headers:")
for h in headers[:15]:
    print(f"  page {h.page}: {h.text!r} (size {h.font_size:.1f})")

chunks = assemble_chunks(pdf_path, doc_id)
print(f"\nTotal chunks: {len(chunks)}")

by_type = {}
for c in chunks:
    by_type.setdefault(c.block_type, []).append(c)
for t, items in by_type.items():
    print(f"  {t}: {len(items)}")

print("\nSample text chunk:")
if by_type.get("text"):
    c = by_type["text"][0]
    print(f"  section={c.parent_section_id}, len={len(c.content)} chars")
    print(f"  content: {c.content[:200]}...")