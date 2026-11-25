"""Citation formatting for web chunks, web PDFs, and legacy PDF documents."""

from __future__ import annotations

from typing import Any, Dict, Optional
from urllib.parse import urlparse


def format_chat_citation(citation: Dict[str, Any]) -> str:
    """Formats citation string based on source type.

    - Web chunk: "[Web: <title> (<host>)#<anchor>](<url>) [verified <date>]"
    - Web PDF: "[PDF: <title>, p.<page>](<url>) [verified <date>]"
    - Legacy PDF: Unchanged legacy citation format.
    """
    source_type = str(citation.get("source_type") or "pdf").lower()
    title = citation.get("page_title") or citation.get("doc_title") or "Source"
    if title.startswith("[domain:"):
        parts = title.split("|")
        title = parts[-1].strip()

    verified_date = citation.get("verified_date") or citation.get("decided_at")
    if verified_date and "T" in str(verified_date):
        verified_date = str(verified_date).split("T")[0]
    elif verified_date:
        verified_date = str(verified_date).split(" ")[0]

    date_suffix = f" [verified {verified_date}]" if verified_date else ""

    if source_type == "web":
        url = citation.get("canonical_url") or citation.get("source_url") or "#"
        host = urlparse(url).netloc
        anchor = citation.get("heading_anchor")
        anchor_part = f"#{anchor}" if anchor else ""
        return f"[Web: {title} ({host}){anchor_part}]({url}){date_suffix}"

    elif source_type == "web_pdf":
        url = citation.get("source_url") or "#"
        page = citation.get("page")
        page_val = int(page) if page is not None else 1
        return f"[PDF: {title}, p.{page_val}]({url}){date_suffix}"

    else:
        # Legacy PDF citation format must not change
        page = citation.get("page")
        page_str = f"p. {int(page) + 1}" if page is not None else "p. 1"
        sec = citation.get("section_title")
        sec_str = f" - {sec}" if sec else ""
        return f"[{title}, {page_str}{sec_str}]"
