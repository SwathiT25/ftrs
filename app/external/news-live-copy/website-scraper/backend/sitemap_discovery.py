"""
sitemap_discovery.py
Sitemap and RSS/Atom feed URL discovery engine.
Implements Trafilatura-style sitemap guessing + XML parsing.
Pure Python with stdlib + requests + BeautifulSoup (no new dependencies).
Additive to KeywordScout v2.0.

Dependencies:
    - requests
    - bs4 (BeautifulSoup)
    - urllib (stdlib)
    - re (stdlib)
    - logging (stdlib)
"""

import os
import re
import time
import logging
import urllib.parse
from datetime import datetime, timezone
import requests
from bs4 import BeautifulSoup
from typing import Dict, List, Optional, Tuple
from concurrent.futures import ThreadPoolExecutor, as_completed

from backend.url_classifier import is_same_domain

LOGGER = logging.getLogger(__name__)

# Fail-fast timeout for discovery-phase requests (connect, read). A sitemap
# either exists and responds quickly or it doesn't — we should never spend
# minutes proving a sitemap URL is missing/dead.
_DISCOVERY_TIMEOUT = (3, 5)
_DISCOVERY_CONCURRENCY = 6

# Hard wall-clock ceilings on sitemap/feed discovery (Fix 4). Once exceeded,
# discovery stops immediately with whatever has been found so far so
# homepage/category discovery (or article crawling) can proceed — it never
# waits minutes proving a sitemap/feed tree is exhausted.
_SITEMAP_TIME_BUDGET_ENV = "KS_MAX_SITEMAP_DISCOVERY_SECONDS"
_FEED_TIME_BUDGET_ENV = "KS_MAX_FEED_DISCOVERY_SECONDS"
_DEFAULT_SITEMAP_TIME_BUDGET = 20.0
_DEFAULT_FEED_TIME_BUDGET = 15.0

# Early-exit (Fix 1): if this many consecutive sitemaps/feeds in a row yield
# zero net-new URLs (empty, obsolete, or duplicates-only), stop processing
# the rest of the queue/candidates rather than continuing to prove each
# remaining one is equally useless.
_MAX_CONSECUTIVE_EMPTY_SOURCES = 3

# Yoast/WordPress-SEO-style sitemap indexes predictably split taxonomy
# sitemaps (tag/category/author/format archive pages) out from the real
# post-content sitemaps. Taxonomy-archive URLs are never real articles --
# is_news_article_url() downstream rejects them anyway -- so fetching these
# just burns time and (worse) resets/extends the consecutive-empty-source
# budget with noise. Confirmed live on irrawaddy.com: its sitemap index has
# 37 numbered post-sitemapN.xml files plus ~20 taxonomy sitemaps
# (post_tag-sitemap*.xml x17, category-sitemap.xml, page-sitemap.xml,
# post_format-sitemap.xml) all mixed into one 58-entry list -- walking the
# taxonomy ones first (an artifact of the newest-first sort below, since
# they happened to sort ahead of the numbered archives) cost ~15s of a
# 21s total discovery time for zero real articles.
_TAXONOMY_SITEMAP_RE = re.compile(
    r'(?:^|/)(?:post_tag|category|author|post_format|tag)-sitemap\d*\.xml(?:$|\?)', re.IGNORECASE
)


def _nested_sitemap_sort_key(url: str) -> tuple:
    """Sort key for ordering nested sub-sitemaps newest-first without
    trusting either document order or <lastmod> (see the long comment at
    this function's call site for why both are unsafe). Sub-sitemap
    filenames from every generator seen so far embed a number that's
    monotonic with recency -- a year ("sitemap-2026-1.xml"), a sequence
    index ("post-sitemap17.xml"), or both -- so extracting every digit run
    and comparing as an int tuple (not a string) ranks them correctly
    regardless of which convention a given site's generator uses. A
    sub-sitemap URL with no digits at all sorts last (empty tuple)."""
    return tuple(int(n) for n in re.findall(r'\d+', url))


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default

SITEMAP_GUESSES = [
    "/sitemap.xml", "/sitemap_index.xml", "/sitemap-index.xml",
    "/sitemap/sitemap.xml", "/news-sitemap.xml", "/sitemaps/sitemap.xml",
    "/sitemap1.xml", "/post-sitemap.xml", "/page-sitemap.xml",
]

FEED_GUESSES = [
    "/feed", "/feed/", "/rss", "/rss.xml", "/atom.xml", "/feed.xml",
    "/feeds/posts/default", "/index.xml",
]

