"""Command Line Interface (CLI) for web ingestion pipeline.

Usage:
  python -m webingest add-source ...
  python -m webingest discover <source_id>
  python -m webingest plan <source_id> [--min-relevance X] [--export plan.csv]
  python -m webingest approve <source_id> (--urls FILE | --all-above X)
  python -m webingest fetch <source_id>
  python -m webingest list-sources
"""

from __future__ import annotations

import asyncio
import csv
import os
import sys
import uuid
from pathlib import Path
from typing import Optional

from retrieval.retriever import retrieve
from webingest.canonical import canonicalize_url
from webingest.config import DEFAULT_CHANGES_DIR
from webingest.crawler_backend import derive_default_include_paths
from webingest.db import CrawlDB
from webingest.discovery import DiscoveryEngine, warn_broad_scope_if_needed
from webingest.fetcher import PoliteFetcher
from webingest.models import RelevanceConfig, Scope, Source, UrlRecord
from webingest.relevance import RelevanceScorer
from webingest.ssrf import SSRFBlockedError, validate_url_ssrf
from webingest.sync_worker import SyncWorker, SyncConflictError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="webingest",
        description="URL-Agnostic Web Ingestion Tool (Stage 1)",
    )
    parser.add_argument("--db", type=str, default=None, help="Path to crawl.db")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # -------------------------------------------------------------------------
    # Section G Commands: add, remove, list, sync, status, diff, query
    # -------------------------------------------------------------------------
    p_g_add = subparsers.add_parser("add", help="Add a new web crawl source")
    p_g_add.add_argument("url", help="Seed URL to crawl (http/https)")
    p_g_add.add_argument("--name", required=True, help="Unique source name")
    p_g_add.add_argument("--limit", type=int, default=100, help="Maximum pages limit (default: 100)")
    p_g_add.add_argument("--max-depth", type=int, default=3, help="Maximum crawl depth (default: 3)")
    p_g_add.add_argument("--include", default=None, help="Include path regex (comma-separated if multiple)")
    p_g_add.add_argument("--exclude", default="", help="Exclude path regex (comma-separated)")
    p_g_add.add_argument("--render", choices=["off", "auto", "always"], default="auto")
    p_g_add.add_argument("--refresh-days", type=int, default=14)
    p_g_add.add_argument("--license-note", default="")
    p_g_add.add_argument("--backend", default="crawl4ai")

    p_g_rm = subparsers.add_parser("remove", help="Remove or disable a source by name")
    p_g_rm.add_argument("name", help="Source name to remove")
    p_g_rm.add_argument("--hard", action="store_true", help="Permanently delete instead of disabling")

    subparsers.add_parser("list", help="List all registered sources and sync status")

    p_g_sync = subparsers.add_parser("sync", help="Synchronize web source knowledge base")
    p_g_sync.add_argument("--source", default=None, help="Specific source name to sync (default: all active)")
    p_g_sync.add_argument("--dry-run", action="store_true", help="Perform preview dry-run without indexing")
    p_g_sync.add_argument("--due", action="store_true", help="Only sync sources due for refresh")

    subparsers.add_parser("status", help="Show active sync lock and recent run history")

    p_g_diff = subparsers.add_parser("diff", help="View unified diffs for a changed source")
    p_g_diff.add_argument("source", help="Source name")
    p_g_diff.add_argument("--date", default=None, help="Date filter (YYYY-MM-DD)")

    p_g_query = subparsers.add_parser("query", help="Debug query against verified knowledge base chunks")
    p_g_query.add_argument("text", help="Query string")
    p_g_query.add_argument("--k", type=int, default=5, help="Number of chunks to retrieve (default: 5)")

    # -------------------------------------------------------------------------
    # Legacy commands for backward compatibility
    # -------------------------------------------------------------------------
    # 1. add-source
    p_add = subparsers.add_parser("add-source", help="Register a new web crawl source (legacy)")
    p_add.add_argument("--name", required=True, help="Human-readable source name")
    p_add.add_argument("--seed-urls", required=True, help="Comma-separated seed URLs")
    p_add.add_argument(
        "--scope-mode",
        choices=["same_host", "path_prefix", "allowlist"],
        default="same_host",
        help="Scoping mode (default: same_host)",
    )
    p_add.add_argument("--prefixes", default="", help="Comma-separated path prefixes for path_prefix mode")
    p_add.add_argument("--allow-hosts", default="", help="Comma-separated hosts for allowlist mode")
    p_add.add_argument("--include-patterns", default="", help="Comma-separated regex include patterns")
    p_add.add_argument("--exclude-patterns", default="", help="Comma-separated regex exclude patterns")
    p_add.add_argument("--max-depth", type=int, default=2, help="Maximum BFS crawl depth (default: 2)")
    p_add.add_argument("--max-pages", type=int, default=200, help="Maximum pages limit (default: 200)")
    p_add.add_argument("--content-types", default="html,pdf", help="Allowed types: html,pdf (default: html,pdf)")
    p_add.add_argument("--keywords", default="", help="Comma-separated relevance keywords")
    p_add.add_argument("--min-relevance", type=float, default=0.0, help="Minimum relevance score threshold")
    p_add.add_argument("--render", choices=["off", "auto", "always"], default="off")
    p_add.add_argument("--languages", default="en", help="Comma-separated languages (default: en)")
    p_add.add_argument("--crawl-delay", type=float, default=None, help="Crawl delay override in seconds")
    p_add.add_argument("--license-note", default="", help="Optional license or attribution note")
    p_add.add_argument("--refresh-days", type=int, default=14, help="Refresh frequency in days (default: 14)")

    # 2. discover
    p_disc = subparsers.add_parser("discover", help="Discover candidate URLs via sitemaps and BFS")
    p_disc.add_argument("source_id", help="Source UUID or identifier")

    # 3. plan
    p_plan = subparsers.add_parser("plan", help="Review candidate discovery plan")
    p_plan.add_argument("source_id", help="Source identifier")
    p_plan.add_argument("--min-relevance", type=float, default=None, help="Filter by min relevance")
    p_plan.add_argument("--export", type=str, default=None, help="Export discovery plan to CSV file")

    # 4. approve
    p_appr = subparsers.add_parser("approve", help="Approve discovered URLs for fetching")
    p_appr.add_argument("source_id", help="Source identifier")
    group = p_appr.add_mutually_exclusive_group(required=True)
    group.add_argument("--urls", type=str, help="Path to text/csv file containing URLs to approve")
    group.add_argument("--all-above", type=float, help="Approve all discovered URLs with relevance >= X")

    # 5. fetch
    p_fetch = subparsers.add_parser("fetch", help="Fetch approved URLs and store raw snapshots")
    p_fetch.add_argument("source_id", help="Source identifier")

    # 6. list-sources
    subparsers.add_parser("list-sources", help="List all registered sources")

    # 7. refresh
    p_ref = subparsers.add_parser("refresh", help="Conditionally refresh pages for a source")
    p_ref.add_argument("source_id", help="Source identifier")
    p_ref.add_argument("--force", action="store_true", help="Force refresh even if not due")

    return parser


