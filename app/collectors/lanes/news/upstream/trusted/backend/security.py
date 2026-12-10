"""
backend/security.py

Security module for URL validation, SSRF protection, safe redirects,
and bounded HTTP fetching for single-article extraction.
"""
import ipaddress
import logging
import socket
import urllib.parse
from typing import Dict, List, Optional, Set, Tuple

import requests

logger = logging.getLogger("keywordscout.security")

# Disallowed hostnames for cloud metadata services and loopback
METADATA_HOSTNAMES: Set[str] = {
    "metadata.google.internal",
    "metadata",
    "instance-data",
    "169.254.169.254",
    "localhost",
    "127.0.0.1",
    "::1",
}

# Maximum allowable response size for article fetch (10 MB)
MAX_RESPONSE_BYTES = 10 * 1024 * 1024

# Default timeouts (seconds)
DEFAULT_CONNECT_TIMEOUT = 10
DEFAULT_READ_TIMEOUT = 15

# Maximum allowed redirects before aborting
MAX_REDIRECT_HOPS = 5


class SecurityValidationError(ValueError):
    """Raised when a URL or request violates security or SSRF policies."""
    pass


def is_ip_restricted(ip_str: str) -> Tuple[bool, str]:
    """
    Checks if an IP address string belongs to a private, loopback,
    link-local (cloud metadata), multicast, reserved, or unspecified range.
    Returns (is_restricted, reason).
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True, f"Invalid IP address format: {ip_str}"

    if ip.is_loopback:
        return True, f"Loopback address ({ip_str}) is not allowed"
    if ip.is_private:
        return True, f"Private/internal network address ({ip_str}) is not allowed"
    if ip.is_link_local:
        return True, f"Link-local / cloud metadata address ({ip_str}) is not allowed"
    if ip.is_multicast:
        return True, f"Multicast address ({ip_str}) is not allowed"
    if ip.is_reserved:
        return True, f"Reserved address ({ip_str}) is not allowed"
    if ip.is_unspecified:
        return True, f"Unspecified address ({ip_str}) is not allowed"

    # Specific well-known cloud metadata IP addresses
    if str(ip) in ("169.254.169.254", "fd00:ec2::254"):
        return True, f"Cloud metadata IP ({ip_str}) is strictly prohibited"

    return False, ""


def validate_safe_url(url: str) -> str:
    """
    Validates that a URL is safe to fetch:
    1. Scheme must be http or https.
    2. Hostname must be present and non-empty.
    3. Userinfo / embedded credentials (username:password@) are rejected.
    4. Hostname must not match known cloud metadata endpoints.
    5. Resolves DNS to IP addresses and checks every resolved IP against
       private, loopback, link-local, and metadata ranges (SSRF defense).

    Returns the cleaned URL string or raises SecurityValidationError.
    """
    if not url or not isinstance(url, str):
        raise SecurityValidationError("URL must be a non-empty string")

    url = url.strip()
    if len(url) > 2048:
        raise SecurityValidationError("URL exceeds maximum length of 2048 characters")

    try:
        parsed = urllib.parse.urlsplit(url)
    except Exception as exc:
        raise SecurityValidationError(f"Malformed URL: {exc}")

    # 1. Scheme check
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise SecurityValidationError(f"Invalid scheme '{scheme}'. Only HTTP and HTTPS are permitted.")

    # 2. Hostname check
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise SecurityValidationError("URL must include a valid host name")

    # 3. Userinfo check
    if parsed.username or parsed.password:
        raise SecurityValidationError("URLs with embedded user credentials are not allowed")

    # 4. Blacklisted metadata hostnames check
    if hostname in METADATA_HOSTNAMES or hostname.endswith(".internal"):
        raise SecurityValidationError(f"Access to host '{hostname}' is blocked for security reasons")

    # 5. DNS resolution and IP address validation
    # If hostname is already an IP address:
    try:
        ipaddress.ip_address(hostname)
        is_restricted, reason = is_ip_restricted(hostname)
        if is_restricted:
            raise SecurityValidationError(f"URL host is restricted: {reason}")
    except ValueError:
        # Hostname is a domain name — resolve all A and AAAA records
        try:
            addr_info = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
        except socket.gaierror as dns_err:
            raise SecurityValidationError(f"Could not resolve host '{hostname}': {dns_err}")
        except Exception as exc:
            raise SecurityValidationError(f"DNS resolution failure for '{hostname}': {exc}")

        if not addr_info:
            raise SecurityValidationError(f"No IP addresses resolved for host '{hostname}'")

        resolved_ips = set()
        for family, socktype, proto, canonname, sockaddr in addr_info:
            if sockaddr and len(sockaddr) > 0:
                ip_str = sockaddr[0]
                resolved_ips.add(ip_str)

        for ip_str in resolved_ips:
            is_restricted, reason = is_ip_restricted(ip_str)
            if is_restricted:
                logger.warning("SSRF_BLOCKED: Host '%s' resolved to restricted IP %s: %s", hostname, ip_str, reason)
                raise SecurityValidationError(f"Access to host '{hostname}' (IP: {ip_str}) is prohibited: {reason}")

    return url


def safe_fetch_page(
    url: str,
    timeout_connect: int = DEFAULT_CONNECT_TIMEOUT,
    timeout_read: int = DEFAULT_READ_TIMEOUT,
    max_bytes: int = MAX_RESPONSE_BYTES,
    custom_headers: Optional[Dict[str, str]] = None
) -> Tuple[str, str, Dict[str, str]]:
    """
    Safely fetches a web page while preventing SSRF, private network access,
    and unsafe redirect hops.

    - Validates initial URL before making request.
    - If redirects occur, intercepts and validates each redirect target before following.
    - Limits total download size to max_bytes to prevent decompression bombs.
    - Enforces strict connect and read timeouts.

    Returns:
        (html_content, final_url, response_headers)
    Raises:
        SecurityValidationError: on SSRF or validation failure.
        requests.RequestException: on network or HTTP error.
    """
    current_url = validate_safe_url(url)
    hops = 0

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",
        "Connection": "close",
    }
    if custom_headers:
        headers.update(custom_headers)

    session = requests.Session()
    try:
        while hops <= MAX_REDIRECT_HOPS:
            # Validate URL before every hop
            validate_safe_url(current_url)

            resp = session.get(
                current_url,
                headers=headers,
                timeout=(timeout_connect, timeout_read),
                allow_redirects=False,
                stream=True
            )

            # Check if this is a redirect
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location")
                if not location:
                    break
                next_url = urllib.parse.urljoin(current_url, location.strip())
                hops += 1
                if hops > MAX_REDIRECT_HOPS:
                    raise SecurityValidationError(f"Exceeded maximum allowed redirects ({MAX_REDIRECT_HOPS})")
                current_url = next_url
                continue

            # Check HTTP status
            if resp.status_code >= 400:
                resp.raise_for_status()

            # Read content with size limit
            content_chunks: List[bytes] = []
            total_bytes = 0
            for chunk in resp.iter_content(chunk_size=16384):
                if chunk:
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        raise SecurityValidationError(
                            f"Response size exceeded limit of {max_bytes // (1024 * 1024)}MB"
                        )
                    content_chunks.append(chunk)

            raw_bytes = b"".join(content_chunks)
            encoding = resp.encoding or resp.apparent_encoding or "utf-8"
            try:
                html_text = raw_bytes.decode(encoding, errors="replace")
            except Exception:
                html_text = raw_bytes.decode("utf-8", errors="replace")

            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return html_text, current_url, resp_headers

        raise SecurityValidationError("Too many redirects encountered")
    finally:
        session.close()