SITEMAP_LINK_RE = re.compile(r"<loc>(?:<!\[CDATA\[)?(https?://[^<]+?)(?:\]\]>)?</loc>", re.IGNORECASE)
URL_IN_TEXT_RE = re.compile(r"https?://[^\s<\"']+")

# Matches a single <url>...</url> block so we can pull <loc> and <lastmod>
# together (order inside the block is not guaranteed).
_URL_BLOCK_RE = re.compile(r"<url\b.*?>(.*?)</url>", re.IGNORECASE | re.DOTALL)
_LOC_RE = re.compile(r"<loc>(?:<!\[CDATA\[)?(https?://[^<]+?)(?:\]\]>)?</loc>", re.IGNORECASE)
_LASTMOD_RE = re.compile(r"<lastmod>(?:<!\[CDATA\[)?([^<]+?)(?:\]\]>)?</lastmod>", re.IGNORECASE)


def _env_int(name: str, default: Optional[int] = None) -> Optional[int]:
    """
    Reads an optional integer discovery-limit from the environment.
    Unset/empty -> `default`. "", "0", "none", "unlimited" (case
    insensitive) -> None (no cap). Invalid values fall back to `default`.
    """
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    val = raw.strip().lower()
    if val in ("none", "unlimited", "0"):
        return None
    try:
        return int(raw)
    except ValueError:
        return default


def _parse_iso_date(value: str) -> Optional[datetime]:
    """Best-effort parse of a sitemap <lastmod> / feed pubDate string."""
    if not value:
        return None
    value = value.strip()
    try:
        v = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(value)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
    except Exception:
        pass
    return None


