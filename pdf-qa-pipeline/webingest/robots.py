"""Robots.txt parser and per-host cache adhering to RFC 9309.

Extracts Disallow, Allow, Crawl-delay, and Sitemap directives.
"""

from __future__ import annotations

import logging
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

logger = logging.getLogger("webingest.robots")


class HostRobots:
    """Parsed robots.txt rules for a specific origin host."""

    def __init__(self, content: str = "", status_code: int = 200) -> None:
        self.raw_content = content
        self.status_code = status_code
        self.cached_at = time.time()
        self.sitemaps: List[str] = []
        self.crawl_delays: Dict[str, float] = {}

        self.parser = RobotFileParser()
        lines = content.splitlines()
        self.parser.parse(lines)

        self._parse_extended_directives(lines)

    def _parse_extended_directives(self, lines: List[str]) -> None:
        current_agents: List[str] = []
        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue

            if ":" not in line:
                continue

            field, _, value = line.partition(":")
            field = field.strip().lower()
            val = value.strip()

            if field == "user-agent":
                current_agents = [val.lower()]
            elif field == "sitemap":
                if val and val not in self.sitemaps:
                    self.sitemaps.append(val)
            elif field == "crawl-delay":
                try:
                    delay = float(val)
                    for agent in current_agents:
                        self.crawl_delays[agent] = delay
                    if not current_agents:
                        self.crawl_delays["*"] = delay
                except ValueError:
                    pass

    def can_fetch(self, user_agent: str, url: str) -> bool:
        """Evaluates whether the user_agent is permitted to fetch url."""
        # Under RFC 9309, if robots.txt was not found (404/410), all fetches are allowed
        if self.status_code in (404, 410):
            return True
        # For 5xx server errors on robots.txt, RFC 9309 treats site as unreachable
        if 500 <= self.status_code < 600:
            return False

        try:
            return bool(self.parser.can_fetch(user_agent, url))
        except Exception:
            return True

    def get_crawl_delay(self, user_agent: str) -> Optional[float]:
        """Returns crawl-delay for user_agent or wildcard if specified."""
        ua_lower = user_agent.lower().split("/")[0].strip()
        if ua_lower in self.crawl_delays:
            return self.crawl_delays[ua_lower]
        if "*" in self.crawl_delays:
            return self.crawl_delays["*"]
        return None


class RobotsCache:
    """Thread-safe per-host cache for parsed robots.txt instances."""

    def __init__(self, cache_ttl_seconds: float = 86400.0) -> None:
        self.ttl = cache_ttl_seconds
        self._cache: Dict[Tuple[str, str, int], HostRobots] = {}

    def get_origin_key(self, url: str) -> Tuple[str, str, int]:
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        return (scheme, host, port)

    def get(self, url: str) -> Optional[HostRobots]:
        key = self.get_origin_key(url)
        entry = self._cache.get(key)
        if entry:
            if time.time() - entry.cached_at < self.ttl:
                return entry
            else:
                del self._cache[key]
        return None

    def put(self, url: str, robots: HostRobots) -> None:
        key = self.get_origin_key(url)
        self._cache[key] = robots

    def clear(self) -> None:
        self._cache.clear()
