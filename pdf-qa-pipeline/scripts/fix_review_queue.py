"""Populates ReviewDB with proper staged items and chunks from crawled web pages,
and removes the 20 spurious conflict items caused by the naive keyword matcher.
"""

from __future__ import annotations

import hashlib
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

# Set up paths
REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "pdf-qa-pipeline"))

from review.db import ReviewDB
from review.models import ReviewItem
from webingest.chunker import chunk_web_page
from webingest.extractor import ExtractedPage

def run():
    rdb = ReviewDB(REPO_ROOT / "data" / "state" / "review.db")
    
    # 1. Clean out the 20 spurious contradiction_conflict items
    with rdb._get_connection() as conn:
        deleted = conn.execute("DELETE FROM review_items WHERE kind = 'contradiction_conflict'").rowcount
        print(f"Removed {deleted} spurious conflict items from review.db")

    # 2. Open crawl.db and read crawled pages
    crawl_db_path = REPO_ROOT / "pdf-qa-pipeline" / "data" / "web" / "crawl.db"
    if not crawl_db_path.exists():
        print(f"crawl.db not found at {crawl_db_path}")
        return

    crawl_conn = sqlite3.connect(str(crawl_db_path))
    crawl_conn.row_factory = sqlite3.Row

    # Fetch unique latest page versions
    query = """
        SELECT p.url, p.source_name, pv.markdown, pv.content_hash, pv.captured_at
        FROM pages p
        JOIN page_versions pv ON p.url = pv.url
        WHERE p.status = 'active'
        GROUP BY p.url
        ORDER BY pv.captured_at DESC
    """
    rows = crawl_conn.execute(query).fetchall()
    print(f"Found {len(rows)} active crawled pages in crawl.db")

    staged_items = 0
    staged_chunks_total = 0

    for r in rows:
        url = r["url"]
        source_name = r["source_name"]
        markdown = r["markdown"] or ""
        content_hash = r["content_hash"] or hashlib.sha256(markdown.encode()).hexdigest()

        # Derive a clean title from URL or first heading
        lines = [l.strip("# ").strip() for l in markdown.split("\n") if l.strip().startswith("#")]
        page_title = lines[0] if lines else url.rstrip("/").split("/")[-1].replace("-", " ").title()

        extracted = ExtractedPage(
            url=url,
            canonical_url=url,
            title=page_title,
            h1=page_title,
            section_path=page_title,
            language="en",
            last_updated=None,
            doc_status="current",
            doc_class="regulation",
            ambiguous_doc_class=False,
            content_hash=content_hash,
            retrieved_at=datetime.now(timezone.utc),
            markdown_content=markdown,
            injection_suspect=False,
        )

        try:
            chunks = chunk_web_page(extracted, max_chunk_tokens=350, max_hard_tokens=500)
        except Exception as e:
            print(f"Skipping {url} due to chunk error: {e}")
            continue

        for chk in chunks:
            chk.verification_status = "staged"
            chk.status = "pending"

        item_id = f"rev_{hashlib.sha256(url.encode()).hexdigest()[:16]}"
        diff_summary = f"Regulatory web rule ({len(chunks)} staged chunks, {len(markdown)} chars)"

        rev_item = ReviewItem(
            item_id=item_id,
            kind="web",
            source_id=source_name,
            url_or_page=url,
            version=1,
            status="pending",
            flags=[],
            created_at=datetime.now(timezone.utc),
            page_title=page_title,
            doc_status="current",
            doc_class="regulation",
            raw_content_preview=markdown[:1000] if markdown else "",
            cleaned_markdown=markdown,
            content_hash=content_hash,
            diff_summary=diff_summary,
        )

        rdb.save_item(rev_item, chunks=chunks)
        staged_items += 1
        staged_chunks_total += len(chunks)

    print(f"Successfully staged {staged_items} pages with {staged_chunks_total} chunks into review.db!")

if __name__ == "__main__":
    run()
