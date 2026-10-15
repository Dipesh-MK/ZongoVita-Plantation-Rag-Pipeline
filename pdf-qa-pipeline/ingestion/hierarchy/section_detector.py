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
        if is_header and len(c["text"].split()) <= 12 and (c["page"], c["text"]) not in seen_text:
            headers.append(SectionHeader(
                section_id=f"sec_{i}",
                page=c["page"],
                bbox=c["bbox"],
                text=c["text"],
                font_size=c["size"],
            ))
            seen_text.add((c["page"], c["text"]))

    return headers


def merge_section_headers(headers: list[SectionHeader]) -> tuple[str | None, list[SectionHeader]]:
    """
    Merge consecutive header lines on the same page with the same font size
    and a vertical gap < 2x font size into a single SectionHeader.
    Headers at the largest font size on page 0 become doc_title, not a section.
    """
    if not headers:
        return None, []

    ordered = sorted(headers, key=lambda h: (h.page, h.bbox[1], h.bbox[0]))
    merged: list[SectionHeader] = []

    for h in ordered:
        if merged:
            prev = merged[-1]
            same_page = h.page == prev.page
            same_size = abs(h.font_size - prev.font_size) < 0.5
            v_gap = h.bbox[1] - prev.bbox[3]
            if same_page and same_size and -prev.font_size <= v_gap < (2.0 * prev.font_size):
                joined_text = f"{prev.text.strip()} {h.text.strip()}"
                merged_bbox = [
                    min(prev.bbox[0], h.bbox[0]),
                    min(prev.bbox[1], h.bbox[1]),
                    max(prev.bbox[2], h.bbox[2]),
                    max(prev.bbox[3], h.bbox[3]),
                ]
                merged[-1] = SectionHeader(
                    section_id=prev.section_id,
                    page=prev.page,
                    bbox=merged_bbox,
                    text=joined_text,
                    font_size=prev.font_size,
                )
                continue

        merged.append(SectionHeader(
            section_id=h.section_id,
            page=h.page,
            bbox=list(h.bbox),
            text=h.text.strip(),
            font_size=h.font_size,
        ))

    doc_title: str | None = None
    page0_headers = [h for h in merged if h.page == 0]
    if page0_headers:
        max_p0_size = max(h.font_size for h in page0_headers)
        other_sizes = [h.font_size for h in merged if h.font_size < max_p0_size - 0.5]
        # Treat largest-font headers on page 0 as doc_title when page 0 has a distinct title font
        # (or if all headers on page 0 share that largest font size).
        if other_sizes or len(page0_headers) == 1:
            title_parts = [h.text for h in page0_headers if abs(h.font_size - max_p0_size) < 0.5]
            doc_title = " ".join(title_parts).strip() or None
            section_headers = [
                h for h in merged
                if not (h.page == 0 and abs(h.font_size - max_p0_size) < 0.5)
            ]
            return doc_title, section_headers

    return doc_title, merged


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