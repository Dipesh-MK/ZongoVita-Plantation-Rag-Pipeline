"""Sitemap discovery and parsing (XML and gzip XML sitemaps).

Supports <urlset> and recursive <sitemapindex> traversal.
"""

from __future__ import annotations

import gzip
import logging
import xml.etree.ElementTree as ET
from typing import List, Set, Tuple

from webingest.canonical import canonicalize_url

logger = logging.getLogger("webingest.sitemap")


def strip_namespace(tag: str) -> str:
    """Removes XML namespace prefix if present, e.g. '{...}loc' -> 'loc'."""
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def parse_sitemap_xml(xml_bytes: bytes, base_url: str) -> Tuple[List[str], List[str]]:
    """Parses sitemap XML bytes into (page_urls, sub_sitemap_urls)."""
    # Check for gzip header
    if xml_bytes.startswith(b"\x1f\x8b"):
        try:
            xml_bytes = gzip.decompress(xml_bytes)
        except Exception as e:
            logger.warning("Failed to decompress gzipped sitemap: %s", e)
            return [], []

    page_urls: list[str] = []
    sub_sitemaps: list[str] = []

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as e:
        logger.debug("XML parse error reading sitemap from %s: %s", base_url, e)
        return [], []

    root_tag = strip_namespace(root.tag).lower()

    if root_tag == "sitemapindex":
        for sitemap_node in root:
            if strip_namespace(sitemap_node.tag).lower() == "sitemap":
                for child in sitemap_node:
                    if strip_namespace(child.tag).lower() == "loc" and child.text:
                        sub_url = canonicalize_url(child.text.strip(), base_url=base_url)
                        if sub_url:
                            sub_sitemaps.append(sub_url)

    elif root_tag == "urlset":
        for url_node in root:
            if strip_namespace(url_node.tag).lower() == "url":
                for child in url_node:
                    if strip_namespace(child.tag).lower() == "loc" and child.text:
                        page_url = canonicalize_url(child.text.strip(), base_url=base_url)
                        if page_url:
                            page_urls.append(page_url)

    return page_urls, sub_sitemaps


def discover_sitemap_urls(
    fetcher: Any,
    sitemap_seeds: List[str],
    max_sitemaps: int = 15,
) -> List[str]:
    """Traverses sitemaps and sitemap indexes, returning all page URLs found."""
    visited_sitemaps: Set[str] = set()
    sitemap_queue = list(sitemap_seeds)
    all_page_urls: Set[str] = set()

    while sitemap_queue and len(visited_sitemaps) < max_sitemaps:
        sitemap_url = sitemap_queue.pop(0)
        canonical_sitemap = canonicalize_url(sitemap_url)
        if not canonical_sitemap or canonical_sitemap in visited_sitemaps:
            continue

        visited_sitemaps.add(canonical_sitemap)
        result = fetcher.fetch(canonical_sitemap, check_robots=False)
        if result.status_code != 200 or not result.content:
            continue

        pages, sub_sitemaps = parse_sitemap_xml(result.content, canonical_sitemap)
        all_page_urls.update(pages)
        for sub in sub_sitemaps:
            if sub not in visited_sitemaps and sub not in sitemap_queue:
                sitemap_queue.append(sub)

    return sorted(all_page_urls)