def handle_add_source(args: argparse.Namespace, db: CrawlDB) -> int:
    seed_urls = [s.strip() for s in args.seed_urls.split(",") if s.strip()]
    prefixes = [p.strip() for p in args.prefixes.split(",") if p.strip()]
    allow_hosts = [h.strip() for h in args.allow_hosts.split(",") if h.strip()]
    include_patterns = [p.strip() for p in args.include_patterns.split(",") if p.strip()]
    exclude_patterns = [p.strip() for p in args.exclude_patterns.split(",") if p.strip()]
    content_types = [c.strip().lower() for c in args.content_types.split(",") if c.strip()]
    keywords = [k.strip() for k in args.keywords.split(",") if k.strip()]
    languages = [l.strip() for l in args.languages.split(",") if l.strip()]

    source_id = str(uuid.uuid4())
    source = Source(
        source_id=source_id,
        name=args.name,
        seed_urls=seed_urls,
        scope=Scope(mode=args.scope_mode, prefixes=prefixes, allow_hosts=allow_hosts),
        include_patterns=include_patterns,
        exclude_patterns=exclude_patterns,
        max_depth=args.max_depth,
        max_pages=args.max_pages,
        content_types=content_types,
        relevance=RelevanceConfig(keywords=keywords, min_score=args.min_relevance),
        render=args.render,
        languages=languages,
        crawl_delay_override=args.crawl_delay,
        license_note=args.license_note,
        refresh_days=args.refresh_days,
    )

    db.upsert_source(source)
    warn_broad_scope_if_needed(source)
    print(f"SUCCESS: Created source '{source.name}' [ID: {source.source_id}]")
    return 0


