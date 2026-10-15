import argparse
import json
import os
import sqlite3
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestion.hierarchy.assembler import assemble_chunks
from ingestion.hierarchy.section_detector import detect_section_headers, merge_section_headers, _find_section
from ingestion.hierarchy.retrieval_chunker import refine


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    if f == c:
        return float(sorted_vals[f])
    return sorted_vals[f] + (k - f) * (sorted_vals[c] - sorted_vals[f])


def _load_cached_figure_captions(db_path: str) -> dict[tuple[int, int, int], str]:
    """Load previously logged figure captions from data/logs.db to avoid slow VLM re-runs."""
    cache: dict[tuple[int, int, int], str] = {}
    if not os.path.exists(db_path):
        return cache
    try:
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT output_payload, metadata_json FROM events "
            "WHERE component = 'figure_extractor' AND status = 'ok' ORDER BY timestamp DESC"
        ).fetchall()
        conn.close()
        for out_json, meta_json in rows:
            if not out_json or not meta_json:
                continue
            meta = json.loads(meta_json)
            out = json.loads(out_json)
            page = meta.get("page")
            bbox = meta.get("bbox")
            caption = (out.get("message") or {}).get("content", "").strip()
            if page is not None and bbox and caption:
                key = (int(page), int(bbox[0]), int(bbox[1]))
                if key not in cache:
                    cache[key] = caption
    except Exception:
        pass
    return cache


def _print_stats(label: str, chunks: list) -> dict:
    counts = {"text": 0, "table": 0, "figure": 0}
    for c in chunks:
        counts[c.block_type] = counts.get(c.block_type, 0) + 1

    all_tokens = sorted(len(c.content.split()) for c in chunks)
    text_tokens = sorted(len(c.content.split()) for c in chunks if c.block_type == "text")
    tiny_all = [c for c in chunks if len(c.content.split()) < 30]
    tiny_text = [c for c in chunks if c.block_type == "text" and len(c.content.split()) < 30]

    print(f"=== {label} ===")
    print(f"Total chunks: {len(chunks)} | By block_type: {counts}")
    print(
        f"All chunks token percentiles  -> p10: {_percentile(all_tokens, 10):.1f}, "
        f"p50: {_percentile(all_tokens, 50):.1f}, p90: {_percentile(all_tokens, 90):.1f}"
    )
    print(
        f"Text chunks token percentiles -> p10: {_percentile(text_tokens, 10):.1f}, "
        f"p50: {_percentile(text_tokens, 50):.1f}, p90: {_percentile(text_tokens, 90):.1f}"
    )
    print(
        f"Chunks < 30 tokens: {len(tiny_all)} total "
        f"({len(tiny_text)} text, {len(tiny_all) - len(tiny_text)} table/figure)"
    )
    print()
    return {
        "counts": counts,
        "text_p10": _percentile(text_tokens, 10),
        "text_p50": _percentile(text_tokens, 50),
        "text_p90": _percentile(text_tokens, 90),
        "tiny_all": len(tiny_all),
        "tiny_text": len(tiny_text),
    }


