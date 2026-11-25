"""Structure-aware, hierarchical chunker for web content.

Rules:
- Split content along the heading hierarchy (H1 -> H4).
- Maintain section_path: "H1 > H2 > H3".
- Never merge across a heading of level <= 2 (H1 or H2) or across a domain change.
- Merge small blocks to ~350 tokens (min 120, max 500) inside a section.
- Apply ~50 tokens overlap strictly inside the same section (never across H1/H2).
- Tables and lists are kept atomic (tables repeat header row when split).
- heading_anchor captures nearest heading slug for direct deep linking.
- embed_text format: "[domain: .. | machinery: .. | role: ..] <host> | <page title> > <section_path>\\n<content>"
- Extended chunk_role keyword map for technical/regulatory web content.
- All web chunks are created with verification_status="staged".
"""

from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from domains.taxonomy import DomainTaxonomy, get_shared_taxonomy
from domains.term_index import TermIndex, get_shared_term_index
from ingestion.hierarchy.domain_chunker import (
    detect_equipment_class,
    detect_machinery_in_text,
    extract_topic_tags,
    MACHINERY_TO_DOMAIN,
)
from storage.models import Chunk
from webingest.extractor import ExtractedPage, ExtractedTable
from webingest.injection import check_injection_suspect

# Extended chunk_role patterns including technical web / regulatory categories
WEB_ROLE_PATTERNS = [
    ("safety", re.compile(r"\b(safety|hazard|protective|lockout|containment|precaution)\b", re.IGNORECASE)),
    ("maintenance", re.compile(r"\b(maintenance|troubleshooting|reliability|cleaning|repair|lubrication|inspection)\b", re.IGNORECASE)),
    ("quality", re.compile(r"\b(quality|gmp|documentation|good\s+manufacturing|qualification|audit|batch\s+record)\b", re.IGNORECASE)),
    ("testing", re.compile(r"\b(testing|laboratory|dissolution|disintegration|assay|stability|sampling|validation)\b", re.IGNORECASE)),
    ("construction", re.compile(r"\b(construction|components|types|parts|major\s+components|casing|structure)\b", re.IGNORECASE)),
    ("operation", re.compile(r"\b(operation|control|starting|hydraulics|speed\s+control|efficiency|pressure\s+control)\b", re.IGNORECASE)),
    ("requirements", re.compile(r"\b(requirements?|mandatory|must|shall|obligations?|specifications?|compliance\s+mandate)\b", re.IGNORECASE)),
    ("definitions", re.compile(r"\b(definitions?|glossary|terminology|defined|terms?\s+used|acronyms?)\b", re.IGNORECASE)),
    ("scope", re.compile(r"\b(scope|coverage|extent|boundaries|intended\s+use|field\s+of\s+application)\b", re.IGNORECASE)),
    ("applicability", re.compile(r"\b(applicability|applies\s+to|affected\s+parties|target\s+audience|who\s+must\s+comply)\b", re.IGNORECASE)),
    ("recommendations", re.compile(r"\b(recommendations?|best\s+practices?|guidelines?|should|advised|suggested)\b", re.IGNORECASE)),
    ("references", re.compile(r"\b(references?|citations?|bibliography|related\s+standards?|see\s+also)\b", re.IGNORECASE)),
    ("effective_dates", re.compile(r"\b(effective\s+date|commencement|implementation\s+date|enforcement\s+date|timeline|deadlines?)\b", re.IGNORECASE)),
    ("applications", re.compile(r"\b(applications|use|pharmaceutical\s+use|plant\s+applications|utility\s+service)\b", re.IGNORECASE)),
    ("principle", re.compile(r"\b(principle|introduction|basic|purpose|working\s+principle|fundamentals|overview)\b", re.IGNORECASE)),
]


