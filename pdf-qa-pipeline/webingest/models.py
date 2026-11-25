"""Data models for web ingestion pipeline."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, List, Optional


def utc_now_iso() -> str:
    """Returns current UTC timestamp in ISO 8601 format."""
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Scope:
    """Source scoping configuration."""

    mode: str = "same_host"  # "same_host", "path_prefix", "allowlist"
    prefixes: List[str] = field(default_factory=list)
    allow_hosts: List[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Any) -> "Scope":
        if isinstance(data, Scope):
            return data
        if not isinstance(data, dict):
            return cls()
        return cls(
            mode=str(data.get("mode", "same_host")),
            prefixes=list(data.get("prefixes", [])),
            allow_hosts=list(data.get("allow_hosts", [])),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RelevanceConfig:
    """Relevance scoring parameters for candidate pages."""

    keywords: List[str] = field(default_factory=list)
    min_score: float = 0.0

    @classmethod
    def from_dict(cls, data: Any) -> "RelevanceConfig":
        if isinstance(data, RelevanceConfig):
            return data
        if not isinstance(data, dict):
            return cls()
        return cls(
            keywords=list(data.get("keywords", [])),
            min_score=float(data.get("min_score", 0.0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Source:
    """Registered web crawl source."""

    source_id: str
    name: str
    seed_urls: List[str]
    scope: Scope = field(default_factory=Scope)
    include_patterns: List[str] = field(default_factory=list)
    exclude_patterns: List[str] = field(default_factory=list)
    max_depth: int = 3
    max_pages: int = 100
    content_types: List[str] = field(default_factory=lambda: ["html", "pdf"])
    relevance: RelevanceConfig = field(default_factory=RelevanceConfig)
    render: str = "auto"  # "off", "auto", "always"
    languages: List[str] = field(default_factory=lambda: ["en"])
    crawl_delay_override: Optional[float] = None
    license_note: str = ""
    refresh_days: int = 14
    status: str = "active"  # "active", "paused", "disabled"
    backend: str = "crawl4ai"
    enabled: bool = True
    created_at: str = field(default_factory=utc_now_iso)

    @property
    def url(self) -> str:
        return self.seed_urls[0] if self.seed_urls else ""

    @url.setter
    def url(self, val: str) -> None:
        self.seed_urls = [val]

    @property
    def include_paths(self) -> List[str]:
        return self.include_patterns

    @include_paths.setter
    def include_paths(self, val: List[str]) -> None:
        self.include_patterns = list(val)

    @property
    def exclude_paths(self) -> List[str]:
        return self.exclude_patterns

    @exclude_paths.setter
    def exclude_paths(self, val: List[str]) -> None:
        self.exclude_patterns = list(val)

    @property
    def limit(self) -> int:
        return self.max_pages

    @limit.setter
    def limit(self, val: int) -> None:
        self.max_pages = val

    @property
    def relevance_keywords(self) -> List[str]:
        return self.relevance.keywords

    @relevance_keywords.setter
    def relevance_keywords(self, val: List[str]) -> None:
        self.relevance.keywords = list(val)

    @classmethod
    def create(
        cls,
        name: str,
        url: str,
        source_id: Optional[str] = None,
        backend: str = "crawl4ai",
        limit: int = 100,
        max_depth: int = 3,
        include_paths: Optional[List[str]] = None,
        exclude_paths: Optional[List[str]] = None,
        enabled: bool = True,
        render: str = "auto",
        license_note: str = "",
        refresh_days: int = 14,
        relevance_keywords: Optional[List[str]] = None,
    ) -> "Source":
        import uuid
        return cls(
            source_id=source_id or f"src_{uuid.uuid4().hex[:8]}",
            name=name,
            seed_urls=[url],
            backend=backend,
            max_pages=limit,
            max_depth=max_depth,
            include_patterns=include_paths or [],
            exclude_patterns=exclude_paths or [],
            enabled=enabled,
            render=render,
            license_note=license_note,
            refresh_days=refresh_days,
            relevance=RelevanceConfig(keywords=relevance_keywords or []),
        )

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Source":
        seed_urls = row.get("seed_urls", "[]")
        if isinstance(seed_urls, str):
            try:
                seed_urls = json.loads(seed_urls)
            except Exception:
                seed_urls = [seed_urls]

        scope_val = row.get("scope", "{}")
        if isinstance(scope_val, str):
            try:
                scope_val = json.loads(scope_val)
            except Exception:
                scope_val = {}

        incl = row.get("include_patterns") or row.get("include_paths", "[]")
        if isinstance(incl, str):
            try:
                incl = json.loads(incl)
            except Exception:
                incl = []

        excl = row.get("exclude_patterns") or row.get("exclude_paths", "[]")
        if isinstance(excl, str):
            try:
                excl = json.loads(excl)
            except Exception:
                excl = []

        ctypes = row.get("content_types", "[]")
        if isinstance(ctypes, str):
            try:
                ctypes = json.loads(ctypes)
            except Exception:
                ctypes = ["html", "pdf"]

        rel_val = row.get("relevance", "{}")
        if isinstance(rel_val, str):
            try:
                rel_val = json.loads(rel_val)
            except Exception:
                rel_val = {}

        langs = row.get("languages", "[]")
        if isinstance(langs, str):
            try:
                langs = json.loads(langs)
            except Exception:
                langs = ["en"]

        enabled_raw = row.get("enabled", 1)
        enabled_bool = bool(enabled_raw) if enabled_raw not in (0, "0", False) else False

        return cls(
            source_id=str(row["source_id"]),
            name=str(row["name"]),
            seed_urls=list(seed_urls),
            scope=Scope.from_dict(scope_val),
            include_patterns=list(incl),
            exclude_patterns=list(excl),
            max_depth=int(row.get("max_depth", 3)),
            max_pages=int(row.get("max_pages") or row.get("limit", 100)),
            content_types=list(ctypes),
            relevance=RelevanceConfig.from_dict(rel_val),
            render=str(row.get("render", "auto")),
            languages=list(langs),
            crawl_delay_override=float(row["crawl_delay_override"]) if row.get("crawl_delay_override") is not None else None,
            license_note=str(row.get("license_note") or ""),
            refresh_days=int(row.get("refresh_days", 14)),
            status=str(row.get("status", "active")),
            backend=str(row.get("backend", "crawl4ai")),
            enabled=enabled_bool,
            created_at=str(row.get("created_at") or utc_now_iso()),
        )

    def to_row(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "name": self.name,
            "seed_urls": json.dumps(self.seed_urls),
            "scope": json.dumps(self.scope.to_dict()),
            "include_patterns": json.dumps(self.include_patterns),
            "exclude_patterns": json.dumps(self.exclude_patterns),
            "max_depth": self.max_depth,
            "max_pages": self.max_pages,
            "content_types": json.dumps(self.content_types),
            "relevance": json.dumps(self.relevance.to_dict()),
            "render": self.render,
            "languages": json.dumps(self.languages),
            "crawl_delay_override": self.crawl_delay_override,
            "license_note": self.license_note,
            "refresh_days": self.refresh_days,
            "status": self.status,
            "backend": self.backend,
            "enabled": 1 if self.enabled else 0,
            "created_at": self.created_at,
        }

    def to_dict(self) -> dict[str, Any]:
        res = asdict(self)
        res["url"] = self.url
        res["include_paths"] = self.include_paths
        res["exclude_paths"] = self.exclude_paths
        res["limit"] = self.limit
        res["relevance_keywords"] = self.relevance_keywords
        return res


@dataclass
class Page:
    """Normalized page extracted by a CrawlerBackend."""

    url: str
    title: str
    markdown: str
    status_code: int = 200
    content_type: str = "text/html"
    links: List[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    fetched_at: str = field(default_factory=utc_now_iso)
    raw_length: int = 0
    fit_length: int = 0
    filter_used: str = "default"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PageRecord:
    """State record for an ingested webpage in pages table."""

    url: str
    source_name: str
    content_hash: str
    first_seen: str = field(default_factory=utc_now_iso)
    last_changed: str = field(default_factory=utc_now_iso)
    last_checked: str = field(default_factory=utc_now_iso)
    status: str = "active"  # active | removed | removal_pending

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PageVersion:
    """Historical markdown snapshot of a page version."""

    url: str
    content_hash: str
    markdown: str
    captured_at: str = field(default_factory=utc_now_iso)
    run_id: str = ""
    version_id: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunRecord:
    """Audit log of a crawl/sync run."""

    run_id: str
    source: str
    started: str = field(default_factory=utc_now_iso)
    finished: Optional[str] = None
    counts: dict[str, int] = field(default_factory=dict)
    status: str = "running"  # running | success | failed | removal_skipped
    dry_run: bool = False
    warning: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class UrlRecord:
    """Individual tracked URL in crawl state."""

    url_id: str
    source_id: str
    canonical_url: str
    status: str = "discovered"  # discovered | approved | fetched | skipped | failed
    depth: int = 0
    parent_url: Optional[str] = None
    title: str = ""
    relevance: float = 0.0
    type: str = "html"  # html | pdf | other
    est_size: int = 0
    reason: str = ""
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    content_hash: Optional[str] = None
    discovered_at: str = field(default_factory=utc_now_iso)
    fetched_at: Optional[str] = None
    last_checked: Optional[str] = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "UrlRecord":
        return cls(
            url_id=str(row["url_id"]),
            source_id=str(row["source_id"]),
            canonical_url=str(row["canonical_url"]),
            status=str(row.get("status", "discovered")),
            depth=int(row.get("depth", 0)),
            parent_url=row.get("parent_url"),
            title=str(row.get("title") or ""),
            relevance=float(row.get("relevance", 0.0)),
            type=str(row.get("type", "html")),
            est_size=int(row.get("est_size", 0)),
            reason=str(row.get("reason") or ""),
            etag=row.get("etag"),
            last_modified=row.get("last_modified"),
            content_hash=row.get("content_hash"),
            discovered_at=str(row.get("discovered_at") or utc_now_iso()),
            fetched_at=row.get("fetched_at"),
            last_checked=row.get("last_checked"),
        )

    def to_row(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FetchLog:
    """Audit log entry for an HTTP fetch attempt."""

    log_id: str
    url: str
    fetch_time: str = field(default_factory=utc_now_iso)
    url_id: Optional[str] = None
    source_id: Optional[str] = None
    status_code: Optional[int] = None
    elapsed_ms: Optional[float] = None
    content_type: Optional[str] = None
    content_length: Optional[int] = None
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    robots_status: Optional[str] = None  # allowed | disallowed | skipped
    error_message: Optional[str] = None
    snapshot_path: Optional[str] = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "FetchLog":
        return cls(**row)

    def to_row(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FetchResult:
    """In-memory result returned by the fetcher."""

    url: str
    canonical_url: str
    status_code: int
    content: bytes
    content_type: str = "text/html"
    elapsed_ms: float = 0.0
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    robots_decision: str = "allowed"
    cache_hit: bool = False
    snapshot_path: Optional[str] = None
    error: Optional[str] = None