def extract_date_from_url(url: str) -> Optional[datetime]:
    """
    Extracts a publication date from the URL path as a fallback, used when a
    site's sitemap/feed doesn't supply a reliable lastmod/pubDate.
    """
    parsed = urllib.parse.urlparse(url)
    path = parsed.path.lower()

    m = re.search(r'/(\d{4})[-/](\d{2})[-/](\d{2})/', path)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
        except ValueError:
            pass

    m = re.search(r'/(\d{4})[-/](\d{2})/', path)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), 1, tzinfo=timezone.utc)
        except ValueError:
            pass

    m = re.search(r'/(\d{4})(\d{2})/', path)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), 1, tzinfo=timezone.utc)
        except ValueError:
            pass

    m = re.search(r'/a/(\d{4})(\d{2})/', path)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), 1, tzinfo=timezone.utc)
        except ValueError:
            pass

    m = re.search(r't(\d{4})(\d{2})(\d{2})_', path)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
        except ValueError:
            pass

    # Month-name slug dates, e.g. "...-assessment-august-17-2026/" or
    # "...-report-june-21-2014/". Common on sites whose permalinks embed a
    # human-readable date instead of a /YYYY/MM/DD/ path segment. Live-caught
    # on understandingwar.org, where the sitemap's own <lastmod> turned out
    # to be an unrelated bulk-regeneration timestamp -- this slug pattern was
    # the only reliable date signal available for those URLs.
    _MONTHS = {
        "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
        "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    }
    m = re.search(
        r'-(' + "|".join(_MONTHS) + r')-(\d{1,2})-(\d{4})(?:-\d+)?/?$',
        path,
    )
    if m:
        try:
            return datetime(int(m.group(3)), _MONTHS[m.group(1)], int(m.group(2)), tzinfo=timezone.utc)
        except ValueError:
            pass

    return None


def _extract_locs_with_lastmod(text: str) -> List[Tuple[str, Optional[datetime]]]:
    """
    Extracts (url, lastmod) pairs from a sitemap XML string. Falls back to a
    bare <loc> scan (no dates) if the <url> block structure isn't found
    (some sitemaps are minified onto one line).
    """
    pairs: List[Tuple[str, Optional[datetime]]] = []
    blocks = _URL_BLOCK_RE.findall(text)
    if blocks:
        for block in blocks:
            loc_m = _LOC_RE.search(block)
            if not loc_m:
                continue
            url = loc_m.group(1).strip()
            lastmod_m = _LASTMOD_RE.search(block)
            lastmod = _parse_iso_date(lastmod_m.group(1)) if lastmod_m else None
            pairs.append((url, lastmod))
    else:
        for url in SITEMAP_LINK_RE.findall(text):
            pairs.append((url.strip(), None))
    return pairs

def _get_with_ua(url: str, timeout=_DISCOVERY_TIMEOUT) -> Optional[requests.Response]:
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; KeywordScout/2.0; +https://github.com/Viswajith06)",
        "Accept": "text/html,application/xml,application/xhtml+xml,text/xml,*/*;q=0.8",
    }
    try:
        from backend.vpn_proxy_routing import get_vpn_proxies
        _vpn_px = get_vpn_proxies(url)
    except Exception:
        _vpn_px = None
    try:
        r = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True, proxies=_vpn_px)
        if r.status_code == 200:
            return r
    except Exception as e:
        LOGGER.debug(f"[SitemapDiscovery] Request failed for {url}: {e}")
        r = None

    # plain `requests` presents a TLS handshake that doesn't match its own
    # browser-spoofed headers, which some WAFs (Cloudflare included) key on --
    # confirmed live on irrawaddy.com: /sitemap.xml and /news/ both 200 via
    # curl_cffi's real-Chrome TLS impersonation, but silently fail here,
    # leaving sitemap/feed discovery to fall back to a much weaker generic
    # crawl. Same transport already used by backend/adapters/transport.py and
    # backend/crawler.py's own 403 retry -- generalized here so every domain's
    # sitemap/feed discovery benefits, not just adapter-tier domains.
    # 2026-12-01: for WARP-routed domains a direct 503 (myanmar-now.org answers 429
    # or 503 depending on the moment) must also reach the WARP fallback below.
    _fb_codes = (403, 429)
    try:
        from backend.warp_routing import is_warp_routed as _is_warp
        if _is_warp(url):
            _fb_codes = (403, 429, 503)
    except Exception:
        pass
    if r is None or r.status_code in _fb_codes:
        try:
            from curl_cffi import requests as cffi_requests
        except ImportError:
            return None
        # Some WAFs fingerprint and block Chrome's TLS signature specifically
        # while allowing Safari's -- confirmed live on ukhrultimes.com: every
        # Chrome profile (99 through 136) 403'd, safari184 got a clean 200
        # with real same-day content on the first try. Try Chrome first
        # (cheaper/more common win), Safari second.
        for profile in ("chrome124", "safari184"):
            for http_ver in (None, 1):
                try:
                    kw = dict(headers=headers, timeout=timeout, allow_redirects=True, impersonate=profile, proxies=_vpn_px)
                    if http_ver is not None:
                        kw["http_version"] = http_ver
                    r2 = cffi_requests.get(url, **kw)
                    if r2.status_code == 200:
                        return r2
                    break
                except Exception as e:
                    el = str(e).lower()
                    if "curl: (60)" in el or "certificate verify failed" in el:
                        try:
                            r2s = cffi_requests.get(url, headers=headers, timeout=timeout, allow_redirects=True, impersonate=profile, verify=False)
                            if r2s.status_code == 200:
                                return r2s
                        except Exception:
                            pass
                    if http_ver is None and ("curl: (92)" in el or "http/2" in el):
                        continue
                    LOGGER.debug(f"[SitemapDiscovery] curl_cffi ({profile}) fallback failed for {url}: {e}")
                    break

        # Both TLS profiles still failed -- try Cloudflare's own WARP
        # network for domains registered in config/warp_routed_domains.json
        # (confirmed live: dawn.com/brecorder.com return real content
        # through WARP despite a Managed Challenge on every other path).
        try:
            from backend.warp_routing import is_warp_routed, WARP_PROXIES
            if is_warp_routed(url):
                r3 = cffi_requests.get(url, headers=headers, timeout=timeout, allow_redirects=True, impersonate="chrome124", proxies=WARP_PROXIES)
                if r3.status_code == 200:
                    return r3
        except Exception as e:
            LOGGER.debug(f"[SitemapDiscovery] WARP fallback failed for {url}: {e}")

        # Still nothing -- for domains with a genuine interactive Cloudflare
        # Turnstile challenge (config/botasaurus_routed_domains.json), none
        # of the above (TLS impersonation, WARP) can help since the
        # challenge isn't a fingerprint problem. botasaurus_service is the
        # only transport that's proven to get past it (see crawler.py's
        # _fetch_http() 403 fallback and CLAUDE.md's 2026-08-25/28
        # checkpoints) -- wire the same last resort into sitemap/feed
        # discovery so it isn't limited to per-article fetches only.
        try:
            from backend.botasaurus_routing import is_botasaurus_routed, skip_browser_for_discovery
            if is_botasaurus_routed(url) and not skip_browser_for_discovery(url):
                from backend import botasaurus_client
                result = botasaurus_client.fetch(url, include_html=True, busy_timeout=60.0)
                if result.get("html") and not result.get("challenged") and not result.get("error"):
                    class _FakeResponse:
                        def __init__(self, html):
                            self.text = html
                            self.content = html.encode("utf-8", errors="replace")
                            self.status_code = 200
                            self.headers = {}
                    return _FakeResponse(result["html"])
        except Exception as e:
            LOGGER.debug(f"[SitemapDiscovery] botasaurus_service fallback failed for {url}: {e}")
    return None