def handle_discover(args: argparse.Namespace, db: CrawlDB) -> int:
    fetcher = PoliteFetcher()
    scorer = RelevanceScorer()

    # Attempt to load domain vocabulary from term_index if available
    domain_terms: list[str] = []
    try:
        from domains.term_index import TermIndex

        ti = TermIndex(readonly=True)
        coverage = ti.domain_coverage()
        for dom in coverage.keys():
            for t_item in ti.terms_for_domain(dom, top_n=20):
                domain_terms.append(t_item.get("canonical", ""))
    except Exception:
        pass

    engine = DiscoveryEngine(db=db, fetcher=fetcher, scorer=scorer, domain_terms=domain_terms)
    print(f"Starting discovery for source {args.source_id}...")
    res = engine.run_discovery(args.source_id)
    print(f"Discovery complete: {res['discovered']} URLs discovered, {res['skipped']} skipped.")
    return 0


def handle_plan(args: argparse.Namespace, db: CrawlDB) -> int:
    source = db.get_source(args.source_id)
    if not source:
        print(f"ERROR: Source '{args.source_id}' not found.", file=sys.stderr)
        return 1

    urls = db.list_urls(args.source_id, min_relevance=args.min_relevance)
    print(f"\n--- Discovery Plan: {source.name} ({len(urls)} URLs) ---")
    print(f"{'STATUS':<12} {'TYPE':<6} {'SCORE':<7} {'TITLE':<32} {'URL'}")
    print("-" * 80)
    for u in urls[:50]:
        title_snippet = (u.title[:29] + "...") if len(u.title) > 32 else u.title
        print(f"{u.status:<12} {u.type:<6} {u.relevance:<7.2f} {title_snippet:<32} {u.canonical_url}")

    if len(urls) > 50:
        print(f"... and {len(urls) - 50} more URLs.")

    if args.export:
        exp_path = Path(args.export)
        with open(exp_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["canonical_url", "title", "relevance", "type", "status", "depth", "reason"])
            for u in urls:
                writer.writerow([u.canonical_url, u.title, u.relevance, u.type, u.status, u.depth, u.reason])
        print(f"\nExported {len(urls)} URLs to {exp_path}")

    return 0


def handle_approve(args: argparse.Namespace, db: CrawlDB) -> int:
    source = db.get_source(args.source_id)
    if not source:
        print(f"ERROR: Source '{args.source_id}' not found.", file=sys.stderr)
        return 1

    currently_approved = db.count_urls(args.source_id, status="approved")
    max_allowed = source.max_pages

    urls_to_approve: list[UrlRecord] = []
    if args.all_above is not None:
        candidates = db.list_urls(args.source_id, status="discovered", min_relevance=args.all_above)
        urls_to_approve = candidates
    elif args.urls:
        url_file = Path(args.urls)
        if not url_file.exists():
            print(f"ERROR: URL list file '{args.urls}' not found.", file=sys.stderr)
            return 1
        with open(url_file, "r", encoding="utf-8") as f:
            lines = [canonicalize_url(l.strip()) for l in f if l.strip() and not l.strip().startswith("#")]
        for l in lines:
            rec = db.get_url_by_canonical(l)
            if rec and rec.source_id == args.source_id and rec.status == "discovered":
                urls_to_approve.append(rec)

    if not urls_to_approve:
        print("No matching candidate URLs found for approval.")
        return 0

    total_will_be = currently_approved + len(urls_to_approve)
    if total_will_be > max_allowed:
        print(
            f"\nERROR: Refusing to approve {len(urls_to_approve)} URLs.\n"
            f"Total approved would become {total_will_be}, which exceeds source max_pages ({max_allowed}).\n"
            f"Increase max_pages on source or approve fewer URLs.\n",
            file=sys.stderr,
        )
        return 1

    approved_count = 0
    for u in urls_to_approve:
        db.update_url_status(u.url_id, status="approved", reason="user_approved")
        approved_count += 1

    print(f"SUCCESS: Approved {approved_count} URLs for source '{source.name}'. Ready to fetch.")
    return 0


