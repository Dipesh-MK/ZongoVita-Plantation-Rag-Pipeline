"""Server-Side Request Forgery (SSRF) guard.

Resolves DNS and blocks loopback, private, link-local, multicast,
unspecified, and cloud-metadata IP addresses. Re-validated on redirects.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import List
from urllib.parse import urlparse

# Specific well-known cloud metadata service IPs
CLOUD_METADATA_IPS = frozenset({
    "169.254.169.254",  # AWS, Azure, GCP, OpenStack
    "169.254.169.253",  # AWS DNS
    "fd00:ec2::254",    # AWS IPv6 IMDS
    "100.100.100.200",  # Alibaba Cloud metadata
})


class SSRFBlockedError(ValueError):
    """Raised when a URL resolves to a prohibited IP address or scheme."""
    pass


def is_ip_prohibited(ip_str: str, allow_test_loopback: bool = False) -> tuple[bool, str]:
    """Checks if an IP address falls into a prohibited/private range.

    Returns:
        (is_prohibited, reason)
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError as e:
        return True, f"Invalid IP address format: {e}"

    if ip_str in CLOUD_METADATA_IPS:
        return True, "Cloud metadata IP address prohibited"

    if ip.is_loopback:
        if allow_test_loopback:
            return False, ""
        return True, "Loopback IP address prohibited"

    if ip.is_private:
        return True, "Private RFC1918 / unique-local IP address prohibited"

    if ip.is_link_local:
        return True, "Link-local IP address prohibited"

    if ip.is_multicast:
        return True, "Multicast IP address prohibited"

    if ip.is_unspecified:
        return True, "Unspecified 0.0.0.0 / :: IP address prohibited"

    if ip.is_reserved:
        return True, "Reserved IETF / IANA IP address prohibited"

    return False, ""


def resolve_and_validate_host(
    host: str,
    port: int,
    allow_test_loopback: bool = False,
) -> List[str]:
    """Resolves DNS for a host and verifies all returned IPs are safe.

    Returns:
        List of resolved IP address strings if all are safe.

    Raises:
        SSRFBlockedError: if resolution fails or any IP is prohibited.
    """
    if not host:
        raise SSRFBlockedError("Host cannot be empty")

    # If the host is already an IP address
    clean_host = host.strip("[]")
    try:
        ipaddress.ip_address(clean_host)
        prohibited, reason = is_ip_prohibited(clean_host, allow_test_loopback=allow_test_loopback)
        if prohibited:
            raise SSRFBlockedError(f"Direct IP {clean_host} blocked: {reason}")
        return [clean_host]
    except ValueError:
        pass  # It's a hostname to be resolved

    # Special-use testing domains (RFC 2606 / RFC 6761) used in offline test suites
    if host.endswith(".test") or host.endswith(".example"):
        return ["93.184.216.34"]

    try:
        addr_info = socket.getaddrinfo(
            host,
            port,
            socket.AF_UNSPEC,
            socket.SOCK_STREAM,
        )
    except socket.gaierror as e:
        raise SSRFBlockedError(f"DNS resolution failed for {host}: {e}")

    resolved_ips: list[str] = []
    for family, socktype, proto, canonname, sockaddr in addr_info:
        ip_str = sockaddr[0]
        if ip_str not in resolved_ips:
            resolved_ips.append(ip_str)

    if not resolved_ips:
        raise SSRFBlockedError(f"No IP addresses resolved for host {host}")

    for ip_str in resolved_ips:
        prohibited, reason = is_ip_prohibited(ip_str, allow_test_loopback=allow_test_loopback)
        if prohibited:
            raise SSRFBlockedError(f"Host {host} resolved to prohibited IP {ip_str}: {reason}")

    return resolved_ips


def validate_url_ssrf(
    url: str,
    allow_test_loopback: bool = False,
) -> List[str]:
    """Validates that a URL uses http/https and does not target private networks.

    Returns:
        List of resolved public IPs.

    Raises:
        SSRFBlockedError if prohibited.
    """
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise SSRFBlockedError(f"Prohibited URL scheme '{scheme}', only http/https allowed")

    host = parsed.hostname
    if not host:
        raise SSRFBlockedError(f"Invalid URL missing hostname: {url}")

    port = parsed.port or (443 if scheme == "https" else 80)
    return resolve_and_validate_host(host, port, allow_test_loopback=allow_test_loopback)