def detect_web_chunk_role(heading: Optional[str], content: Optional[str] = None) -> str:
    """Detects chunk role using the extended keyword pattern map."""
    h_str = (heading or "").strip()
    for role, pattern in WEB_ROLE_PATTERNS:
        if pattern.search(h_str):
            return role

    if content:
        c_head = content.strip().split("\n")[0]
        for role, pattern in WEB_ROLE_PATTERNS:
            if pattern.search(c_head):
                return role

        for role, pattern in WEB_ROLE_PATTERNS:
            if pattern.search(content[:400]):
                return role

    return "other"


def slugify(text: str) -> str:
    """Generates a clean URL/anchor slug from a heading string."""
    slug = re.sub(r"[^a-zA-Z0-9\s-]", "", text).strip().lower()
    slug = re.sub(r"[\s-]+", "-", slug)
    return slug or "section"


def count_tokens(text: str) -> int:
    """Fast estimation of token count using whitespace word length + 15%."""
    words = len(text.split())
    return int(words * 1.15)


def split_table_rows(table_md: str, max_tokens: int = 400) -> List[str]:
    """Splits an oversized Markdown table while repeating the header row on each part."""
    lines = [l.strip() for l in table_md.strip().split("\n") if l.strip()]
    if len(lines) <= 2:
        return [table_md]

    header_line = lines[0]
    separator_line = lines[1]
    data_lines = lines[2:]

    chunks: List[str] = []
    current_rows: List[str] = []
    current_tokens = count_tokens(header_line + "\n" + separator_line)

    for row in data_lines:
        r_toks = count_tokens(row)
        if current_rows and (current_tokens + r_toks > max_tokens):
            part_md = "\n".join([header_line, separator_line] + current_rows)
            chunks.append(part_md)
            current_rows = [row]
            current_tokens = count_tokens(header_line + "\n" + separator_line + "\n" + row)
        else:
            current_rows.append(row)
            current_tokens += r_toks

    if current_rows:
        part_md = "\n".join([header_line, separator_line] + current_rows)
        chunks.append(part_md)

    return chunks


