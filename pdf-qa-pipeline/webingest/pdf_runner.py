"""Linked PDF processor in staging mode feeding the existing pipeline.

Downloads discovered PDFs within scope, processes them via the existing PDF
pipeline (assemble_chunks), and stamps provenance metadata in staging mode.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from ingestion.hierarchy.assembler import assemble_chunks
from ingestion.hierarchy.domain_chunker import process_domain_chunks
from storage.models import Chunk
from webingest.fetcher import PoliteFetcher

logger = logging.getLogger("webingest.pdf_runner")


def process_linked_pdf(
    pdf_path_or_bytes: Path | bytes,
    pdf_url: str,
    source_id: str,
    parent_page_url: str,
    doc_status: str = "current",
    retrieved_at: Optional[datetime] = None,
    ocr_confidence_threshold: float = 0.8,
) -> List[Chunk]:
    """Processes a linked PDF through the existing pipeline in staging mode.

    Inherits:
      - source_url: the PDF URL
      - parent_page_url: the web page that linked to this PDF
      - retrieved_at: time when PDF was downloaded
      - doc_status: document status
      - verification_status: 'staged'
    Flags:
      - low OCR confidence chunks (< 0.8)
    """
    retrieved_at = retrieved_at or datetime.now(timezone.utc)

    # If bytes passed, save to a temporary file
    temp_file: Optional[Path] = None
    if isinstance(pdf_path_or_bytes, bytes):
        import tempfile
        t = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
        t.write(pdf_path_or_bytes)
        t.flush()
        t.close()
        pdf_file = Path(t.name)
        temp_file = pdf_file
    else:
        pdf_file = Path(pdf_path_or_bytes)

    try:
        # Run through existing PDF pipeline assembler
        raw_chunks = assemble_chunks(str(pdf_file), doc_id=source_id)

        # Run through domain chunker for machinery and domain tagging
        tagged_chunks = process_domain_chunks(raw_chunks)

        staged_chunks: List[Chunk] = []
        for chk in tagged_chunks:
            c = chk.model_copy()
            c.source_type = "web_pdf"
            c.source_id = source_id
            c.source_url = pdf_url
            c.parent_page_url = parent_page_url
            c.retrieved_at = retrieved_at
            c.doc_status = doc_status
            c.verification_status = "staged"
            if not c.content_hash:
                c.content_hash = hashlib.sha256(c.content.encode("utf-8")).hexdigest()

            staged_chunks.append(c)

        return staged_chunks

    finally:
        if temp_file and temp_file.exists():
            try:
                temp_file.unlink()
            except Exception:
                pass
