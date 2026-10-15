"""Passage extraction and cleaning for dataset generation.

Reuses layout detection, extractors, section detection, and retrieval chunking in-memory only.
Skips figure regions and records duplicates and cleaning metrics.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

from domains.taxonomy import DomainTaxonomy, get_shared_taxonomy
from evaluation.text_normalizer import clean_passage_lines, normalize_for_verbatim
from ingestion.extractors.ocr_extractor import extract_text_region
from ingestion.extractors.table_extractor import extract_table_region
from ingestion.hierarchy.chunker import chunk_table, chunk_text
from ingestion.hierarchy.section_detector import _find_section, detect_section_headers, merge_section_headers
from ingestion.layout.detector import detect_regions
from storage.models import Chunk

try:
    from ingestion.hierarchy.retrieval_chunker import CHUNKER_VERSION, refine as refine_chunks
except ImportError:
    CHUNKER_VERSION = "retrieval_v1"
    refine_chunks = None

logger = logging.getLogger("evaluation.passages")


def compute_file_sha256(path: Path | str) -> str:
    """Computes SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class ParagraphRecord:
    paragraph_id: str
    page: int
    bbox: list[float]
    text: str


@dataclass
class PassageRecord:
    passage_id: str
    doc_filename: str
    doc_sha256: str
    section_title: str
    domain_ids: list[str]
    page: int
    page_end: int
    source_spans: list[dict[str, Any]]
    text: str
    text_hash: str
    block_type: str
    chunk_id: str
    chunker_version: str
    paragraphs: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _split_into_paragraphs(text: str, page: int, bbox: list[float], passage_id: str) -> list[dict[str, Any]]:
    """Splits passage text into paragraph records with deterministic IDs."""
    raw_paras = [p.strip() for p in re.split(r"\n\s*\n+", text) if p.strip()]
    if not raw_paras:
        raw_paras = [text.strip()] if text.strip() else []

    records = []
    for idx, p_text in enumerate(raw_paras):
        pid = f"{passage_id}_p{idx}"
        records.append({
            "paragraph_id": pid,
            "page": page,
            "bbox": bbox or [0.0, 0.0, 0.0, 0.0],
            "text": p_text,
        })
    return records


def extract_passages_from_pdf(
    pdf_path: Path | str,
    *,
    taxonomy: Optional[DomainTaxonomy] = None,
    min_tokens: int = 80,
    chunk_level_domains: bool = False,
) -> tuple[list[PassageRecord], dict[str, Any]]:
    """Extracts in-memory cleaned passages from a single PDF.

    Returns (passages, stats).
    """
    p = Path(pdf_path).resolve()
    filename = p.name
    file_sha = compute_file_sha256(p)
    tax = taxonomy or get_shared_taxonomy()

    headers = detect_section_headers(str(p))
    merged_headers = merge_section_headers(headers)
    regions = detect_regions(str(p))

    stats = {
        "filename": filename,
        "sha256": file_sha,
        "regions_total": len(regions),
        "figures_skipped": 0,
        "raw_chunks": 0,
        "refined_chunks": 0,
        "below_token_limit": 0,
        "exact_duplicates": 0,
        "eligible_passages": 0,
    }

    raw_chunks: list[Chunk] = []

    for region in regions:
        if region.block_type == "figure":
            stats["figures_skipped"] += 1
            continue

        section_id = _find_section(region.page, region.bbox, headers)

        if region.block_type == "text":
            result = extract_text_region(str(p), region)
            raw_chunks.extend(
                chunk_text(result["content"], filename, region.page, region.bbox, section_id)
            )
        elif region.block_type == "table":
            result = extract_table_region(str(p), region)
            raw_chunks.extend(
                chunk_table(result["content"], filename, region.page, region.bbox, section_id)
            )

    stats["raw_chunks"] = len(raw_chunks)

    # Apply retrieval refinement if available
    if refine_chunks is not None:
        refined = refine_chunks(raw_chunks, headers)
    else:
        refined = raw_chunks
    stats["refined_chunks"] = len(refined)

    passages: list[PassageRecord] = []
    seen_normalized_texts: set[str] = set()

    for idx, chk in enumerate(refined):
        raw_text = chk.content or ""
        # 1. Clean passage lines (drop 1-char lines, collapse excessive whitespace)
        cleaned = clean_passage_lines(raw_text)

        # 2. Check token length (>= 80 tokens)
        tokens = cleaned.split()
        if len(tokens) < min_tokens:
            stats["below_token_limit"] += 1
            continue

        # 3. Exact-duplicate removal in normalized form
        norm_key = normalize_for_verbatim(cleaned)
        if norm_key in seen_normalized_texts:
            stats["exact_duplicates"] += 1
            continue
        seen_normalized_texts.add(norm_key)

        # 4. Resolve section title and domain
        sec_title = chk.section_title or "General"
        assigned_domains = tax.assign_domain(sec_title)

        passage_id = f"pas_{file_sha[:8]}_{chk.page}_{idx:03d}"
        text_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]

        paragraphs = _split_into_paragraphs(cleaned, chk.page, chk.bbox or [], passage_id)

        rec = PassageRecord(
            passage_id=passage_id,
            doc_filename=filename,
            doc_sha256=file_sha,
            section_title=sec_title,
            domain_ids=assigned_domains,
            page=chk.page,
            page_end=chk.page_end if chk.page_end is not None else chk.page,
            source_spans=chk.source_spans or [],
            text=cleaned,
            text_hash=text_hash,
            block_type=chk.block_type,
            chunk_id=chk.chunk_id or passage_id,
            chunker_version=getattr(chk, "chunker_version", CHUNKER_VERSION),
            paragraphs=paragraphs,
        )
        passages.append(rec)

    stats["eligible_passages"] = len(passages)
    logger.info(
        "Extracted %d eligible passages from %s (figures skipped: %d, below tokens: %d, dupes: %d)",
        len(passages),
        filename,
        stats["figures_skipped"],
        stats["below_token_limit"],
        stats["exact_duplicates"],
    )
    return passages, stats


def write_passages_jsonl(passages: Sequence[PassageRecord], output_path: Path | str) -> Path:
    """Writes passages to a JSONL file."""
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        for p in passages:
            f.write(json.dumps(p.to_dict(), ensure_ascii=False) + "\n")
    return out


def load_passages_jsonl(input_path: Path | str) -> list[PassageRecord]:
    """Loads passages from a JSONL file."""
    inp = Path(input_path).resolve()
    if not inp.is_file():
        return []
    records = []
    with open(inp, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                d = json.loads(line)
                records.append(PassageRecord(**d))
    return records
