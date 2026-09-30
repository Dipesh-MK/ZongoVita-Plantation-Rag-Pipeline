import pymupdf
import json
from ingestion.layout.detector import Region

def extract_table_region(pdf_path: str, region: Region) -> dict:
    doc = pymupdf.open(pdf_path)
    page = doc[region.page]
    table_finder = page.find_tables()

    for t in table_finder.tables:
        if list(t.bbox) == region.bbox:
            rows = t.extract()  # list of lists — structure preserved, not flattened
            return {"content": json.dumps(rows), "ocr_confidence": None}

    return {"content": "[]", "ocr_confidence": None}