class WebChunker:
    """Structure-aware chunker adhering to the Stage 2 specification."""

    def __init__(
        self,
        min_tokens: int = 120,
        target_tokens: int = 350,
        max_tokens: int = 500,
        overlap_tokens: int = 50,
        taxonomy: Optional[DomainTaxonomy] = None,
        term_index: Optional[TermIndex] = None,
    ) -> None:
        self.min_tokens = min_tokens
        self.target_tokens = target_tokens
        self.max_tokens = max_tokens
        self.overlap_tokens = overlap_tokens
        self.taxonomy = taxonomy or get_shared_taxonomy()
        self.term_index = term_index or get_shared_term_index()

    def chunk_page(
        self,
        page: ExtractedPage,
        source_id: str,
        license_note: Optional[str] = None,
        parent_page_url: Optional[str] = None,
    ) -> List[Chunk]:
        """Transforms an ExtractedPage into structure-aware, staged Chunk models."""
        host = urlparse(page.canonical_url).netloc.lower()
        md_text = page.markdown_content

        # 1. Parse markdown lines into structured blocks and heading markers
        lines = md_text.split("\n")
        sections = self._parse_heading_sections(lines, page.title)

        all_chunks: List[Chunk] = []

        for sec in sections:
            sec_chunks = self._chunk_section(
                sec=sec,
                page=page,
                host=host,
                source_id=source_id,
                license_note=license_note,
                parent_page_url=parent_page_url,
            )
            all_chunks.extend(sec_chunks)

        # Also incorporate standalone tables if they were not already embedded in markdown
        # (Trafilatura keeps tables in markdown; if any extra tables exist, convert them)
        return all_chunks

    def _parse_heading_sections(
        self, lines: List[str], default_title: str
    ) -> List[Dict[str, Any]]:
        """Parses markdown lines into sections bounded by headings."""
        sections: List[Dict[str, Any]] = []

        # Current hierarchy state
        h_state = {1: default_title or "General", 2: "", 3: "", 4: ""}
        current_blocks: List[str] = []
        current_anchor = slugify(default_title) if default_title else "intro"

        def flush_section(level: int):
            nonlocal current_blocks, current_anchor
            if current_blocks:
                content = "\n\n".join(current_blocks).strip()
                if content:
                    path_parts = [h_state[k] for k in (1, 2, 3, 4) if h_state[k]]
                    sec_path = " > ".join(path_parts) if path_parts else (default_title or "General")
                    h_title = path_parts[-1] if path_parts else (default_title or "General")

                    sections.append({
                        "level": level,
                        "title": h_title,
                        "section_path": sec_path,
                        "anchor": current_anchor,
                        "content": content,
                        "blocks": list(current_blocks),
                    })
                current_blocks = []

        heading_re = re.compile(r"^(#{1,4})\s+(.*)$")

        current_block: List[str] = []

        for line in lines:
            stripped = line.strip()
            h_match = heading_re.match(stripped)

            if h_match:
                # Flush existing paragraph block into current_blocks
                if current_block:
                    current_blocks.append("\n".join(current_block).strip())
                    current_block = []

                hashes, h_text = h_match.groups()
                level = len(hashes)
                clean_h = h_text.strip()

                # Flush section if level <= 2 or boundary change
                if level <= 2 or current_blocks:
                    flush_section(level)

                # Update hierarchy
                h_state[level] = clean_h
                for l in range(level + 1, 5):
                    h_state[l] = ""
                current_anchor = slugify(clean_h)
            elif not stripped:
                # Blank line marks end of paragraph block
                if current_block:
                    current_blocks.append("\n".join(current_block).strip())
                    current_block = []
            else:
                current_block.append(line)

        if current_block:
            current_blocks.append("\n".join(current_block).strip())

        flush_section(level=4)
        return sections

    def _chunk_section(
        self,
        sec: Dict[str, Any],
        page: ExtractedPage,
        host: str,
        source_id: str,
        license_note: Optional[str] = None,
        parent_page_url: Optional[str] = None,
    ) -> List[Chunk]:
        """Chunks content inside a section with target ~350 tokens and ~50 tokens overlap."""
        blocks = sec["blocks"]
        sec_path = sec["section_path"]
        anchor = sec["anchor"]
        sec_title = sec["title"]

        # Determine domain for this section
        domain_ids = self.taxonomy.assign_domain(sec_title) or self.taxonomy.assign_domain(sec_path)
        primary_domain = domain_ids[0] if domain_ids else "general"

        chunks: List[Chunk] = []

        # Accumulator for merging small blocks
        accumulated_text: List[str] = []
        accumulated_tokens = 0
        last_chunk_tail = ""

        def emit_chunk(content: str, block_type: str = "text") -> Chunk:
            # Domain and machinery tagging
            mach = detect_machinery_in_text(content, sec_title, self.term_index)
            eff_domain = primary_domain
            if (eff_domain == "unclassified" or eff_domain == "general") and mach:
                eff_domain = MACHINERY_TO_DOMAIN.get(mach[0], eff_domain)

            eff_domain_ids = [eff_domain] if eff_domain != "unclassified" else domain_ids
            eq_class = detect_equipment_class(eff_domain, mach)
            role = detect_web_chunk_role(sec_title, content)
            topic_tags = extract_topic_tags(content, self.term_index, max_tags=10)

            mach_str = mach[0] if mach else "general"
            embed_text = f"[domain: {eff_domain} | machinery: {mach_str} | role: {role}] {host} | {page.title} > {sec_path}\n{content}"

            # Content hash and injection hygiene
            chunk_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
            is_suspect, _ = check_injection_suspect(content)

            chunk_id = f"web_{hashlib.sha256((page.canonical_url + '_' + sec_path + '_' + str(len(chunks))).encode('utf-8')).hexdigest()[:16]}"

            return Chunk(
                chunk_id=chunk_id,
                doc_id=source_id,
                page=1,
                bbox=[],
                block_type=block_type,
                parent_section_id=sec_title,
                section_title=sec_title,
                domain_ids=eff_domain_ids,
                verification_status="staged",
                content=content,
                embed_text=embed_text,
                machinery=mach,
                equipment_class=eq_class,
                chunk_role=role,
                topic_tags=topic_tags,
                source_type="web",
                source_id=source_id,
                source_url=page.url,
                canonical_url=page.canonical_url,
                page_title=page.title,
                section_path=sec_path,
                heading_anchor=anchor,
                retrieved_at=page.retrieved_at,
                content_hash=chunk_hash,
                doc_status=page.doc_status,
                doc_class=page.doc_class,
                license_note=license_note,
                parent_page_url=parent_page_url,
                injection_suspect=is_suspect or page.injection_suspect,
            )

        for b in blocks:
            b_tokens = count_tokens(b)
            is_table = b.strip().startswith("|") and "\n|" in b

            if is_table:
                # Flush pending text chunk first
                if accumulated_text:
                    full_text = "\n\n".join(accumulated_text)
                    chunks.append(emit_chunk(full_text))
                    accumulated_text = []
                    accumulated_tokens = 0
                    last_chunk_tail = ""

                # Handle table atomicity / split
                if b_tokens > self.max_tokens:
                    table_parts = split_table_rows(b, max_tokens=self.max_tokens)
                    for part in table_parts:
                        chunks.append(emit_chunk(part, block_type="table"))
                else:
                    chunks.append(emit_chunk(b, block_type="table"))
                continue

            # Regular text block handling
            if accumulated_tokens + b_tokens > self.max_tokens:
                if accumulated_tokens >= self.min_tokens:
                    # Flush accumulated chunk
                    chunk_body = "\n\n".join(accumulated_text)
                    chunks.append(emit_chunk(chunk_body))

                    # Compute overlap from tail of emitted chunk (~50 tokens)
                    words = chunk_body.split()
                    overlap_words = words[-40:] if len(words) > 40 else []
                    last_chunk_tail = " ".join(overlap_words)

                    accumulated_text = [last_chunk_tail, b] if last_chunk_tail else [b]
                    accumulated_tokens = count_tokens("\n\n".join(accumulated_text))
                else:
                    # Single block is large: emit directly
                    accumulated_text.append(b)
                    chunk_body = "\n\n".join(accumulated_text)
                    chunks.append(emit_chunk(chunk_body))
                    accumulated_text = []
                    accumulated_tokens = 0
                    last_chunk_tail = ""
            else:
                accumulated_text.append(b)
                accumulated_tokens += b_tokens

        # Flush any remaining text in the section
        if accumulated_text:
            chunk_body = "\n\n".join(accumulated_text)
            # If tiny remainder and previous chunk exists in this section, merge into previous
            if accumulated_tokens < self.min_tokens and chunks and chunks[-1].block_type == "text":
                prev = chunks[-1]
                prev.content += "\n\n" + chunk_body
                prev.embed_text = f"[domain: {prev.domain_ids[0] if prev.domain_ids else 'general'} | machinery: {prev.machinery[0] if prev.machinery else 'general'} | role: {prev.chunk_role}] {host} | {page.title} > {sec_path}\n{prev.content}"
                prev.content_hash = hashlib.sha256(prev.content.encode("utf-8")).hexdigest()
            else:
                chunks.append(emit_chunk(chunk_body))

        return chunks


_DEFAULT_CHUNKER = WebChunker()


def chunk_web_page(
    page: ExtractedPage,
    source_id: str = "web",
    max_chunk_tokens: int = 350,
    max_hard_tokens: int = 500,
    license_note: Optional[str] = None,
    parent_page_url: Optional[str] = None,
) -> List[Chunk]:
    """Convenience function for structure-aware web page chunking."""
    chunker = WebChunker(target_tokens=max_chunk_tokens, max_tokens=max_hard_tokens)
    return chunker.chunk_page(
        page=page,
        source_id=source_id,
        license_note=license_note,
        parent_page_url=parent_page_url,
    )
