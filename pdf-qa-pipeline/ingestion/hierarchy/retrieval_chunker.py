import json
import re
import uuid
from typing import Optional
from storage.models import Chunk
from ingestion.hierarchy.section_detector import (
    SectionHeader,
    merge_section_headers,
    _find_section,
)


def _norm_text(s: str) -> str:
    return " ".join(s.strip().split())


def _token_count(s: str) -> int:
    return len(s.split())


def _is_page_number_or_tiny_digits(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    # Common page-number patterns: "12", "Page 12", "Page 12 of 30", "- 12 -", "12 / 30"
    if re.fullmatch(
        r"(?:page\s*)?\d+(?:\s*(?:of|/)\s*\d+)?|\-\s*\d+\s*\-",
        stripped,
        flags=re.IGNORECASE,
    ):
        return True
    tokens = stripped.split()
    if len(tokens) < 4:
        # Check if all tokens are digits or punctuation-wrapped digits
        cleaned = [re.sub(r"[^\w]", "", t) for t in tokens]
        if all(t.isdigit() or t == "" for t in cleaned):
            return True
    return False


def _bbox_overlaps_header(page: int, bbox: list[float], headers: list[SectionHeader]) -> bool:
    for h in headers:
        if h.page != page:
            continue
        x_overlap = min(bbox[2], h.bbox[2]) - max(bbox[0], h.bbox[0])
        y_overlap = min(bbox[3], h.bbox[3]) - max(bbox[1], h.bbox[1])
        if x_overlap > 5 and y_overlap > 2:
            return True
    return False


def _is_header_chunk(
    chunk: Chunk,
    raw_headers: list[SectionHeader],
    merged_headers: list[SectionHeader],
    doc_title: Optional[str],
) -> bool:
    norm = _norm_text(chunk.content)
    if not norm:
        return True

    header_texts = {_norm_text(h.text) for h in raw_headers}
    header_texts.update(_norm_text(h.text) for h in merged_headers)
    if doc_title:
        header_texts.add(_norm_text(doc_title))

    if norm in header_texts:
        return True

    # Also check if a short text chunk's lines are all header lines on the same page
    lines = [_norm_text(line) for line in chunk.content.splitlines() if line.strip()]
    if lines and all(line in header_texts for line in lines):
        return True

    # Check if bbox coincides with a detected header bbox and text is a prefix/substring of merged header
    if _token_count(norm) <= 16 and _bbox_overlaps_header(chunk.page, chunk.bbox, merged_headers):
        for ht in header_texts:
            if norm in ht or ht in norm:
                return True

    return False


def _table_json_to_markdown(content: str) -> str:
    try:
        data = json.loads(content)
    except Exception:
        return content

    if isinstance(data, dict):
        cols = data.get("columns") or []
        rows = data.get("rows") or []
        if cols or rows:
            lines = []
            if cols:
                header_cells = [str(c).strip() for c in cols]
                lines.append("| " + " | ".join(header_cells) + " |")
                lines.append("| " + " | ".join(["---"] * len(header_cells)) + " |")
            for row in rows:
                if isinstance(row, list):
                    cells = [str(c).strip() for c in row]
                elif isinstance(row, dict) and cols:
                    cells = [str(row.get(c, "")).strip() for c in cols]
                else:
                    cells = [str(row).strip()]
                lines.append("| " + " | ".join(cells) + " |")
            return "\n".join(lines)
    return content


def _format_embed_text(doc_title: Optional[str], section_title: Optional[str], body: str) -> str:
    sec = section_title or doc_title or "Document"
    if doc_title:
        prefix = f"{doc_title} | {sec}"
    else:
        prefix = sec
    return f"{prefix}\n{body}"


def _is_side_by_side_inset(non_text: Chunk, text_chunks_on_page: list[Chunk]) -> bool:
    """
    Returns True if a figure/table sits horizontally alongside a text block on the same page
    (overlapping vertically while occupying a separate horizontal column), rather than
    vertically separating two text blocks.
    """
    nb = non_text.bbox
    for tc in text_chunks_on_page:
        tb = tc.bbox
        y_overlap = min(nb[3], tb[3]) - max(nb[1], tb[1])
        x_overlap = min(nb[2], tb[2]) - max(nb[0], tb[0])
        if y_overlap > 10 and x_overlap < 15:
            return True
    return False


def _order_section_chunks(section_chunks: list[Chunk]) -> list[Chunk]:
    """
    Orders chunks within a section by reading order (page, then y).
    Full-width tables/figures stay at their vertical y position so text never merges across them.
    Side-by-side inset figures (horizontally disjoint from a vertically overlapping text block)
    are placed after that page's text blocks so they don't artificially split a text column.
    """
    by_page: dict[int, list[Chunk]] = {}
    for c in section_chunks:
        by_page.setdefault(c.page, []).append(c)

    ordered: list[Chunk] = []
    for page in sorted(by_page.keys()):
        page_chunks = by_page[page]
        texts = sorted(
            [c for c in page_chunks if c.block_type == "text"],
            key=lambda c: (c.bbox[1], c.bbox[0]),
        )
        non_texts = sorted(
            [c for c in page_chunks if c.block_type != "text"],
            key=lambda c: (c.bbox[1], c.bbox[0]),
        )
        inline_non_texts = []
        floating_insets = []
        for nt in non_texts:
            if _is_side_by_side_inset(nt, texts):
                floating_insets.append(nt)
            else:
                inline_non_texts.append(nt)

        page_inline = sorted(
            texts + inline_non_texts,
            key=lambda c: (c.bbox[1], c.bbox[0]),
        )
        ordered.extend(page_inline)
        ordered.extend(floating_insets)

    return ordered


def _split_into_sentence_units(chunks: list[Chunk]) -> list[dict]:
    """
    Breaks a run of consecutive text chunks into sentence units, each carrying its
    originating chunk's (page, bbox, chunk_index) so source_spans are preserved accurately.
    """
    units: list[dict] = []
    for idx, ch in enumerate(chunks):
        text = ch.content.strip()
        if not text:
            continue
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
        if not sentences:
            sentences = [text]
        for s_idx, sent in enumerate(sentences):
            units.append({
                "text": sent,
                "tokens": _token_count(sent),
                "page": ch.page,
                "bbox": list(ch.bbox),
                "chunk_idx": idx,
                "is_para_start": (s_idx == 0 and idx > 0),
                "doc_id": ch.doc_id,
                "parent_section_id": ch.parent_section_id,
                "section_title": ch.section_title,
                "domain_ids": list(ch.domain_ids) if ch.domain_ids else [],
                "allowed_roles": list(getattr(ch, "allowed_roles", None) or ["all"]),
                "verification_status": ch.verification_status,
                "ocr_confidence": ch.ocr_confidence,
                "status": ch.status,
            })
    return units


def _join_units_text(units: list[dict]) -> str:
    if not units:
        return ""
    parts = [units[0]["text"]]
    for prev_u, cur_u in zip(units, units[1:]):
        sep = "\n\n" if cur_u["chunk_idx"] != prev_u["chunk_idx"] else " "
        parts.append(sep + cur_u["text"])
    return "".join(parts)


def _merge_text_run(
    run: list[Chunk],
    doc_title: Optional[str],
    target_tokens: int = 350,
    max_tokens: int = 500,
    overlap_tokens: int = 50,
) -> list[Chunk]:
    if not run:
        return []

    units = _split_into_sentence_units(run)
    if not units:
        return []

    # Group units into windows of ~target_tokens (hard max max_tokens) with ~overlap_tokens overlap
    windows: list[list[dict]] = []
    n = len(units)
    i = 0

    while i < n:
        cur_window: list[dict] = []
        cur_tokens = 0
        j = i

        while j < n:
            u = units[j]
            u_tok = u["tokens"]

            # If a single sentence unit exceeds max_tokens, split it by words
            if u_tok > max_tokens and not cur_window:
                words = u["text"].split()
                piece = " ".join(words[:max_tokens])
                rem = " ".join(words[max_tokens - overlap_tokens:])
                u_head = dict(u, text=piece, tokens=_token_count(piece))
                units[j] = dict(u, text=rem, tokens=_token_count(rem))
                cur_window.append(u_head)
                cur_tokens += u_head["tokens"]
                break

            # Look ahead at remaining tokens after j to avoid leaving a tiny trailing orphan
            rem_tokens = sum(x["tokens"] for x in units[j:])
            if cur_tokens > 0 and cur_tokens + rem_tokens <= max_tokens and rem_tokens < 90:
                cur_window.extend(units[j:])
                cur_tokens += rem_tokens
                j = n
                break

            if cur_tokens + u_tok > max_tokens and cur_window:
                break

            cur_window.append(u)
            cur_tokens += u_tok
            j += 1

            if cur_tokens >= target_tokens:
                # Check if remaining tail in this section run is small enough to absorb under max_tokens
                tail_tokens = sum(x["tokens"] for x in units[j:])
                if tail_tokens > 0 and (cur_tokens + tail_tokens) <= max_tokens and tail_tokens < 80:
                    cur_window.extend(units[j:])
                    j = n
                break

        windows.append(cur_window)
        if j >= n:
            break

        # Advance i with ~overlap_tokens of sentence overlap from the end of cur_window
        overlap_acc = 0
        next_i = j
        for k in range(j - 1, i, -1):
            if overlap_acc + units[k]["tokens"] > overlap_tokens + 25 and overlap_acc > 0:
                break
            overlap_acc += units[k]["tokens"]
            next_i = k
            if overlap_acc >= overlap_tokens:
                break

        i = next_i if next_i > i else j

    merged_chunks: list[Chunk] = []
    for win in windows:
        content = _join_units_text(win)
        spans: list[dict] = []
        seen_spans = set()
        for u in win:
            key = (u["page"], tuple(round(v, 2) for v in u["bbox"]))
            if key not in seen_spans:
                seen_spans.add(key)
                spans.append({"page": u["page"], "bbox": list(u["bbox"])})

        pages = [s["page"] for s in spans]
        min_page = min(pages)
        max_page = max(pages)
        first_page_bboxes = [s["bbox"] for s in spans if s["page"] == min_page]
        union_bbox = [
            min(b[0] for b in first_page_bboxes),
            min(b[1] for b in first_page_bboxes),
            max(b[2] for b in first_page_bboxes),
            max(b[3] for b in first_page_bboxes),
        ]

        first = win[0]
        section_title = first["section_title"]
        embed_text = _format_embed_text(doc_title, section_title, content)

        confidences = [u["ocr_confidence"] for u in win if u["ocr_confidence"] is not None]
        avg_conf = sum(confidences) / len(confidences) if confidences else None

        merged_chunks.append(Chunk(
            chunk_id=str(uuid.uuid4()),
            doc_id=first["doc_id"],
            page=min_page,
            page_end=max_page,
            bbox=union_bbox,
            source_spans=spans,
            block_type="text",
            parent_section_id=first["parent_section_id"],
            section_title=section_title,
            domain_ids=first["domain_ids"],
            verification_status=first["verification_status"],
            ocr_confidence=avg_conf,
            content=content,
            embed_text=embed_text,
            is_ai_generated=False,
            allowed_roles=list(first.get("allowed_roles") or ["all"]),
            status=first["status"],
        ))

    return merged_chunks


def refine(chunks: list[Chunk], headers: list[SectionHeader]) -> list[Chunk]:
    """
    Post-processes assemble_chunks() output for retrieval:
    - Merges multi-line wrapped headers and extracts page-0 largest-font doc_title.
    - Drops text chunks that are headers, page numbers, or < 4 tokens of digits.
    - Merges consecutive text chunks within the same section and doc into ~350-token
      chunks (hard max 500) with ~50 tokens of sentence overlap, never crossing a
      section boundary or merging across an inline table/figure.
    - Populates section_title, source_spans, page_end, prev_chunk_id/next_chunk_id,
      embed_text, and is_ai_generated.
    """
    if not chunks:
        return []

    doc_title, merged_headers = merge_section_headers(headers)
    sec_by_id = {h.section_id: h for h in merged_headers}

    # Group chunks by doc_id while preserving document order
    docs_order: list[str] = []
    by_doc: dict[str, list[Chunk]] = {}
    for ch in chunks:
        if ch.doc_id not in by_doc:
            docs_order.append(ch.doc_id)
            by_doc[ch.doc_id] = []
        by_doc[ch.doc_id].append(ch)

    refined_all: list[Chunk] = []

    for doc_id in docs_order:
        doc_chunks = by_doc[doc_id]

        # 1. Filter out header chunks and page-number / tiny-digit chunks, and resolve section
        surviving: list[Chunk] = []
        for ch in doc_chunks:
            if ch.block_type == "text":
                if _is_header_chunk(ch, headers, merged_headers, doc_title):
                    continue
                if _is_page_number_or_tiny_digits(ch.content):
                    continue

            # Resolve merged section
            sec_id = _find_section(ch.page, ch.bbox, merged_headers)
            if sec_id is None and ch.parent_section_id in sec_by_id:
                sec_id = ch.parent_section_id
            if sec_id is None and merged_headers:
                # Fallback to first section on same page or first section of document
                same_page_secs = [h for h in merged_headers if h.page == ch.page]
                sec_id = same_page_secs[0].section_id if same_page_secs else merged_headers[0].section_id

            sec_title = sec_by_id[sec_id].text if sec_id and sec_id in sec_by_id else (doc_title or "General")
            if sec_id is None:
                sec_id = "sec_default"

            ch_copy = ch.model_copy(deep=True)
            ch_copy.parent_section_id = sec_id
            ch_copy.section_title = sec_title
            surviving.append(ch_copy)

        # 2. Group surviving chunks by section in section appearance order
        sec_order: list[str] = []
        by_sec: dict[str, list[Chunk]] = {}
        for ch in surviving:
            sid = ch.parent_section_id or "sec_default"
            if sid not in by_sec:
                sec_order.append(sid)
                by_sec[sid] = []
            by_sec[sid].append(ch)

        # 3. Within each section, order chunks and merge consecutive text runs
        for sid in sec_order:
            sec_chunks = _order_section_chunks(by_sec[sid])
            sec_output: list[Chunk] = []
            text_run: list[Chunk] = []

            def flush_text_run():
                nonlocal text_run
                if text_run:
                    sec_output.extend(_merge_text_run(text_run, doc_title))
                    text_run = []

            for ch in sec_chunks:
                if ch.block_type == "text":
                    text_run.append(ch)
                else:
                    flush_text_run()
                    standalone = ch.model_copy(deep=True)
                    standalone.page_end = standalone.page
                    standalone.source_spans = [{"page": standalone.page, "bbox": list(standalone.bbox)}]
                    if standalone.block_type == "table":
                        md_table = _table_json_to_markdown(standalone.content)
                        standalone.embed_text = _format_embed_text(
                            doc_title, standalone.section_title, md_table
                        )
                        standalone.is_ai_generated = False
                    elif standalone.block_type == "figure":
                        standalone.embed_text = _format_embed_text(
                            doc_title, standalone.section_title, standalone.content
                        )
                        standalone.is_ai_generated = True
                    sec_output.append(standalone)

            flush_text_run()

            # 4. Link prev_chunk_id / next_chunk_id within this section only
            for idx, out_ch in enumerate(sec_output):
                out_ch.prev_chunk_id = sec_output[idx - 1].chunk_id if idx > 0 else None
                out_ch.next_chunk_id = (
                    sec_output[idx + 1].chunk_id if idx + 1 < len(sec_output) else None
                )

            refined_all.extend(sec_output)

    return refined_all
