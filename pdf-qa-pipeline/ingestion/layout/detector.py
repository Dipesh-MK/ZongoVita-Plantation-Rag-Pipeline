import pymupdf
from dataclasses import dataclass

@dataclass
class Region:
    page: int
    bbox: list[float]
    block_type: str  # "text" | "table" | "figure"

def _boxes_overlap(a: list[float], b: list[float], threshold: float = 0.5) -> bool:
    """IoU-style overlap check — used to stop a text block from being
    re-detected on top of a table or image that already claimed that space."""
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return False
    inter = (ix1 - ix0) * (iy1 - iy0)
    a_area = (ax1 - ax0) * (ay1 - ay0)
    return a_area > 0 and (inter / a_area) >= threshold

def detect_regions(pdf_path: str) -> list[Region]:
    doc = pymupdf.open(pdf_path)
    regions: list[Region] = []

    for page_num, page in enumerate(doc):
        claimed_bboxes = []

        # 1. Tables — claim their space first, highest structural priority
        try:
            table_finder = page.find_tables()
            for t in table_finder.tables:
                bbox = list(t.bbox)
                regions.append(Region(page=page_num, bbox=bbox, block_type="table"))
                claimed_bboxes.append(bbox)
        except Exception:
            pass  # some pages have nothing tabular; find_tables can be picky

        # 2. Images — claim their space next
        for img in page.get_image_info():
            bbox = list(img["bbox"])
            regions.append(Region(page=page_num, bbox=bbox, block_type="figure"))
            claimed_bboxes.append(bbox)

        # 3. Text blocks — skip anything overlapping a table/figure already claimed
        blocks = page.get_text("dict")["blocks"]
        for b in blocks:
            if b.get("type") != 0:  # 0 = text block in PyMuPDF's dict format
                continue
            bbox = list(b["bbox"])
            if any(_boxes_overlap(bbox, claimed) for claimed in claimed_bboxes):
                continue
            regions.append(Region(page=page_num, bbox=bbox, block_type="text"))

    return regions