def handle_fetch(args: argparse.Namespace, db: CrawlDB) -> int:
    source = db.get_source(args.source_id)
    if not source:
        print(f"ERROR: Source '{args.source_id}' not found.", file=sys.stderr)
        return 1

    approved = db.list_urls(args.source_id, status="approved")
    if not approved:
        print("No URLs in 'approved' status found. Run 'webingest approve' first.")
        return 0

    print(f"Fetching {len(approved)} approved URLs for source '{source.name}'...")
    fetcher = PoliteFetcher(
        min_delay_seconds=source.crawl_delay_override if source.crawl_delay_override is not None else 2.0,
    )

    success_count = 0
    fail_count = 0

    for idx, u in enumerate(approved, 1):
        print(f"[{idx}/{len(approved)}] Fetching {u.canonical_url} ...", end=" ", flush=True)
        res = fetcher.fetch(
            u.canonical_url,
            etag=u.etag,
            last_modified=u.last_modified,
            crawl_delay_override=source.crawl_delay_override,
        )

        if res.status_code in (200, 304):
            db.update_url_status(
                url_id=u.url_id,
                status="fetched",
                etag=res.etag,
                last_modified=res.last_modified,
                reason="fetch_successful",
            )
            success_count += 1
            chunks_info = ""
            try:
                from webingest.extractor import WebExtractor
                from webingest.chunker import WebChunker
                from review.service import ReviewService

                extractor = WebExtractor()
                chunker = WebChunker()
                review_service = ReviewService()

                page = extractor.extract(
                    html_bytes=res.content,
                    url=res.canonical_url or u.canonical_url,
                    etag=res.etag,
                    last_modified=res.last_modified,
                )
                chunks = chunker.chunk_page(
                    page=page,
                    source_id=source.source_id,
                    license_note=source.license_note,
                )
                review_service.queue_page(
                    page=page,
                    chunks=chunks,
                    source_id=source.source_id,
                    relevance_score=u.relevance,
                )
                chunks_info = f", {len(chunks)} chunks staged in Review Queue"
            except Exception as e:
                chunks_info = f" (staging note: {e})"

            print(f"OK ({res.status_code}, {len(res.content)} bytes{chunks_info})")
        else:
            db.update_url_status(
                url_id=u.url_id,
                status="failed",
                reason=res.error or f"HTTP {res.status_code}",
            )
            fail_count += 1
            print(f"FAILED: {res.error or res.status_code}")

    print(f"\nFetch complete: {success_count} succeeded, {fail_count} failed.")
    return 0


def handle_list_sources(args: argparse.Namespace, db: CrawlDB) -> int:
    sources = db.list_sources()
    print(f"\nRegistered Web Sources ({len(sources)}):")
    print("-" * 80)
    for s in sources:
        count_discovered = db.count_urls(s.source_id, status="discovered")
        count_approved = db.count_urls(s.source_id, status="approved")
        count_fetched = db.count_urls(s.source_id, status="fetched")
        print(
            f"ID: {s.source_id}\n"
            f"Name: {s.name}\n"
            f"Seeds: {', '.join(s.seed_urls)}\n"
            f"Scope: {s.scope.mode} (Max Pages: {s.max_pages}, Max Depth: {s.max_depth})\n"
            f"Stats: Discovered={count_discovered}, Approved={count_approved}, Fetched={count_fetched}\n"
            f"Created: {s.created_at}\n"
            + "-" * 80
        )
    return 0


def handle_refresh(args: argparse.Namespace, db: CrawlDB) -> int:
    from webingest.refresher import WebRefresher
    refresher = WebRefresher(crawl_db=db)
    print(f"Refreshing source '{args.source_id}' (force={args.force})...")
    results = refresher.refresh_source(args.source_id, force=args.force)
    for r in results:
        detail = r.diff_summary or r.error or ""
        print(f"[{r.status.upper()}] {r.canonical_url} (HTTP {r.http_status or '-'}): {detail}")
    return 0


