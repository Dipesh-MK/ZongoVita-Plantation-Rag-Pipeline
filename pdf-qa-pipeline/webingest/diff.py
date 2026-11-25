"""Chunk-level diffing between page revisions."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from storage.models import Chunk


@dataclass
class ChunkDiffResult:
    """Result of diffing chunks between an old and a new page revision."""

    added_chunks: List[Chunk] = field(default_factory=list)
    modified_chunks: List[Tuple[Chunk, Chunk]] = field(default_factory=list)  # (old_chunk, new_chunk)
    deleted_chunks: List[Chunk] = field(default_factory=list)
    unchanged_chunks: List[Chunk] = field(default_factory=list)
    summary: str = ""

    def compute_summary(self) -> str:
        parts: List[str] = []
        if self.added_chunks:
            parts.append(f"+{len(self.added_chunks)} chunks")
        if self.deleted_chunks:
            parts.append(f"-{len(self.deleted_chunks)} chunks")
        if self.modified_chunks:
            parts.append(f"~{len(self.modified_chunks)} modified")
        if not parts:
            return "No chunk changes"
        return ", ".join(parts)


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def diff_chunks(
    old_chunks: Sequence[Chunk],
    new_chunks: Sequence[Chunk],
) -> ChunkDiffResult:
    """Compares chunks between two versions of the same page.

    Identifies added, modified, deleted, and unchanged chunks.
    Matches primarily on exact content hash, then (heading_anchor, section_path)
    or structural location, and classifies as modified if content differs,
    or unchanged if content matches.
    """
    res = ChunkDiffResult()

    if not old_chunks and not new_chunks:
        res.summary = res.compute_summary()
        return res

    if not old_chunks:
        res.added_chunks = list(new_chunks)
        res.summary = res.compute_summary()
        return res

    if not new_chunks:
        res.deleted_chunks = list(old_chunks)
        res.summary = res.compute_summary()
        return res

    old_unmatched = list(old_chunks)
    new_unmatched = list(new_chunks)

    # 1. Exact content hash matches
    exact_matched_old = set()
    exact_matched_new = set()

    for n_idx, n_chunk in enumerate(new_unmatched):
        n_hash = n_chunk.content_hash or _content_hash(n_chunk.content)
        for o_idx, o_chunk in enumerate(old_unmatched):
            if o_idx in exact_matched_old:
                continue
            o_hash = o_chunk.content_hash or _content_hash(o_chunk.content)
            if o_hash == n_hash:
                res.unchanged_chunks.append(n_chunk)
                exact_matched_old.add(o_idx)
                exact_matched_new.add(n_idx)
                break

    remaining_old = [c for idx, c in enumerate(old_unmatched) if idx not in exact_matched_old]
    remaining_new = [c for idx, c in enumerate(new_unmatched) if idx not in exact_matched_new]

    # 2. Heading anchor / section path matches -> Modified
    mod_matched_old = set()
    mod_matched_new = set()

    for n_idx, n_chunk in enumerate(remaining_new):
        n_anchor = n_chunk.heading_anchor or ""
        n_sec = n_chunk.section_path or ""
        for o_idx, o_chunk in enumerate(remaining_old):
            if o_idx in mod_matched_old:
                continue
            o_anchor = o_chunk.heading_anchor or ""
            o_sec = o_chunk.section_path or ""

            is_anchor_match = n_anchor and o_anchor and n_anchor == o_anchor
            is_sec_match = n_sec and o_sec and n_sec == o_sec

            if is_anchor_match or is_sec_match:
                res.modified_chunks.append((o_chunk, n_chunk))
                mod_matched_old.add(o_idx)
                mod_matched_new.add(n_idx)
                break

    # 3. Position-based fallback only if neither has an explicit anchor
    still_old = [c for idx, c in enumerate(remaining_old) if idx not in mod_matched_old]
    still_new = [c for idx, c in enumerate(remaining_new) if idx not in mod_matched_new]

    if len(still_old) == 1 and len(still_new) == 1:
        o_c, n_c = still_old[0], still_new[0]
        if not o_c.heading_anchor and not n_c.heading_anchor:
            res.modified_chunks.append((o_c, n_c))
            still_old = []
            still_new = []

    # Any remaining in still_new are added
    res.added_chunks.extend(still_new)
    # Any remaining in still_old are deleted
    res.deleted_chunks.extend(still_old)

    res.summary = res.compute_summary()
    return res