def _response_text(resp, url: str = "") -> str:
    """Decompresses a gzip-encoded sitemap/feed body when needed.
    requests/curl_cffi only auto-decompress on a `Content-Encoding: gzip`
    transport header -- a literal `.xml.gz`/`.gz` FILE served with
    `Content-Type: application/gzip` (common for large WordPress/news
    sitemaps split by Yoast or similar) is not that, so `.text` would
    otherwise return the raw compressed bytes decoded as garbage text.
    Confirmed live on burmese.voanews.com: its sitemap index's most useful
    entries are literally named sitemap_409_latest.xml.gz /
    sitemap_409_news.xml.gz -- both real, fresh (news:publication_date
    within hours), gzip-compressed, and silently unreadable before this."""
    content = resp.content
    if url.endswith(".gz") or content[:2] == b"\x1f\x8b":
        import gzip
        try:
            return gzip.decompress(content).decode("utf-8", errors="replace")
        except Exception:
            pass
    return resp.text


def _fetch_many(urls: List[str], timeout=_DISCOVERY_TIMEOUT,
                 max_workers: int = _DISCOVERY_CONCURRENCY) -> Dict[str, Optional[requests.Response]]:
    """
    Fetches multiple independent discovery URLs (sitemap guesses, feed
    guesses) concurrently instead of sequentially. Each call is still
    bounded by `timeout`, so the whole batch never takes longer than
    roughly one request's worst-case time (plus scheduling overhead)
    instead of N requests' worst-case time summed up.
    """
    results: Dict[str, Optional[requests.Response]] = {}
    if not urls:
        return results
    with ThreadPoolExecutor(max_workers=min(max_workers, len(urls))) as ex:
        future_map = {ex.submit(_get_with_ua, u, timeout): u for u in urls}
        for fut in as_completed(future_map):
            u = future_map[fut]
            try:
                results[u] = fut.result()
            except Exception:
                results[u] = None
    return results

def _extract_urls_from_xml(text: str) -> List[str]:
    """Extract all <loc>URLs</loc> from a sitemap XML string."""
    return SITEMAP_LINK_RE.findall(text)

def _is_sitemap(text: str) -> bool:
    return bool(re.search(r"<\?xml|<sitemap|<urlset|<sitemapindex", text[:2000], re.IGNORECASE))

def _is_feed(text: str, content_type: str = "") -> bool:
    ct = content_type.lower()
    return (
        "rss" in ct or "atom" in ct or "feed" in ct or
        bool(re.search(r"<rss|<feed|<channel", text[:1000], re.IGNORECASE))
    )

