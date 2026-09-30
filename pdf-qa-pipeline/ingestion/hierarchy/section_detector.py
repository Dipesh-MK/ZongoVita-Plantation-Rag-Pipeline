import pymupdf
from dataclasses import dataclass

@dataclass
class SectionHeader:
    section_id: str
    page: int
    bbox: list[float]
    text: str
    font_size: float

def detect_section_headers(pdf_path: str, size_percentile: float = 0.85) -> list[SectionHeader]:
    """
    Headers aren't tagged in the PDF — infer them from font size.
    A block is a header if its font size sits in the top percentile of
    sizes on the page (bold/large headings stand out from body text).
    """
    doc = pymupdf.open(pdf_path)
    all_sizes = []
    candidates = []

    for page_num, page in enumerate(doc):
        blocks = page.get_text("dict")["blocks"]
        for b in blocks:
            if b.get("type") != 0:
                continue
            for line in b["lines"]:
                for span in line["spans"]:
                    text = span["text"].strip()
                    if not text:
                        continue
                    all_sizes.append(span["size"])
                    candidates.append({
                        "page": page_num,
                        "bbox": list(b["bbox"]),
                        "text": text,
                        "size": span["size"],
                        "bold": bool(span["flags"] & 2**4),
                    })

    if not all_sizes:
        return []

    threshold = sorted(all_sizes)[int(len(all_sizes) * size_percentile)]

    headers = []
    seen_text = set()
    for i, c in enumerate(candidates):
        is_header = c["size"] >= threshold and (c["bold"] or c["size"] > threshold * 1.1)
        # short lines are more likely to be real headers than large-font body sentences
        if is_header and len(c["text"].split()) <= 12 and c["text"] not in seen_text:
            headers.append(SectionHeader(
                section_id=f"sec_{i}",
                page=c["page"],
                bbox=c["bbox"],
                text=c["text"],
                font_size=c["size"],
            ))
            seen_text.add(c["text"])

    return headers

def _find_section(page: int, bbox: list[float], headers: list[SectionHeader]) -> str | None:
    """Assigns the nearest preceding header (by page, then y-position) as this content's section."""
    best = None
    for h in headers:
        if h.page > page:
            continue
        if h.page == page and h.bbox[1] > bbox[1]:
            continue
        if best is None or (h.page, h.bbox[1]) > (best.page, best.bbox[1]):
            best = h
    return best.section_id if best else None