"""Change detection, markdown normalization, versioning, and unified diff generator.

Features:
- SHA-256 computation over normalized markdown (whitespace collapsed, dynamic timestamp lines excluded).
- Change classification: NEW | CHANGED | UNCHANGED | REMOVED.
- False-removal guard: skips removal if crawled count is 0 or < 50% of previous active pages.
- Unified diff generation saved to data/web/changes/<date>/<source>/<slug>.diff
- Append changelog entries to data/web/changes/changelog.md
"""

from __future__ import annotations

import difflib
import hashlib
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

from webingest.config import DEFAULT_CHANGES_DIR
from webingest.db import CrawlDB
from webingest.models import Page, PageRecord, PageVersion, RunRecord, utc_now_iso

logger = logging.getLogger("webingest.change_detector")

DYNAMIC_LINE_PATTERN = re.compile(
    r"^(?:last\s+)?(?:updated|reviewed|modified|revised|current\s+as\s+of|page\s+last\s+reviewed)[:\s].*$",
    re.IGNORECASE | re.MULTILINE,
)


def normalize_markdown_for_hash(markdown: str) -> str:
    """Normalizes markdown for hashing by collapsing whitespace and stripping dynamic dates."""
    if not markdown:
        return ""
    # Strip dynamic timestamp lines
    text = DYNAMIC_LINE_PATTERN.sub("", markdown)
    # Normalize excessive whitespace and line breaks
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def compute_content_hash(markdown: str) -> str:
    """Computes SHA-256 hash of normalized markdown."""
    norm = normalize_markdown_for_hash(markdown)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def generate_slug_from_url(url: str) -> str:
    """Creates a filesystem-safe slug from a URL."""
    parsed = urlparse(url)
    path = parsed.path.strip("/").replace("/", "_")
    if not path:
        path = "index"
    # Keep alphanumeric, underscores, hyphens
    slug = re.sub(r"[^a-zA-Z0-9_\-]", "", path)
    return slug[:100]


def save_unified_diff(
    source_name: str,
    url: str,
    old_markdown: str,
    new_markdown: str,
    base_dir: Optional[Path | str] = None,
) -> Path:
    """Writes a unified diff to data/web/changes/<date>/<source>/<slug>.diff and appends to changelog."""
    root = Path(base_dir or DEFAULT_CHANGES_DIR).resolve()
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    source_dir = root / today_str / re.sub(r"[^a-zA-Z0-9_\-]", "_", source_name)
    source_dir.mkdir(parents=True, exist_ok=True)

    slug = generate_slug_from_url(url)
    now_time = datetime.now(timezone.utc).strftime("%H%M%S")
    base_diff_file = source_dir / f"{slug}.diff"

    # If a diff file already exists for this slug today, generate a timestamped file to preserve history
    if base_diff_file.exists():
        diff_file = source_dir / f"{slug}_{now_time}.diff"
    else:
        diff_file = base_diff_file

    old_lines = old_markdown.splitlines(keepends=True)
    new_lines = new_markdown.splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{slug}",
            tofile=f"b/{slug}",
            lineterm="\n",
        )
    )

    diff_text = "".join(diff_lines)
    diff_file.write_text(diff_text, encoding="utf-8")
    if diff_file != base_diff_file:
        base_diff_file.write_text(diff_text, encoding="utf-8")

    # Append to changelog.md
    changelog_file = root / "changelog.md"
    ts = utc_now_iso()
    summary_line = f"- [{ts}] Source: `{source_name}` | URL: {url} | Diff: `{diff_file.relative_to(root)}`\n"

    if not changelog_file.exists():
        changelog_file.write_text("# Web Knowledge Base Changelog\n\n", encoding="utf-8")

    with changelog_file.open("a", encoding="utf-8") as f:
        f.write(summary_line)

    logger.info("Saved unified diff for %s to %s", url, diff_file)
    return diff_file


class ChangeDetector:
    """Classifies crawled pages and enforces false-removal guards."""

    def __init__(self, db: Optional[CrawlDB] = None, changes_dir: Optional[Path | str] = None) -> None:
        self.db = db or CrawlDB()
        self.changes_dir = Path(changes_dir or DEFAULT_CHANGES_DIR).resolve()

    def process_crawled_pages(
        self,
        source_name: str,
        crawled_pages: List[Page],
        run_id: str,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Compares crawled pages with database state, detects changes, and applies false-removal guard."""
        previous_pages = self.db.get_pages_for_source(source_name, status="active")
        prev_url_map = {p.url: p for p in previous_pages}
        prev_count = len(previous_pages)

        new_pages: List[Page] = []
        changed_pages: List[Tuple[Page, PageRecord]] = []
        unchanged_pages: List[Page] = []
        current_urls: Set[str] = set()

        for page in crawled_pages:
            canon_url = page.url
            current_urls.add(canon_url)
            content_hash = compute_content_hash(page.markdown)
            prev_record = prev_url_map.get(canon_url)

            if not prev_record:
                new_pages.append(page)
                if not dry_run:
                    self.db.upsert_page(canon_url, source_name, content_hash, status="active")
                    self.db.record_page_version(canon_url, content_hash, page.markdown, run_id=run_id)
            elif prev_record.content_hash != content_hash:
                changed_pages.append((page, prev_record))
                if not dry_run:
                    # Fetch previous version markdown for diff
                    versions = self.db.get_page_versions(canon_url)
                    old_md = versions[0].markdown if versions else ""
                    diff_file = save_unified_diff(source_name, canon_url, old_md, page.markdown, base_dir=self.changes_dir)
                    try:
                        page.metadata["diff"] = diff_file.read_text(encoding="utf-8")
                    except Exception:
                        pass
                    self.db.upsert_page(canon_url, source_name, content_hash, status="active")
                    self.db.record_page_version(canon_url, content_hash, page.markdown, run_id=run_id)
            else:
                unchanged_pages.append(page)
                if not dry_run:
                    self.db.upsert_page(canon_url, source_name, content_hash, status="active")

        # False-removal guard check
        crawled_count = len(crawled_pages)
        removal_skipped = False
        warning_msg: Optional[str] = None
        removed_urls: List[str] = []

        if prev_count > 0:
            if crawled_count == 0 or (crawled_count < 0.5 * prev_count):
                removal_skipped = True
                warning_msg = (
                    f"False-removal guard triggered: crawled {crawled_count} pages but previous active count was {prev_count} "
                    f"(<50%). Removal step skipped."
                )
                logger.warning(warning_msg)

        if not removal_skipped:
            # Check for disappeared pages
            for prev_url, prev_rec in prev_url_map.items():
                if prev_url not in current_urls:
                    removed_urls.append(prev_url)
                    if not dry_run:
                        # Stage removal review per D8
                        self.db.mark_page_removed(prev_url, staged=True)

        counts = {
            "crawled": crawled_count,
            "new": len(new_pages),
            "changed": len(changed_pages),
            "unchanged": len(unchanged_pages),
            "removed": len(removed_urls),
            "removal_skipped": 1 if removal_skipped else 0,
        }

        return {
            "source_name": source_name,
            "run_id": run_id,
            "counts": counts,
            "new_pages": new_pages,
            "changed_pages": [p[0] for p in changed_pages],
            "unchanged_pages": unchanged_pages,
            "removed_urls": removed_urls,
            "removal_skipped": removal_skipped,
            "warning": warning_msg,
        }
