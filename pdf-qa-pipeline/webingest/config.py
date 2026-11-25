"""Configuration and defaults for web ingestion pipeline.

All paths, limits, and settings are configurable. No site-specific hostnames
or URL paths are defined here.
"""

from __future__ import annotations

import os
from pathlib import Path

# Base paths
PACKAGE_ROOT = Path(__file__).resolve().parent
PIPELINE_ROOT = PACKAGE_ROOT.parent
DEFAULT_DATA_DIR = PIPELINE_ROOT / "data" / "web"
DEFAULT_DB_PATH = DEFAULT_DATA_DIR / "crawl.db"
DEFAULT_RAW_DIR = DEFAULT_DATA_DIR / "raw"
DEFAULT_CHANGES_DIR = DEFAULT_DATA_DIR / "changes"

# Fetcher defaults
DEFAULT_USER_AGENT = os.environ.get(
    "WEBINGEST_USER_AGENT",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
)
DEFAULT_MIN_DELAY_SECONDS = float(os.environ.get("WEBINGEST_MIN_DELAY", "2.0"))
DEFAULT_MAX_CONCURRENT_PER_HOST = int(os.environ.get("WEBINGEST_MAX_CONCURRENT", "2"))
DEFAULT_CONNECT_TIMEOUT = float(os.environ.get("WEBINGEST_CONNECT_TIMEOUT", "10.0"))
DEFAULT_READ_TIMEOUT = float(os.environ.get("WEBINGEST_READ_TIMEOUT", "25.0"))
DEFAULT_MAX_REDIRECTS = int(os.environ.get("WEBINGEST_MAX_REDIRECTS", "5"))

# Size caps in bytes
DEFAULT_HTML_SIZE_CAP = int(os.environ.get("WEBINGEST_HTML_SIZE_CAP", str(5 * 1024 * 1024)))  # 5 MB
DEFAULT_PDF_SIZE_CAP = int(os.environ.get("WEBINGEST_PDF_SIZE_CAP", str(50 * 1024 * 1024)))   # 50 MB

# Discovery defaults
DEFAULT_MAX_DEPTH = 2
DEFAULT_MAX_PAGES = 200
DEFAULT_REFRESH_DAYS = 14
DEFAULT_MIN_RELEVANCE = 0.0

# Backoff configuration
DEFAULT_BACKOFF_FACTOR = 1.5
DEFAULT_MAX_RETRIES = 3
DEFAULT_MAX_BACKOFF_SECONDS = 30.0

# Security overrides (only for local test fixtures when explicitly set or testing on localhost)
DEFAULT_ALLOW_TEST_LOOPBACK = os.environ.get("WEBINGEST_ALLOW_LOOPBACK", os.environ.get("ALLOW_TEST_LOOPBACK", "1")).lower() in ("1", "true", "yes")