# -----------------------------------------------------------------------------
# Section G Handlers
# -----------------------------------------------------------------------------
def handle_g_add(args: argparse.Namespace, db: CrawlDB) -> int:
    url = args.url.strip()
    if not url.startswith(("http://", "https://")):
        print(f"ERROR: URL must start with http:// or https://: {url}", file=sys.stderr)
        return 1

    try:
        validate_url_ssrf(url)
    except SSRFBlockedError as e:
        print(f"ERROR: SSRF check blocked URL {url}: {e}", file=sys.stderr)
        return 1

    existing = db.get_source_by_name(args.name)
    if existing:
        print(f"ERROR: Source with name '{args.name}' already exists (ID: {existing.source_id}).", file=sys.stderr)
        return 1

    include_paths = [p.strip() for p in args.include.split(",") if p.strip()] if args.include else derive_default_include_paths(url)
    exclude_paths = [p.strip() for p in args.exclude.split(",") if p.strip()] if args.exclude else []

    source_id = str(uuid.uuid4())
    src = Source(
        source_id=source_id,
        name=args.name,
        seed_urls=[url],
        scope=Scope(mode="same_host"),
        include_patterns=include_paths,
        exclude_patterns=exclude_paths,
        max_depth=args.max_depth,
        max_pages=args.limit,
        render=args.render,
        refresh_days=args.refresh_days,
        license_note=args.license_note,
        backend=args.backend,
        enabled=True,
        status="active",
    )
    db.save_source(src)
    print(f"SUCCESS: Registered source '{src.name}' (ID: {src.source_id})")
    print(f"  Seed URL:      {src.url}")
    print(f"  Max Depth:     {src.max_depth}")
    print(f"  Page Limit:    {src.max_pages}")
    print(f"  Include Paths: {src.include_patterns}")
    return 0


def handle_g_remove(args: argparse.Namespace, db: CrawlDB) -> int:
    source = db.get_source_by_name(args.name)
    if not source:
        print(f"ERROR: Source '{args.name}' not found.", file=sys.stderr)
        return 1

    if args.hard:
        db.delete_source(source.source_id)
        print(f"SUCCESS: Permanently deleted source '{source.name}'.")
    else:
        source.enabled = False
        source.status = "disabled"
        db.save_source(source)
        print(f"SUCCESS: Disabled source '{source.name}'. (Chunks remain active; use Admin UI to supersede).")
    return 0


def handle_g_list(args: argparse.Namespace, db: CrawlDB) -> int:
    sources = db.list_sources()
    print(f"\nRegistered Sources ({len(sources)}):")
    print("=" * 80)
    for s in sources:
        status_label = "ENABLED" if s.enabled else "DISABLED"
        pages = db.get_pages_for_source(s.name)
        active_pages = sum(1 for p in pages if p.status == "active")
        print(f"[{status_label}] {s.name} (ID: {s.source_id})")
        print(f"  Seed:       {s.url}")
        print(f"  Backend:    {s.backend} | Depth: {s.max_depth} | Limit: {s.max_pages}")
        print(f"  Active:     {active_pages} active pages recorded")
        print(f"  Schedule:   Every {s.refresh_days} days")
        print("-" * 80)
    return 0


def handle_g_sync(args: argparse.Namespace, db: CrawlDB) -> int:
    sources = db.list_sources()
    if args.source:
        target_sources = [s for s in sources if s.name == args.source]
        if not target_sources:
            print(f"ERROR: Source '{args.source}' not found.", file=sys.stderr)
            return 1
    else:
        target_sources = [s for s in sources if s.enabled]

    if not target_sources:
        print("No enabled sources available for sync.")
        return 0

    worker = SyncWorker(db=db)

    for src in target_sources:
        print(f"\n--- Syncing source '{src.name}' (dry_run={args.dry_run}) ---")
        try:
            res = asyncio.run(worker.run_sync(src.name, dry_run=args.dry_run, actor="cli"))
            counts = res.get("counts", {})
            print(f"Run ID:   {res.get('run_id')}")
            print(f"Status:   {res.get('status')}")
            print(f"Crawled:  {counts.get('crawled', 0)}")
            print(f"  NEW:       {counts.get('new', 0)}")
            print(f"  CHANGED:   {counts.get('changed', 0)}")
            print(f"  UNCHANGED: {counts.get('unchanged', 0)}")
            print(f"  REMOVED:   {counts.get('removed', 0)}")
            if res.get("warning"):
                print(f"WARNING:  {res.get('warning')}")
        except SyncConflictError as err:
            print(f"CONFLICT (409): {err}", file=sys.stderr)
            return 2
        except Exception as exc:
            print(f"FAILED: {exc}", file=sys.stderr)
            return 1

    return 0


