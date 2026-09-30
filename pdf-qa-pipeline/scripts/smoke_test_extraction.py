# scripts/smoke_test_extraction.py
from ingestion.layout.detector import detect_regions
from ingestion.extractors.ocr_extractor import extract_text_region
from ingestion.extractors.table_extractor import extract_table_region
from ingestion.extractors.figure_extractor import extract_figure_region

# pdf_path = "data/uploads/OSD MANUFACTURING AND SUPPORTING EQUIPMENTS (1).pdf"
pdf_path = "data/uploads/NGO_Fundraising_Campaign_Agent_Feature_Report (1).pdf"
doc_id = "test-osd-equipment"

regions = detect_regions(pdf_path)
print(f"Total regions detected: {len(regions)}")

by_type = {}
for r in regions:
    by_type.setdefault(r.block_type, []).append(r)
for block_type, items in by_type.items():
    print(f"  {block_type}: {len(items)}")

# Sample one of each type so you can eyeball quality
if by_type.get("text"):
    result = extract_text_region(pdf_path, by_type["text"][0])
    print("\nSample text extraction:", result["content"][:200], "| confidence:", result["ocr_confidence"])

if by_type.get("table"):
    result = extract_table_region(pdf_path, by_type["table"][0])
    print("\nSample table extraction:", result["content"][:300])
else:
    print("\nNo tables detected in this PDF.")

if by_type.get("figure"):
    result = extract_figure_region(pdf_path, by_type["figure"][0], doc_id)
    print("\nSample figure caption:", result["content"])
    print("Saved image to:", result["image_path"])