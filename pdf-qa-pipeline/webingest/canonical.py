"""URL canonicalization, normalization, and deduplication utilities.

Strips tracking parameters, fragments, normalizes index files, sorts query params,
and extracts <link rel="canonical"> from HTML.
"""

from __future__ import annotations

import posixpath
import re
from html.parser import HTMLParser
from typing import Optional
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlparse, urlunparse

# Common tracking and advertising query parameter prefixes / names
TRACKING_PARAMS = frozenset({
    "fbclid",
    "gclid",
    "gclsrc",
    "dclid",
    "zanpid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "_hsenc",
    "_hsmi",
    "_openstat",
    "igshid",
    "yclid",
    "wbraid",
    "gbraid",
    "ref",
    "source",
})

INDEX_FILENAMES = frozenset({
    "index.html",
    "index.htm",
    "index.php",
    "default.html",
    "default.htm",
})


def is_tracking_param(param_name: str) -> bool:
    """Checks if a query parameter is an analytics/tracking artifact."""
    lower = param_name.lower()
    if lower.startswith("utm_"):
        return True
    return lower in TRACKING_PARAMS


def canonicalize_url(url: str, base_url: Optional[str] = None) -> str:
    """Canonicalizes and normalizes a URL.

    - Resolves relative URLs against base_url
    - Enforces lowercase scheme and host
    - Strips fragments
    - Strips standard ports (:80, :443)
    - Normalizes index filenames (e.g. /index.html -> /)
    - Collapses consecutive slashes
    - Strips marketing/tracking query parameters
    - Sorts remaining query parameters lexicographically
    - Strips trailing slash on path components (except root /)
    """
    if not url or not isinstance(url, str):
        return ""

    url = url.strip()
    if base_url:
        url = urljoin(base_url, url)

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return ""

    netloc = parsed.netloc.lower()
    # Strip default ports
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]

    # Normalize path
    path = parsed.path or "/"
    # Collapse double slashes
    path = re.sub(r"/{2,}", "/", path)

    # Normalize index files
    dir_path, filename = posixpath.split(path)
    if filename.lower() in INDEX_FILENAMES:
        path = dir_path + ("/" if not dir_path.endswith("/") else "")

    # Strip trailing slash if path != "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")

    # Normalize query parameters: strip tracking and sort
    query_items = parse_qsl(parsed.query, keep_blank_values=False)
    filtered_items = [
        (k, v) for k, v in query_items if not is_tracking_param(k)
    ]
    filtered_items.sort(key=lambda item: (item[0], item[1]))
    new_query = urlencode(filtered_items)

    # Reassemble without fragment
    return urlunparse((scheme, netloc, path, "", new_query, ""))


class CanonicalLinkExtractor(HTMLParser):
    """Minimal streaming parser extracting <link rel='canonical' href='...'>."""

    def __init__(self) -> None:
        super().__init__()
        self.canonical_url: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if self.canonical_url:
            return
        if tag.lower() == "link":
            attr_dict = {k.lower(): (v or "") for k, v in attrs}
            rel = attr_dict.get("rel", "").lower()
            if "canonical" in rel.split():
                href = attr_dict.get("href")
                if href:
                    self.canonical_url = href.strip()


def extract_canonical_link(html_content: str, current_url: str) -> Optional[str]:
    """Inspects HTML for <link rel='canonical' href='...'> and normalizes it."""
    if not html_content or "<link" not in html_content.lower():
        return None

    parser = CanonicalLinkExtractor()
    try:
        # Feed up to first 64KB where <head> usually resides
        parser.feed(html_content[:65536])
    except Exception:
        pass

    if parser.canonical_url:
        resolved = canonicalize_url(parser.canonical_url, base_url=current_url)
        if resolved:
            return resolved
    return None