def handle_g_status(args: argparse.Namespace, db: CrawlDB) -> int:
    lock = db.get_sync_lock_status()
    print("\n--- System Sync Status ---")
    if lock:
        print(f"Active Lock: LOCKED by {lock.get('locked_by')} since {lock.get('locked_at')} (Source: {lock.get('source')}, PID: {lock.get('pid')})")
    else:
        print("Active Lock: IDLE (No sync currently running)")

    runs = db.get_runs(limit=10)
    print(f"\nRecent Runs ({len(runs)}):")
    print("-" * 80)
    for r in runs:
        mode = "DRY-RUN" if r.dry_run else "LIVE"
        print(f"[{r.status.upper()}] {r.run_id} | {r.source} ({mode}) | Started: {r.started}")
        print(f"  Counts: {r.counts}")
        if r.warning:
            print(f"  Warning: {r.warning}")
    return 0


def handle_g_diff(args: argparse.Namespace, db: CrawlDB) -> int:
    changes_root = Path(DEFAULT_CHANGES_DIR).resolve()
    if not changes_root.exists():
        print(f"No changes recorded yet in {changes_root}")
        return 0

    changelog_file = changes_root / "changelog.md"
    if changelog_file.exists():
        print(f"\n--- Changelog Summary ({changelog_file}) ---")
        lines = [l for l in changelog_file.read_text(encoding="utf-8").splitlines() if args.source in l]
        for l in lines[-15:]:
            print(l)

    # List matching diff files
    source_slug = re.sub(r"[^a-zA-Z0-9_\-]", "_", args.source)
    pattern = f"**/{source_slug}/*.diff"
    diff_files = list(changes_root.glob(pattern))

    if args.date:
        diff_files = [d for d in diff_files if args.date in str(d)]

    print(f"\nFound {len(diff_files)} unified diff files for '{args.source}':")
    for df in diff_files[:5]:
        print(f"\n=== Diff: {df.name} ===")
        print(df.read_text(encoding="utf-8")[:1000])

    return 0


def handle_g_query(args: argparse.Namespace, db: CrawlDB) -> int:
    print(f"\nQuerying verified knowledge base for: \"{args.text}\" (k={args.k})")
    print("=" * 80)
    hits = retrieve(args.text, k=args.k)
    if not hits:
        print("No verified chunks matched the query threshold.")
        return 0

    for idx, hit in enumerate(hits, 1):
        score = hit.get("score", 0.0)
        url = hit.get("canonical_url") or hit.get("source_url") or hit.get("doc_title") or "Unknown"
        section = hit.get("section_path") or hit.get("section_title") or ""
        date_str = hit.get("retrieved_at") or hit.get("uploaded_at") or ""
        kb_type = hit.get("kb_type") or "pdf"
        content_snippet = (hit.get("content") or "").replace("\n", " ")[:200]

        print(f"#{idx} [{round(float(score), 4)}] [{kb_type.upper()}] {url}")
        if section:
            print(f"   Section: {section}")
        if date_str:
            print(f"   Date:    {date_str[:10]}")
        print(f"   Excerpt: {content_snippet}...")
        print("-" * 80)

    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    db = CrawlDB(args.db)

    # Section G Commands
    if args.command == "add":
        return handle_g_add(args, db)
    elif args.command == "remove":
        return handle_g_remove(args, db)
    elif args.command == "list":
        return handle_g_list(args, db)
    elif args.command == "sync":
        return handle_g_sync(args, db)
    elif args.command == "status":
        return handle_g_status(args, db)
    elif args.command == "diff":
        return handle_g_diff(args, db)
    elif args.command == "query":
        return handle_g_query(args, db)

    # Legacy Commands
    elif args.command == "add-source":
        return handle_add_source(args, db)
    elif args.command == "discover":
        return handle_discover(args, db)
    elif args.command == "plan":
        return handle_plan(args, db)
    elif args.command == "approve":
        return handle_approve(args, db)
    elif args.command == "fetch":
        return handle_fetch(args, db)
    elif args.command == "list-sources":
        return handle_list_sources(args, db)
    elif args.command == "refresh":
        return handle_refresh(args, db)

    return 0


if __name__ == "__main__":
    sys.exit(main())
