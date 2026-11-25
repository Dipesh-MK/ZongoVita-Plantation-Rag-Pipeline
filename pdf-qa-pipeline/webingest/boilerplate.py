"""Boilerplate and repeated block detector learned dynamically at runtime.

Learns repeated text blocks across pages of the same host at runtime without
any hardcoded selectors, hosts, or template signatures.
"""

from __future__ import annotations

import hashlib
import re
from typing import Dict, List, Optional, Set


def normalize_block(text: str) -> str:
    """Normalizes text for fuzzy boilerplate matching."""
    text = text.strip().lower()
    # Collapse whitespace
    text = re.sub(r"\s+", " ", text)
    # Remove leading/trailing non-alphanumeric
    text = re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", text)
    return text


def hash_block(text: str) -> str:
    """Computes a SHA-256 fingerprint for a normalized block."""
    norm = normalize_block(text)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


class BoilerplateDetector:
    """Learns and filters repetitive blocks across pages belonging to a host."""

    def __init__(self, repetition_threshold: float = 0.5, min_pages_to_learn: int = 2) -> None:
        self.repetition_threshold = repetition_threshold
        self.min_pages_to_learn = min_pages_to_learn
        # host -> block_hash -> set of page_urls
        self._block_pages: Dict[str, Dict[str, Set[str]]] = {}
        # host -> set of all registered page_urls
        self._host_pages: Dict[str, Set[str]] = {}

    def register_page_blocks(self, host: str, page_url: str, blocks: List[str]) -> None:
        """Registers the blocks of a page to train the frequency model for that host."""
        if host not in self._host_pages:
            self._host_pages[host] = set()
            self._block_pages[host] = {}

        self._host_pages[host].add(page_url)

        seen_on_page: Set[str] = set()
        for b in blocks:
            b_norm = normalize_block(b)
            # Only track blocks of non-trivial length (e.g. > 20 chars)
            if len(b_norm) < 20:
                continue
            b_hash = hash_block(b)
            if b_hash in seen_on_page:
                continue
            seen_on_page.add(b_hash)

            if b_hash not in self._block_pages[host]:
                self._block_pages[host][b_hash] = set()
            self._block_pages[host][b_hash].add(page_url)

    def is_repeated(self, host: str, block: str) -> bool:
        """Determines if a block is repeated across more than the repetition threshold."""
        if host not in self._host_pages:
            return False

        total_pages = len(self._host_pages[host])
        if total_pages < self.min_pages_to_learn:
            return False

        b_norm = normalize_block(block)
        if len(b_norm) < 20:
            return False

        b_hash = hash_block(block)
        pages_with_block = len(self._block_pages.get(host, {}).get(b_hash, set()))
        ratio = pages_with_block / total_pages
        return ratio >= self.repetition_threshold

    def filter_blocks(self, host: str, blocks: List[str]) -> List[str]:
        """Filters out learned boilerplate blocks from a sequence of content blocks."""
        return [b for b in blocks if not self.is_repeated(host, b)]