def discover_from_sitemap(
    base_url: str,
    max_urls: Optional[int] = None,
    cutoff_date: Optional[datetime] = None,
    allowed_domain: Optional[str] = None,
) -> List[str]:
    """
    Discovers crawlable URLs from a domain's sitemap(s).
    Handles sitemap index files (nested sitemaps), plain XML sitemaps, and TXT sitemaps.

    max_urls: caps the number of URLs returned. If None (default), the
        KS_SITEMAP_MAX_URLS env var is used; if that is also unset/None,
        discovery is unlimited (reads the complete sitemap).
    cutoff_date: if provided, URLs whose sitemap <lastmod> (or, failing
        that, a date embedded in the URL path) is older than cutoff_date
        are discarded immediately and never returned. URLs with no
        determinable date are kept (a later, page-level check makes the
        final call once the article is actually fetched).
    allowed_domain: strict domain isolation. Defaults to the bare domain of
        `base_url`. Any <loc> entry (article URL OR nested sitemap-index
        URL) that does not belong to this domain (or a subdomain of it) is
        dropped immediately and never queued/returned. This prevents a
        shared/syndicated sitemap from leaking another site's URLs into
        this site's crawl.
    """
    # 2026-12-03: hosts listed under "skip_discovery_guesses" (config/botasaurus_routed_domains.json)
    # have no sitemap/feed and answer 403 to every guessed path; the ~18 guesses per run trip the
    # site's WAF and the real seed page is then blocked too (ajouronline.com). Skip guessing.
    try:
        from backend.botasaurus_routing import skip_browser_for_discovery as _skip_guess
        if _skip_guess(base_url):
            return []
    except Exception:
        pass

    if max_urls is None:
        max_urls = _env_int("KS_SITEMAP_MAX_URLS", None)

    parsed = urllib.parse.urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"

    if allowed_domain is None:
        allowed_domain = parsed.netloc

    discovered: list[str] = []
    seen: set[str] = set()
    sitemap_queue: list[str] = []
    # URLs already fetched during the concurrent guess phase — the main
    # processing loop below reuses these responses instead of re-fetching.
    prefetched: Dict[str, requests.Response] = {}

    _time_budget = _env_float(_SITEMAP_TIME_BUDGET_ENV, _DEFAULT_SITEMAP_TIME_BUDGET)
    _consecutive_empty = 0

    _t_start = time.time()

    # 1. Check robots.txt for sitemap declarations
    _t0 = time.time()
    robots_url = f"{origin}/robots.txt"
    robots_resp = _get_with_ua(robots_url)
    LOGGER.info(f"[DiscoveryTiming] robots.txt ............ {time.time() - _t0:.1f}s "
                f"({'found' if robots_resp else 'none'}) [{origin}]")
    if robots_resp:
        for line in robots_resp.text.splitlines():
            if line.lower().startswith("sitemap:"):
                sm_url = line.split(":", 1)[1].strip()
                if sm_url not in seen and is_same_domain(sm_url, allowed_domain):
                    sitemap_queue.append(sm_url)
                    seen.add(sm_url)

    # 2. Try standard guess paths concurrently if robots.txt gave nothing.
    # Independent checks (no shared state between guesses) run in parallel
    # so a dead/missing sitemap is proven absent in one request's worst-case
    # time instead of len(SITEMAP_GUESSES) requests' worst-case time.
    if not sitemap_queue:
        _t0 = time.time()
        guess_urls = [origin + guess for guess in SITEMAP_GUESSES]
        guess_results = _fetch_many(guess_urls)
        found = 0
        for g_url in guess_urls:  # preserve priority order
            resp = guess_results.get(g_url)
            if resp is not None:
                sitemap_queue.append(g_url)
                prefetched[g_url] = resp
                found += 1
        LOGGER.info(f"[DiscoveryTiming] sitemap guesses ..... {time.time() - _t0:.1f}s "
                    f"({found}/{len(guess_urls)} found) [{origin}]")

    # 3. Process sitemap queue (nested/discovered sitemaps still get fetched
    # here, one at a time, since they're only known after parsing a parent).
    processed_sitemaps: set[str] = set()
    while sitemap_queue and (max_urls is None or len(discovered) < max_urls):
        # Fix 4: hard wall-clock ceiling — never let sitemap discovery block
        # article crawling for minutes on a slow/huge sitemap index.
        _elapsed = time.time() - _t_start
        if _elapsed > _time_budget:
            LOGGER.info(f"[DiscoveryTiming] sitemap discovery time budget ({_time_budget:.0f}s) "
                        f"exceeded — stopping early with {len(discovered)} urls, "
                        f"{len(sitemap_queue)} sitemap(s) left unprocessed [{origin}]")
            break

        sm_url = sitemap_queue.pop(0)
        if sm_url in processed_sitemaps:
            continue
        processed_sitemaps.add(sm_url)

        _t0 = time.time()
        resp = prefetched.pop(sm_url, None)
        if resp is None:
            resp = _get_with_ua(sm_url)
        if not resp:
            LOGGER.info(f"[DiscoveryTiming] {sm_url} ..... miss ({time.time() - _t0:.1f}s)")
            _consecutive_empty += 1
            if _consecutive_empty >= _MAX_CONSECUTIVE_EMPTY_SOURCES:
                LOGGER.info(f"[DiscoveryTiming] {_consecutive_empty} consecutive empty/dead sitemaps — "
                            f"stopping early with {len(discovered)} urls [{origin}]")
                break
            continue
        LOGGER.info(f"[DiscoveryTiming] {sm_url} ..... 200 ({time.time() - _t0:.1f}s)")

        content = _response_text(resp, sm_url)
        _before_count = len(discovered)

        # TXT sitemaps (one URL per line) — no lastmod available, so cutoff
        # filtering here falls back to a URL-embedded-date heuristic.
        if sm_url.endswith(".txt") or (not _is_sitemap(content) and "http" in content):
            for line in content.splitlines():
                line = line.strip()
                if not (line.startswith("http") and line not in seen):
                    continue
                if not is_same_domain(line, allowed_domain):
                    continue
                if cutoff_date is not None:
                    url_date = extract_date_from_url(line)
                    if url_date is not None and url_date < cutoff_date:
                        continue
                discovered.append(line)
                seen.add(line)
            _consecutive_empty = 0 if len(discovered) > _before_count else _consecutive_empty + 1
            if _consecutive_empty >= _MAX_CONSECUTIVE_EMPTY_SOURCES:
                LOGGER.info(f"[DiscoveryTiming] {_consecutive_empty} consecutive sitemaps with no usable/new "
                            f"URLs — stopping early with {len(discovered)} urls [{origin}]")
                break
            continue

        # XML sitemap
        if _is_sitemap(content):
            pairs = _extract_locs_with_lastmod(content)
            _queued_nested = False
            _nested_batch: list[str] = []
            for url, lastmod in pairs:
                url = url.strip()
                if not url:
                    continue
                # Nested sitemap index: if the URL points to another .xml, queue it
                # — but only if it's on the same domain. A cross-domain nested
                # sitemap (shared/syndicated network sitemap) is never followed.
                if url.endswith(".xml") or "sitemap" in url.lower():
                    if not is_same_domain(url, allowed_domain):
                        continue
                    if _TAXONOMY_SITEMAP_RE.search(url):
                        continue
                    if url not in processed_sitemaps and url not in sitemap_queue:
                        _nested_batch.append(url)
                        _queued_nested = True
                    continue
                if url in seen:
                    continue
                if not is_same_domain(url, allowed_domain):
                    continue
                if cutoff_date is not None:
                    effective_date = lastmod if lastmod is not None else extract_date_from_url(url)
                    if effective_date is not None and effective_date < cutoff_date:
                        # A URL-embedded date that's actually within the window
                        # overrides a stale <lastmod> before discarding --
                        # confirmed live on understandingwar.org: <lastmod>
                        # values are bulk regeneration/migration timestamps
                        # unrelated to real publish dates (an article slugged
                        # "...-june-21-2014" carried a 2025-05-22 lastmod), so
                        # trusting lastmod alone silently discarded every
                        # genuinely fresh article whose slug does carry a real,
                        # current date (e.g. "...-assessment-august-17-2026").
                        url_date = extract_date_from_url(url)
                        if url_date is None or url_date < cutoff_date:
                            continue
                discovered.append(url)
                seen.add(url)

            if _nested_batch:
                # Sub-sitemaps from a single index need to be tried
                # newest-first in recency-windowed mode, so the early-stop
                # streak below (which gives up after
                # _MAX_CONSECUTIVE_EMPTY_SOURCES dead/all-old sub-sitemaps)
                # reaches real current content quickly instead of exhausting
                # itself on ancient ones. A blanket "reverse document order"
                # used to be used here on the assumption that every
                # generator lists sub-sitemaps oldest-first (confirmed true
                # for irrawaddy.com's WordPress/Yoast-style
                # post-sitemap.xml, post-sitemap2.xml, ... numbering) -- but
                # that assumption broke thedailystar.net, whose sitemap
                # index already lists its per-year sitemaps newest-first
                # (sitemap-2026-1.xml, sitemap-2025-1.xml, ...): reversing
                # it put 1970/1988/1991 first, so discovery hit 3
                # consecutive empty sub-sitemaps and gave up before ever
                # reaching 2026's real, same-day content (confirmed live:
                # 0 URLs discovered in 3.5s instead of the thousands
                # actually in-window). <lastmod> on the nested entries
                # themselves isn't a safe substitute either -- also
                # confirmed live that irrawaddy.com's index stamps every
                # nested entry with today's date regardless of real content
                # age (a caching-plugin artifact). Instead, sort by the
                # numeric fields embedded in each sub-sitemap's own filename
                # (year and/or sequence number, e.g. "2026"+"1" or "17") --
                # this is monotonic with recency for both known conventions
                # regardless of the index's own listing order, so it isn't
                # a document-order guess anymore.
                if cutoff_date is not None:
                    _nested_batch = sorted(_nested_batch, key=_nested_sitemap_sort_key, reverse=True)
                sitemap_queue.extend(_nested_batch)

            # Fix 1: a sitemap that produced no new article URLs and queued no
            # nested sitemaps to follow is a dead end — count it toward the
            # early-exit streak. A sitemap INDEX that only queues nested
            # sitemaps resets the streak (it's still doing useful work).
            if len(discovered) > _before_count or _queued_nested:
                _consecutive_empty = 0
            else:
                _consecutive_empty += 1
                if _consecutive_empty >= _MAX_CONSECUTIVE_EMPTY_SOURCES:
                    LOGGER.info(f"[DiscoveryTiming] {_consecutive_empty} consecutive sitemaps with no usable/new "
                                f"URLs — stopping early with {len(discovered)} urls [{origin}]")
                    break

    LOGGER.info(f"[DiscoveryTiming] sitemap discovery total ({time.time() - _t_start:.1f}s, "
                f"{len(discovered)} urls) [{origin}]")
    return discovered if max_urls is None else discovered[:max_urls]