def main():
    parser = argparse.ArgumentParser(description="Smoke test for retrieval chunk refinement.")
    parser.add_argument(
        "--pdf",
        default="data/uploads/OSD MANUFACTURING AND SUPPORTING EQUIPMENTS (1).pdf",
        help="Path to PDF file",
    )
    parser.add_argument(
        "--recaption",
        action="store_true",
        help="Re-run live VLM figure captioning instead of using cached/stub captions",
    )
    args = parser.parse_args()

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pdf_path = args.pdf if os.path.isabs(args.pdf) else os.path.join(base_dir, args.pdf)
    db_path = os.path.join(base_dir, "data", "logs.db")

    if args.recaption:
        raw_chunks = assemble_chunks(pdf_path, doc_id="smoke_osd")
    else:
        caption_cache = _load_cached_figure_captions(db_path)

        def _fast_extract_figure(pdf_p, region, doc_id, output_dir="data/images"):
            x0, y0 = int(region.bbox[0]), int(region.bbox[1])
            image_path = os.path.join(output_dir, f"{doc_id}_p{region.page}_{x0}_{y0}.png")
            caption = caption_cache.get(
                (region.page, x0, y0),
                f"Technical diagram on page {region.page} illustrating labeled equipment components and flow layout.",
            )
            return {"content": caption, "image_path": image_path}

        with patch("ingestion.hierarchy.assembler.extract_figure_region", side_effect=_fast_extract_figure):
            raw_chunks = assemble_chunks(pdf_path, doc_id="smoke_osd")

    raw_headers = detect_section_headers(pdf_path)
    doc_title, merged_headers = merge_section_headers(raw_headers)
    refined_chunks = refine(raw_chunks, raw_headers)

    before_stats = _print_stats("BEFORE REFINE (assemble_chunks)", raw_chunks)
    after_stats = _print_stats("AFTER REFINE (retrieval_chunker.refine)", refined_chunks)

    section_titles = []
    for c in refined_chunks:
        if c.section_title and c.section_title not in section_titles:
            section_titles.append(c.section_title)

    print(f"Detected doc_title: {doc_title!r}")
    print(f"Section titles ({len(section_titles)}):")
    for idx, title in enumerate(section_titles, 1):
        print(f"  {idx:2d}. {title}")
    print()

    # Acceptance Criteria Assertions
    # 1. Wrapped titles appear as single section titles, and page-0 largest font becomes doc_title
    assert doc_title == "OSD MANUFACTURING AND SUPPORTING EQUIPMENTS", (
        f"Expected doc_title 'OSD MANUFACTURING AND SUPPORTING EQUIPMENTS', got {doc_title!r}"
    )
    assert "OSD MANUFACTURING AND SUPPORTING EQUIPMENTS" not in section_titles, (
        "doc_title must not appear as a section_title"
    )
    expected_wrapped = [
        "WATER COOLER : PRINCIPLE, COMPONENTS AND HEAT TRANSFER",
        "CHILLER – PART II: PHARMACEUTICAL APPLICATIONS AND MAINTENANCE",
        "WATER COOLER – PART II: PHARMACEUTICAL APPLICATIONS, QUALITY AND MAINTENANCE",
    ]
    for exp in expected_wrapped:
        assert exp in section_titles, f"Missing expected merged section title: {exp!r}"

    # 2. No chunk crosses a section boundary
    chunk_by_id = {c.chunk_id: c for c in refined_chunks}
    for c in refined_chunks:
        if c.source_spans:
            span_sec_ids = set()
            for sp in c.source_spans:
                sid = _find_section(sp["page"], sp["bbox"], merged_headers)
                if sid is None and merged_headers:
                    same_p = [h for h in merged_headers if h.page == sp["page"]]
                    sid = same_p[0].section_id if same_p else merged_headers[0].section_id
                span_sec_ids.add(sid)
            assert len(span_sec_ids) == 1, (
                f"Chunk {c.chunk_id} crossed section boundary across spans: {span_sec_ids}"
            )
        if c.prev_chunk_id:
            prev_c = chunk_by_id[c.prev_chunk_id]
            assert prev_c.parent_section_id == c.parent_section_id, (
                f"prev_chunk_id crossed section boundary: {prev_c.parent_section_id} != {c.parent_section_id}"
            )
        if c.next_chunk_id:
            next_c = chunk_by_id[c.next_chunk_id]
            assert next_c.parent_section_id == c.parent_section_id, (
                f"next_chunk_id crossed section boundary: {next_c.parent_section_id} != {c.parent_section_id}"
            )

    # 3. Every chunk has section_title
    assert all(bool(c.section_title and c.section_title.strip()) for c in refined_chunks), (
        "Every chunk must have a non-empty section_title"
    )

    # 4. Tiny chunks (<30 tokens) ~0 except standalone tables/figures
    assert after_stats["tiny_text"] == 0, (
        f"Expected ~0 tiny text chunks (<30 tokens), got {after_stats['tiny_text']}"
    )

    # 5. p50 text chunk is between 250 and 450 tokens
    assert 250 <= after_stats["text_p50"] <= 450, (
        f"Expected text chunk p50 between 250 and 450 tokens, got {after_stats['text_p50']:.1f}"
    )

    print("ALL ACCEPTANCE CRITERIA PASSED.")


if __name__ == "__main__":
    main()
