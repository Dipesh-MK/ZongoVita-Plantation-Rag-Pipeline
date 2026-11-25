"""Test: Greps the whole webingest package for hardcoded hostnames and URLs.

Rule:
NOTHING site-specific in code: no hostnames, URL paths or CSS selectors hardcoded.
Per-source behavior lives in source config DATA.
"""

from __future__ import annotations

import re
from pathlib import Path

# Package path to audit
PACKAGE_DIR = Path(__file__).resolve().parents[1] / "webingest"

# Disallowed domain suffixes and known literal domains
DISALLOWED_DOMAIN_PATTERNS = [
    re.compile(r"\b[a-zA-Z0-9-]+\.(?:com|gov|edu|org|net|io|co|ai)\b", re.IGNORECASE),
    re.compile(r"\bfda\.gov\b", re.IGNORECASE),
    re.compile(r"\bgoogle\.com\b", re.IGNORECASE),
    re.compile(r"\bwikipedia\.org\b", re.IGNORECASE),
    re.compile(r"https?://[a-zA-Z0-9.-]+\.(?:com|gov|org|net|io)\b", re.IGNORECASE),
]

# Whitelist allowed internal references (like schema names, xml namespaces, comments about extensions)
ALLOWED_EXEMPTIONS = [
    "http://local.pipeline/bot",  # User agent default local contact
    "http://www.w3.org",          # Standard W3C namespace
    "http://www.sitemaps.org",    # Standard sitemaps schema
]


def test_no_hardcoded_hostnames_in_webingest_package():
    """Ensures no hardcoded live site hostnames or URLs exist in webingest package."""
    assert PACKAGE_DIR.exists(), f"Directory {PACKAGE_DIR} does not exist"

    violations: list[str] = []

    py_files = list(PACKAGE_DIR.glob("**/*.py"))
    assert len(py_files) >= 5, "Expected at least 5 Python files in webingest package"

    for py_file in py_files:
        content = py_file.read_text(encoding="utf-8")
        lines = content.splitlines()

        for line_no, line in enumerate(lines, 1):
            # Skip comments mentioning standards if exempt
            stripped = line.strip()
            if any(exempt in line for exempt in ALLOWED_EXEMPTIONS):
                continue

            for pattern in DISALLOWED_DOMAIN_PATTERNS:
                match = pattern.search(line)
                if match:
                    matched_str = match.group(0)
                    # Exclude variable names or safe words (e.g. '.commit', 'PosixPath')
                    if matched_str.startswith(".") and not matched_str.startswith(".com"):
                        continue
                    violations.append(
                        f"{py_file.name}:{line_no} matches '{matched_str}' in: {stripped}"
                    )

    if violations:
        msg = (
            f"Found {len(violations)} hardcoded hostname/domain violations in webingest:\n"
            + "\n".join(f"  - {v}" for v in violations)
        )
        raise AssertionError(msg)
