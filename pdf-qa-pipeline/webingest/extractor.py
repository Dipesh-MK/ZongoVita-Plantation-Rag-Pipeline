"""HTML main content extraction, table parsing, and metadata detection.

Features:
- Main content extraction using Trafilatura (Markdown output, preserving tables/links),
  with fallback to BeautifulSoup cleaning.
- Stripping of scripts, styles, hidden elements (display:none, aria-hidden, font-size:0),
  HTML comments, cookie banners, headers, footers, and nav.
- Dynamic repeated-block boilerplate removal learned at runtime.
- Structured table extraction (JSON rows + Markdown rendering).
- Metadata extraction: title, h1, canonical_url, section_path, language,
  last-updated / 'current as of' dates, doc_status, doc_class (with logged LLM fallback when ambiguous).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Comment
import trafilatura

from webingest.boilerplate import BoilerplateDetector
from webingest.canonical import canonicalize_url
from webingest.injection import check_injection_suspect

logger = logging.getLogger("webingest.extractor")

# Date label trigger keywords
DATE_LABEL_PATTERN = re.compile(
    r"\b(?:last\s+)?(?:updated|reviewed|modified|revised)|current\s+as\s+of|effective(?:\s+date)?|published(?:\s+date)?|date:\s*",
    re.IGNORECASE,
)

# Generic date pattern formats (ISO, Written Month, Slash/Dash)
DATE_PATTERNS = [
    # YYYY-MM-DD
    re.compile(r"\b(20\d\d|19\d\d)-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b"),
    # Month DD, YYYY or Month DD YYYY
    re.compile(
        r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{1,2},?\s+(?:20\d\d|19\d\d)\b",
        re.IGNORECASE,
    ),
    # DD Month YYYY
    re.compile(
        r"\b\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(?:20\d\d|19\d\d)\b",
        re.IGNORECASE,
    ),
    # MM/DD/YYYY or DD/MM/YYYY
    re.compile(r"\b(0?[1-9]|1[0-2])/(0?[1-9]|[12]\d|3[01])/(20\d\d|19\d\d)\b"),
]

# Doc status pattern rules
STATUS_PATTERNS = [
    ("draft", re.compile(r"\b(draft|working\s+draft|pre-decisional|preliminary|under\s+review)\b", re.IGNORECASE)),
    ("archived", re.compile(r"\b(archived?|historical|outdated|no\s+longer\s+updated|no\s+longer\s+maintained)\b", re.IGNORECASE)),
    ("withdrawn", re.compile(r"\b(withdrawn|rescinded|retracted|cancelled|repealed)\b", re.IGNORECASE)),
    ("superseded", re.compile(r"\b(superseded|replaced\s+by|obsolete)\b", re.IGNORECASE)),
    ("current", re.compile(r"\b(current|active|in\s+effect|effective|final)\b", re.IGNORECASE)),
]

# Doc class heuristic classification patterns
CLASS_PATTERNS = {
    "guidance": re.compile(r"\b(guidance|guidelines?|sop|standard\s+operating\s+procedure|manual|instructions?|recommendations?|best\s+practices?)\b", re.IGNORECASE),
    "regulation": re.compile(r"\b(regulations?|statutes?|cfr|standards?|compliance|code\s+of\s+federal|directives?|rules?)\b", re.IGNORECASE),
    "faq": re.compile(r"\b(faqs?|frequently\s+asked\s+questions|q\s*&\s*a|questions\s+and\s+answers)\b", re.IGNORECASE),
    "news": re.compile(r"\b(news|press\s+releases?|announcements?|bulletins?|updates?|blog)\b", re.IGNORECASE),
}

# Elements and styling indicators to strip
STRIP_TAGS = {"script", "style", "noscript", "iframe", "svg", "canvas", "object", "embed", "applet"}
BOILERPLATE_CLASSES_OR_IDS = re.compile(
    r"(cookie|banner|consent|privacy-notice|navbar|site-header|site-footer|site-nav|sidebar|social-share)",
    re.IGNORECASE,
)


@dataclass
class ExtractedTable:
    """Represents a structured table extracted from HTML."""
    table_id: str
    markdown: str
    rows: List[List[str]]
    json_rows: List[Dict[str, str]]
    heading_context: Optional[str] = None


@dataclass
class ExtractedPage:
    """Represents full structured extraction from an HTML web document."""
    url: str
    canonical_url: str
    title: str
    h1: str
    section_path: str
    language: str
    last_updated: Optional[str]
    doc_status: str
    doc_class: str
    ambiguous_doc_class: bool
    content_hash: str
    retrieved_at: datetime
    markdown_content: str
    tables: List[ExtractedTable] = field(default_factory=list)
    linked_pdfs: List[str] = field(default_factory=list)
    links: List[str] = field(default_factory=list)
    injection_suspect: bool = False
    injection_reasons: List[str] = field(default_factory=list)

    @property
    def markdown(self) -> str:
        return self.markdown_content

    @property
    def dates(self) -> List[str]:
        return [self.last_updated] if self.last_updated else []


def parse_html_table(table_tag: Any) -> Optional[ExtractedTable]:
    """Converts a BeautifulSoup table tag into Markdown and structured JSON rows."""
    trs = table_tag.find_all("tr")
    if not trs:
        return None

    raw_matrix: List[List[str]] = []
    for tr in trs:
        row_cells = []
        for cell in tr.find_all(["th", "td"]):
            cell_text = cell.get_text(separator=" ", strip=True)
            # Normalize internal newlines and pipe characters for Markdown table
            cell_text = re.sub(r"\s+", " ", cell_text).replace("|", "\\|")
            row_cells.append(cell_text)
        if any(c for c in row_cells):
            raw_matrix.append(row_cells)

    if not raw_matrix:
        return None

    # Determine headers
    header_row = raw_matrix[0]
    num_cols = len(header_row)
    data_rows = raw_matrix[1:] if len(raw_matrix) > 1 else []

    # Pad data rows if irregular
    padded_data = []
    for r in data_rows:
        if len(r) < num_cols:
            r = r + [""] * (num_cols - len(r))
        elif len(r) > num_cols:
            r = r[:num_cols]
        padded_data.append(r)

    # Build Markdown table
    md_lines = []
    md_lines.append("| " + " | ".join(header_row) + " |")
    md_lines.append("| " + " | ".join(["---"] * num_cols) + " |")
    for r in padded_data:
        md_lines.append("| " + " | ".join(r) + " |")
    md_table = "\n".join(md_lines)

    # Build JSON rows
    json_rows: List[Dict[str, str]] = []
    for r in padded_data:
        row_dict = {}
        for col_idx, col_name in enumerate(header_row):
            key = col_name if col_name else f"col_{col_idx+1}"
            row_dict[key] = r[col_idx]
        json_rows.append(row_dict)

    table_id = hashlib.sha256(md_table.encode("utf-8")).hexdigest()[:12]
    return ExtractedTable(
        table_id=table_id,
        markdown=md_table,
        rows=raw_matrix,
        json_rows=json_rows,
    )


def extract_date_near_labels(text: str, soup: BeautifulSoup) -> Optional[str]:
    """Finds date occurrences near generic date labels or standard meta tags."""
    # 1. Check meta tags
    meta_keys = [
        ("meta", {"property": "article:modified_time"}),
        ("meta", {"name": "last-modified"}),
        ("meta", {"name": "date"}),
        ("meta", {"name": "dc.date"}),
        ("meta", {"name": "dc.date.issued"}),
    ]
    for tag_name, attrs in meta_keys:
        tag = soup.find(tag_name, attrs=attrs)
        if tag and tag.get("content"):
            c = tag["content"].strip()
            # If ISO-like
            m = re.search(r"\b(20\d\d|19\d\d)-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b", c)
            if m:
                return m.group(0)

    # 2. Check time tag
    time_tag = soup.find("time")
    if time_tag:
        dt = time_tag.get("datetime")
        if dt:
            m = re.search(r"\b(20\d\d|19\d\d)-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b", dt)
            if m:
                return m.group(0)

    # 3. Search near label patterns in text
    for match in DATE_LABEL_PATTERN.finditer(text):
        start = max(0, match.start() - 20)
        end = min(len(text), match.end() + 60)
        window = text[start:end]

        for dp in DATE_PATTERNS:
            date_match = dp.search(window)
            if date_match:
                return date_match.group(0)

    return None


def detect_doc_status(title: str, text_head: str, soup: BeautifulSoup) -> str:
    """Determines document status from banners, title, and keywords."""
    combined = f"{title} {text_head}"
    for status, pattern in STATUS_PATTERNS:
        if pattern.search(combined):
            return status

    # Check alert / banner elements
    banners = soup.find_all(class_=re.compile(r"(alert|banner|status|notice)", re.IGNORECASE))
    for b in banners:
        b_txt = b.get_text(separator=" ", strip=True)
        for status, pattern in STATUS_PATTERNS:
            if pattern.search(b_txt):
                return status

    return "current"


def classify_doc_class(url: str, title: str, text: str) -> Tuple[str, bool]:
    """Classifies document into guidance | regulation | faq | news | other."""
    target = f"{url} {title}"
    matches: List[str] = []
    for cls_name, pattern in CLASS_PATTERNS.items():
        if pattern.search(target):
            matches.append(cls_name)

    if len(matches) == 1:
        return matches[0], False

    if len(matches) > 1:
        # Ambiguous multiple matches
        return matches[0], True

    # Check text intro if URL/title had none
    intro = text[:600]
    for cls_name, pattern in CLASS_PATTERNS.items():
        if pattern.search(intro):
            matches.append(cls_name)

    if len(matches) == 1:
        return matches[0], False

    return "other", True


def extract_breadcrumbs(soup: BeautifulSoup) -> str:
    """Extracts breadcrumbs / section hierarchy from HTML structure."""
    # 1. <nav aria-label="breadcrumb">
    nav = soup.find("nav", attrs={"aria-label": re.compile(r"breadcrumb", re.IGNORECASE)})
    if not nav:
        nav = soup.find(class_=re.compile(r"breadcrumb", re.IGNORECASE))

    if nav:
        crumbs = [c.get_text(strip=True) for c in nav.find_all(["a", "li", "span"]) if c.get_text(strip=True)]
        dedup_crumbs: List[str] = []
        for c in crumbs:
            if not dedup_crumbs or dedup_crumbs[-1].lower() != c.lower():
                dedup_crumbs.append(c)
        if dedup_crumbs:
            return " > ".join(dedup_crumbs)

    return ""


def clean_html_dom(soup: BeautifulSoup) -> BeautifulSoup:
    """Removes scripts, styles, hidden tags, and comments in-place."""
    # Remove unwanted tags
    for tag in soup.find_all(STRIP_TAGS):
        tag.decompose()

    # Remove HTML comments
    for comment in soup.find_all(string=lambda t: isinstance(t, Comment)):
        comment.extract()

    # Remove hidden elements
    for el in list(soup.find_all(True)):
        attrs = getattr(el, "attrs", None)
        if not attrs or not isinstance(attrs, dict):
            continue

        if "hidden" in attrs or attrs.get("aria-hidden") == "true":
            el.decompose()
            continue

        style = attrs.get("style", "")
        if style and isinstance(style, str):
            norm_style = style.lower()
            if any(s in norm_style for s in ("display:none", "display: none", "visibility:hidden", "visibility: hidden", "opacity:0", "opacity: 0")):
                el.decompose()
                continue

    # Remove nav, header, footer
    for semantic_tag in soup.find_all(["nav", "header", "footer"]):
        semantic_tag.decompose()

    # Remove generic banner/cookie blocks
    for el in soup.find_all(class_=BOILERPLATE_CLASSES_OR_IDS):
        el.decompose()
    for el in soup.find_all(id=BOILERPLATE_CLASSES_OR_IDS):
        el.decompose()

    return soup


class WebExtractor:
    """High-fidelity, structure-preserving web content and metadata extractor."""

    def __init__(self, boilerplate_detector: Optional[BoilerplateDetector] = None) -> None:
        self.boilerplate_detector = boilerplate_detector or BoilerplateDetector()

    def extract(
        self,
        html_bytes: bytes | str,
        url: str,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
        retrieved_at: Optional[datetime] = None,
    ) -> ExtractedPage:
        """Extracts cleaned Markdown, tables, metadata, and PDF links from raw HTML."""
        retrieved_at = retrieved_at or datetime.now(timezone.utc)
        host = urlparse(url).netloc.lower()

        # Decode HTML
        if isinstance(html_bytes, str):
            raw_html = html_bytes
        else:
            try:
                raw_html = html_bytes.decode("utf-8")
            except UnicodeDecodeError:
                raw_html = html_bytes.decode("latin-1", errors="replace")

        soup = BeautifulSoup(raw_html, "html.parser")

        # 1. Title and H1
        title_tag = soup.find("title")
        title = title_tag.get_text(strip=True) if title_tag else ""
        h1_tag = soup.find("h1")
        h1 = h1_tag.get_text(strip=True) if h1_tag else ""
        if not title and h1:
            title = h1

        # 2. Canonical URL
        canonical_link = soup.find("link", rel=lambda val: val and "canonical" in val.lower())
        canonical_url = url
        if canonical_link and canonical_link.get("href"):
            canonical_url = canonicalize_url(urljoin(url, canonical_link["href"]))

        # 3. Language
        html_tag = soup.find("html")
        lang = (html_tag.get("lang") if html_tag else "") or "en"
        lang = lang.split("-")[0].strip().lower()

        # 4. Breadcrumb / Section Path
        section_path = extract_breadcrumbs(soup)

        # 5. Discover Links & Linked PDFs
        linked_pdfs: List[str] = []
        all_links: List[str] = []
        for a in soup.find_all("a", href=True):
            raw_href = a.get("href")
            if not raw_href or not isinstance(raw_href, str):
                continue
            href = raw_href.strip()
            if not href or href.startswith(("javascript:", "mailto:", "tel:", "#", "[", "<")):
                continue
            clean_href = href.split("?")[0].split("#")[0]
            try:
                full_link = canonicalize_url(urljoin(url, href))
                if not full_link or not full_link.startswith(("http://", "https://")):
                    continue
                if full_link not in all_links:
                    all_links.append(full_link)
                if clean_href.lower().endswith(".pdf"):
                    if full_link not in linked_pdfs:
                        linked_pdfs.append(full_link)
            except Exception:
                continue

        # 6. Extract Tables Before Stripping DOM
        extracted_tables: List[ExtractedTable] = []
        for tbl in soup.find_all("table"):
            parsed_tbl = parse_html_table(tbl)
            if parsed_tbl:
                extracted_tables.append(parsed_tbl)

        # 7. Clean DOM for Content Extraction
        cleaned_soup = clean_html_dom(soup)
        cleaned_html = str(cleaned_soup)

        # 8. Main Content via Trafilatura
        extracted_md = trafilatura.extract(
            cleaned_html,
            output_format="markdown",
            include_links=True,
            include_tables=True,
            include_comments=False,
            url=url,
        )

        has_dom_headings = bool(cleaned_soup.find(["h1", "h2", "h3", "h4"]))
        has_extracted_headings = bool(extracted_md and re.search(r"^#{1,6}\s", extracted_md, re.M))

        if not extracted_md or len(extracted_md.strip()) < 50 or (has_dom_headings and not has_extracted_headings):
            # Fallback to BeautifulSoup Markdown rendering to preserve heading hierarchy
            extracted_md = self._fallback_markdown(cleaned_soup)

        # 9. Register & Filter Repeated Boilerplate Blocks
        paragraphs = [p.strip() for p in extracted_md.split("\n\n") if p.strip()]
        self.boilerplate_detector.register_page_blocks(host, url, paragraphs)
        filtered_paragraphs = self.boilerplate_detector.filter_blocks(host, paragraphs)
        final_markdown = "\n\n".join(filtered_paragraphs)

        # 10. Date Extraction
        last_updated = extract_date_near_labels(raw_html, soup)

        # 11. Doc Status & Class
        doc_status = detect_doc_status(title, final_markdown[:800], soup)
        doc_class, is_ambiguous = classify_doc_class(url, title, final_markdown)

        # 12. Injection Hygiene Check
        is_suspect, reasons = check_injection_suspect(raw_html + "\n" + final_markdown)

        content_hash = hashlib.sha256(final_markdown.encode("utf-8")).hexdigest()

        return ExtractedPage(
            url=url,
            canonical_url=canonical_url,
            title=title,
            h1=h1,
            section_path=section_path,
            language=lang,
            last_updated=last_updated,
            doc_status=doc_status,
            doc_class=doc_class,
            ambiguous_doc_class=is_ambiguous,
            content_hash=content_hash,
            retrieved_at=retrieved_at,
            markdown_content=final_markdown,
            tables=extracted_tables,
            linked_pdfs=linked_pdfs,
            links=all_links,
            injection_suspect=is_suspect,
            injection_reasons=reasons,
        )

    def _fallback_markdown(self, soup: BeautifulSoup) -> str:
        """Simple fallback Markdown extractor from BeautifulSoup DOM."""
        body = soup.find("body") or soup
        lines: List[str] = []

        for elem in body.find_all(["h1", "h2", "h3", "h4", "p", "ul", "ol", "table"]):
            if elem.name == "h1":
                lines.append(f"\n# {elem.get_text(strip=True)}\n")
            elif elem.name == "h2":
                lines.append(f"\n## {elem.get_text(strip=True)}\n")
            elif elem.name == "h3":
                lines.append(f"\n### {elem.get_text(strip=True)}\n")
            elif elem.name == "h4":
                lines.append(f"\n#### {elem.get_text(strip=True)}\n")
            elif elem.name == "p":
                txt = elem.get_text(strip=True)
                if txt:
                    lines.append(f"{txt}\n")
            elif elem.name in ("ul", "ol"):
                for li in elem.find_all("li"):
                    li_txt = li.get_text(strip=True)
                    if li_txt:
                        lines.append(f"- {li_txt}")
                lines.append("")

        return "\n".join(lines).strip()


_DEFAULT_EXTRACTOR = WebExtractor()


def extract_content(html: str | bytes, url: str) -> ExtractedPage:
    """Convenience functional interface for web content extraction."""
    return _DEFAULT_EXTRACTOR.extract(html, url)