def discover_from_feeds(
    base_url: str,
    max_urls: Optional[int] = None,
    cutoff_date: Optional[datetime] = None,
    allowed_domain: Optional[str] = None,
    entry_dates: Optional[Dict[str, datetime]] = None,
    entry_contents: Optional[Dict[str, Dict[str, str]]] = None,
) -> List[str]:
    """
    Discovers article URLs from RSS/Atom/JSON feeds.
    Returns a list of absolute URLs found in feed <link> elements.

    max_urls: caps the number of URLs returned. If None (default), the
        KS_FEED_MAX_URLS env var is used; if that is also unset/None,
        discovery is unlimited.
    cutoff_date: if provided, entries whose pubDate/updated date (or a
        date embedded in the URL) is older than cutoff_date are discarded
        immediately. Entries with no determinable date are kept.
    allowed_domain: strict domain isolation. Defaults to the bare domain of
        `base_url`. Any feed entry pointing off-domain (syndicated/partner
        content, ad networks, etc.) is dropped immediately.
    entry_dates: optional output dict, populated with {url: entry_date} for
        every discovered URL whose feed entry had a parseable pubDate/
        updated date. Lets a caller (FeedAdapter) prefer the feed's own
        reliable date over re-deriving one from the article page's HTML,
        which fails on sites whose article pages carry no machine-readable
        date at all -- confirmed live on afd.gov.bd (a Drupal feed): the
        page-level date extractor fell back to a 2000-01-01 sentinel, which
        then always failed the 90-day cutoff regardless of the article's
        real (recent) pubDate from the feed.
    """
    # 2026-12-03: hosts listed under "skip_discovery_guesses" (config/botasaurus_routed_domains.json)
    # have no sitemap/feed and answer 403 to every guessed path; the ~18 guesses per run trip the
    # site's WAF and the real seed page is then blocked too (ajouronline.com). Skip guessing.
    try:
        from backend.botasaurus_routing import skip_browser_for_discovery as _skip_guess
        if _skip_guess(base_url):
            return []
    except Exception:
        pass

    if max_urls is None:
        max_urls = _env_int("KS_FEED_MAX_URLS", None)

    parsed = urllib.parse.urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"

    if allowed_domain is None:
        allowed_domain = parsed.netloc

    discovered: list[str] = []
    seen: set[str] = set()

    feed_candidates = [base_url] + [origin + g for g in FEED_GUESSES]

    _time_budget = _env_float(_FEED_TIME_BUDGET_ENV, _DEFAULT_FEED_TIME_BUDGET)
    _consecutive_empty = 0

    def _within_limit() -> bool:
        return max_urls is None or len(discovered) < max_urls

    _t_start = time.time()
    fetched = _fetch_many(feed_candidates)
    LOGGER.info(f"[DiscoveryTiming] RSS/feed guesses ..... {time.time() - _t_start:.1f}s "
                f"({sum(1 for r in fetched.values() if r is not None)}/{len(feed_candidates)} found) [{origin}]")

    for feed_url in feed_candidates:
        if not _within_limit():
            break
        # Fix 4/1: RSS feeds are optional and must never block discovery for
        # long — bail out once the time budget is spent or once several
        # feeds in a row have produced nothing new.
        if time.time() - _t_start > _time_budget:
            LOGGER.info(f"[DiscoveryTiming] feed discovery time budget ({_time_budget:.0f}s) "
                        f"exceeded — stopping early with {len(discovered)} urls [{origin}]")
            break
        if _consecutive_empty >= _MAX_CONSECUTIVE_EMPTY_SOURCES:
            LOGGER.info(f"[DiscoveryTiming] {_consecutive_empty} consecutive empty/duplicate-only feeds — "
                        f"stopping early with {len(discovered)} urls [{origin}]")
            break

        resp = fetched.get(feed_url)
        if not resp:
            _consecutive_empty += 1
            continue

        ct = resp.headers.get("Content-Type", "")
        feed_text = _response_text(resp, feed_url)
        if not _is_feed(feed_text, ct):
            _consecutive_empty += 1
            continue

        _before_count = len(discovered)

        def _extract_item_text(tag) -> str:
            if tag is None:
                return ""
            raw = tag.get_text(" ", strip=True)
            if not raw:
                return ""
            if "<" in raw or "&" in raw:
                import html as _htmllib
                try:
                    return BeautifulSoup(_htmllib.unescape(raw), "html.parser").get_text(" ", strip=True)
                except Exception:
                    return _htmllib.unescape(raw)
            return raw

        def _maybe_add(url: str, entry_date: Optional[datetime], item_meta: Optional[Dict[str, str]] = None):
            if not (url.startswith("http") and url not in seen):
                return
            if not is_same_domain(url, allowed_domain):
                return
            if cutoff_date is not None:
                effective_date = entry_date if entry_date is not None else extract_date_from_url(url)
                if effective_date is not None and effective_date < cutoff_date:
                    return
            discovered.append(url)
            seen.add(url)
            if entry_dates is not None and entry_date is not None:
                entry_dates[url] = entry_date
            if entry_contents is not None and item_meta:
                entry_contents[url] = item_meta

        # Parse as XML
        try:
            soup = BeautifulSoup(feed_text, "xml")
            # RSS: <link> + <pubDate> inside <item>
            for item in soup.find_all("item"):
                if not _within_limit():
                    break
                link = item.find("link")
                if link and link.get_text():
                    url = link.get_text().strip()
                    pub_date_tag = item.find("pubDate")
                    entry_date = _parse_iso_date(pub_date_tag.get_text()) if pub_date_tag else None
                    meta = None
                    if entry_contents is not None:
                        t_tag = item.find("title")
                        enc_tag = item.find("content:encoded") or item.find("encoded") or item.find("content")
                        desc_tag = item.find("description") or item.find("summary")
                        auth_tag = item.find("dc:creator") or item.find("creator") or item.find("author")
                        body_txt = _extract_item_text(enc_tag) or _extract_item_text(desc_tag)
                        desc_txt = _extract_item_text(desc_tag) or body_txt[:400]
                        meta = {
                            "title": _extract_item_text(t_tag)[:200],
                            "body": body_txt,
                            "description": desc_txt[:500],
                            "author": (_extract_item_text(auth_tag) or "Unknown")[:100],
                        }
                    _maybe_add(url, entry_date, meta)
            # Atom: <link href="..."> + <updated>/<published> inside <entry>
            for entry in soup.find_all("entry"):
                if not _within_limit():
                    break
                link = entry.find("link")
                if link and link.get("href"):
                    url = link.get("href").strip()
                    date_tag = entry.find("published") or entry.find("updated")
                    entry_date = _parse_iso_date(date_tag.get_text()) if date_tag else None
                    meta = None
                    if entry_contents is not None:
                        t_tag = entry.find("title")
                        enc_tag = entry.find("content")
                        desc_tag = entry.find("summary")
                        auth_tag = entry.find("author")
                        body_txt = _extract_item_text(enc_tag) or _extract_item_text(desc_tag)
                        desc_txt = _extract_item_text(desc_tag) or body_txt[:400]
                        meta = {
                            "title": _extract_item_text(t_tag)[:200],
                            "body": body_txt,
                            "description": desc_txt[:500],
                            "author": (_extract_item_text(auth_tag) or "Unknown")[:100],
                        }
                    _maybe_add(url, entry_date, meta)
        except Exception:
            # Fallback: regex scrape for URLs in feed body (no dates available)
            for url in URL_IN_TEXT_RE.findall(feed_text):
                if not _within_limit():
                    break
                _maybe_add(url, None)

        # Fix 1/3: a feed that produced no net-new URLs (empty, all
        # duplicates, or all filtered by cutoff/domain) counts toward the
        # early-exit streak; a productive feed resets it.
        if len(discovered) > _before_count:
            _consecutive_empty = 0
        else:
            _consecutive_empty += 1

    LOGGER.info(f"[DiscoveryTiming] RSS discovery total ({time.time() - _t_start:.1f}s, "
                f"{len(discovered)} urls) [{origin}]")
    return discovered if max_urls is None else discovered[:max_urls]