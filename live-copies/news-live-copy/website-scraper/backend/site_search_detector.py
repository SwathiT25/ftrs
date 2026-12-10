"""
site_search_detector.py
Site-native search detection and URL discovery engine for KeywordScout v2.0.

Detects whether a submitted URL's website exposes a native search feature,
constructs a search request using that feature, and returns discovered URLs.

This module is ADDITIVE to the existing crawl pipeline. It must never raise
exceptions to its caller — all failures return None, letting the caller fall
through to the existing crawl logic.

Dependencies: bs4 (already in requirements), urllib.parse (stdlib).
No new dependencies required.

## Changes
- Added _is_search_url() helper to identify search result pages and WordPress
  paginated search URLs (/page/N/?s=query pattern).
- Added _is_search_url() guard inside _extract_result_urls() to prevent search
  result listing pages from being returned as content URLs.
- Added _PATH_PAGINATION_RE and _SEARCH_PARAM_RE compiled patterns.
"""

import os
import re
import urllib.parse
from datetime import datetime, timezone
from typing import Optional, List, Tuple
from bs4 import BeautifulSoup

from backend.sitemap_discovery import extract_date_from_url

# ── Search signal patterns ────────────────────────────────────────────────────
#
# ## Bugfix (Joomla / native-search recall investigation)
# The previous `_SEARCH_ATTR_RE` used `\b(search|...|s|...)\b` word-boundary
# matching. `\b` only fires between a \w character and a non-\w character (or
# string start/end). Because `_` and letters are all \w characters, this regex
# could NEVER match compound identifiers with no separator, such as Joomla's
# native search field `name="searchword"` (no boundary between "search" and
# "word") or `id="mod_search_searchword"` (underscores don't break \w runs
# either). That silently made the detector blind to Joomla's `mod_search` /
# `com_search` form — the most common native search implementation in the
# wild — causing every keyword search on a Joomla site to always fall through
# to the (much lower-recall) DuckDuckGo `site:` fallback.
#
# Fix: split signal terms into tiers instead of one blanket word-boundary regex:
#   - _SEARCH_SUBSTR_TERMS: unambiguous, longer tokens where a plain substring
#     check is safe and catches compound identifiers like "searchword",
#     "mod_search_searchword", "txtSearchWord", etc.
#   - _SEARCH_WORD_RE: short/ambiguous tokens ("find", "term", "terms",
#     "text") that still need a word-boundary check to avoid false positives.
#   - _SEARCH_EXACT_TERMS: single-letter conventions used verbatim by real
#     frameworks (WordPress's `name="s"`, generic `name="q"`) — matched only
#     on exact (trimmed) equality, never as a substring, so we don't treat
#     every attribute that happens to contain the letter "s" as a signal.
_SEARCH_SUBSTR_TERMS = ('search', 'query', 'keyword', 'buscar', 'suche', 'zoeken')
_SEARCH_WORD_RE = re.compile(r'\b(find|term|terms|text)\b', re.IGNORECASE)
_SEARCH_EXACT_TERMS = {'s', 'q'}


def _has_search_signal(value: str) -> bool:
    """
    Returns True if the given attribute value (name/id/placeholder/class/etc.)
    signals a search field/form. See bugfix note above for why this replaces
    a single word-boundary regex.
    """
    v = (value or "").strip().lower()
    if not v:
        return False
    if v in _SEARCH_EXACT_TERMS:
        return True
    if any(term in v for term in _SEARCH_SUBSTR_TERMS):
        return True
    return bool(_SEARCH_WORD_RE.search(v))


# Matches form action URLs indicating a search endpoint
_SEARCH_ACTION_RE = re.compile(
    r'(search|find|query|results|buscar|suche|zoeken|/?s=|/?q=)',
    re.IGNORECASE
)

# URL patterns that indicate pagination in search results
_PAGINATION_RE = re.compile(
    r'[?&](page|p|pg|paged|start|offset|from)=\d+',
    re.IGNORECASE
)

# Matches WordPress-style path-based pagination: /page/2/, /page/3/, etc.
# Combined with a search query param, this identifies paginated search results.
_PATH_PAGINATION_RE = re.compile(
    r'/page/\d+/?',
    re.IGNORECASE
)

# Matches query parameters that indicate a search query is in the URL.
# Used to distinguish search-result pagination from archive pagination.
_SEARCH_PARAM_RE = re.compile(
    r'[?&](q|s|query|search|keyword|keywords|find|keys|searchword|term)=',
    re.IGNORECASE
)

# Matches taxonomy/index pages (tag clouds, category archives, label pages).
# These are near-universally rendered as a sidebar/footer widget on EVERY page
# of a site (Joomla "component/tags/tag/...", WordPress "/tag/", "/category/",
# Blogger "/label/", generic "/topic(s)/"), so when a search-results page is
# scraped for links, its tag-cloud widget gets swept in alongside the real
# result links — even though tag/category pages are just link indexes with no
# article content matching the search keyword. Exclude them the same way
# pagination and search-endpoint URLs are already excluded below.
_TAXONOMY_RE = re.compile(
    r'/(tags?|categor(?:y|ies)|labels?|topics?|taxonomy)/',
    re.IGNORECASE
)

# File extensions to exclude from discovered result URLs
_SKIP_EXTENSIONS = {
    '.pdf', '.jpg', '.jpeg', '.png', '.gif', '.svg', '.webp',
    '.zip', '.tar', '.gz', '.css', '.js', '.xml', '.json',
    '.mp4', '.mp3', '.wav', '.avi', '.mov', '.ico', '.woff',
    '.woff2', '.ttf', '.eot'
}

def _env_int(name: str, default):
    """
    Reads an optional integer limit from the environment. Unset/empty ->
    `default`. "", "0", "none", "unlimited" (case insensitive) -> None
    (no cap). Invalid values fall back to `default`.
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


# Maximum URLs to return per site-search discovery run.
# Configurable via KS_SITE_SEARCH_MAX_URLS; unset/None = unlimited.
MAX_DISCOVERY_URLS = _env_int("KS_SITE_SEARCH_MAX_URLS", None)

# Maximum additional pages to follow during pagination.
# Configurable via KS_SITE_SEARCH_MAX_PAGES; unset/None = unlimited.
MAX_PAGINATION_PAGES = _env_int("KS_SITE_SEARCH_MAX_PAGES", None)

# ── Selectors used by the dynamic (Selenium) search detector ─────────────────
# A search input that's already visible on the page (no need to open anything).
_JS_SEARCH_INPUT_SELECTORS = [
    'input[type="search"]',
    'input[name*="search" i]',
    'input[id*="search" i]',
    'input[placeholder*="search" i]',
    'input[aria-label*="search" i]',
    'input[class*="search" i]',
]

# Icons/buttons that typically open a hidden search overlay (magnifying glass etc).
_JS_SEARCH_TRIGGER_SELECTORS = [
    'button[aria-label*="search" i]',
    'a[aria-label*="search" i]',
    'button[class*="search" i]',
    'a[class*="search" i]',
    '[class*="search-icon" i]',
    '[class*="search-toggle" i]',
    '[class*="search-trigger" i]',
    '[data-testid*="search" i]',
]

# "Load more" / "next page" style controls for JS-rendered result lists that
# don't use plain URL-based pagination.
_JS_LOAD_MORE_SELECTORS = [
    'button[class*="load-more" i]',
    'a[class*="load-more" i]',
    'button[aria-label*="load more" i]',
    'button[class*="next" i]',
    'a[class*="next" i][rel="next"]',
    'a[rel="next"]',
]


def _get_origin(url: str) -> str:
    """Returns scheme://netloc for a URL."""
    parsed = urllib.parse.urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _get_domain(url: str) -> str:
    """Returns the bare domain (no www.) for a URL."""
    netloc = urllib.parse.urlparse(url).netloc.lower()
    return netloc[4:] if netloc.startswith("www.") else netloc


def _is_same_domain(url: str, origin_domain: str) -> bool:
    """Returns True if a URL belongs to the same domain."""
    return _get_domain(url) == origin_domain


def _is_skippable_url(url: str) -> bool:
    """Returns True if a URL should be excluded from results (static assets, anchors)."""
    parsed = urllib.parse.urlparse(url)
    if parsed.fragment and not parsed.path:
        return True
    ext = os.path.splitext(parsed.path)[1].lower()
    return ext in _SKIP_EXTENSIONS


def _is_navigation_url(url: str, base_url: str) -> bool:
    """
    Heuristic: returns True if a URL looks like navigation/pagination
    rather than a content result.
    """
    parsed = urllib.parse.urlparse(url)
    path = parsed.path.rstrip('/')
    # Very short paths (home, /about, /contact) are likely navigation
    segments = [s for s in path.split('/') if s]
    if len(segments) == 0:
        return True
    # Pagination params in URL
    if _PAGINATION_RE.search(url):
        return True  # Pagination links are NOT content, they are navigation
    return False


def _is_search_url(url: str) -> bool:
    """
    Returns True if the given URL is a search result listing page or
    a paginated search results page — NOT a content article.

    Two patterns are caught:
    1. URL path contains a known search endpoint segment (/search, /find, /results).
    2. URL has BOTH a path-based pagination pattern (/page/N/) AND a search query
       parameter (?s=, ?q=, etc.) — the WordPress paginated search pattern.

    This is intentionally conservative: pagination alone (/page/2/) is NOT filtered
    because paginated article archives are valid content sources.
    """
    parsed = urllib.parse.urlparse(url)
    path = parsed.path.lower()
    query = parsed.query

    # Rule 1: Path is a search endpoint
    search_path_segments = ('/search', '/find/', '/results', '/site-search', '/query')
    for seg in search_path_segments:
        if seg in path:
            return True

    # Rule 2: WordPress paginated search — /page/N/ + search query param
    if _PATH_PAGINATION_RE.search(path) and _SEARCH_PARAM_RE.search('?' + query):
        return True

    # Rule 3: Query string alone contains a search param (covers ?s=, ?q=, ?search=)
    if _SEARCH_PARAM_RE.search('?' + query):
        return True

    return False


def _is_taxonomy_url(url: str) -> bool:
    """
    Returns True if the URL is a tag/category/label/topic index page rather
    than an article/content page.

    Taxonomy widgets (tag clouds, "related categories" sidebars) are rendered
    on nearly every page of a site — including search-results pages — so a
    naive link scrape of a results page will pick these up as if they were
    real results. They contain a list of links, not article content, and are
    never a match for a keyword search, so they're filtered out here the same
    way pagination and search-endpoint URLs already are.
    """
    parsed = urllib.parse.urlparse(url)
    path = parsed.path.lower()
    return bool(_TAXONOMY_RE.search(path))


def _detect_search_form(soup: BeautifulSoup) -> Optional[Tuple[str, str, dict, str]]:
    """
    Searches the parsed HTML for a site search form.

    Returns: (action_url, input_name, hidden_fields_dict, method) if found, else None.
    `method` is "get" or "post" (lowercased), so the caller can submit the
    search request the way the site's own form actually does.

    Strategy:
    1. Find all <form> elements.
    2. Score each form by its inputs for search signals.
    3. Return the highest-scored form's action + search input name + hidden fields.

    ## Bugfix note
    Previously POST-method forms were penalized (-2) on the theory that
    "GET is required for site search". That's wrong in practice: Joomla's
    native `mod_search`/`com_search` widget — one of the most common native
    search implementations on the web — submits via POST by default, and
    many other CMS search widgets do the same. Penalizing POST pushed those
    forms below the acceptance threshold, so real native search was never
    detected on such sites and every search fell through to the much lower-
    recall DuckDuckGo `site:` fallback. The method is no longer scored; it's
    only recorded so the request can be submitted correctly (see discover()).
    """
    best_form = None
    best_input_name = None
    best_method = "get"
    best_score = 0

    for form in soup.find_all("form"):
        form_action = form.get("action", "")
        form_score = 0
        search_input = None

        # Score the form action URL
        if form_action and _SEARCH_ACTION_RE.search(form_action):
            form_score += 3

        method = (form.get("method") or "get").lower()
        # NOTE: method is intentionally not scored (see bugfix note above).

        # Score form role/class/id attributes
        for attr in ("role", "class", "id", "aria-label"):
            val = form.get(attr, "")
            if isinstance(val, list):
                val = " ".join(val)
            if _has_search_signal(str(val)):
                form_score += 2

        # Score inputs inside the form
        for inp in form.find_all("input"):
            inp_type = (inp.get("type") or "text").lower()
            inp_name = inp.get("name", "")
            inp_id = inp.get("id", "")
            inp_placeholder = inp.get("placeholder", "")
            # Legacy widgets (older Joomla/jQuery templates) show placeholder
            # text via a literal `value="Search..."` + onfocus/onblur JS
            # instead of the HTML5 `placeholder` attribute. Check both.
            inp_value = inp.get("value", "") if inp_type in ("text", "") else ""

            if inp_type == "search":
                form_score += 5
                if not search_input:
                    search_input = inp
            elif inp_type in ("text", ""):
                for attr_val in (inp_name, inp_id, inp_placeholder, inp_value):
                    if _has_search_signal(str(attr_val)):
                        form_score += 3
                        if not search_input:
                            search_input = inp
                        break

        if form_score > best_score and search_input is not None:
            best_score = form_score
            best_form = form
            best_method = method
            best_input_name = search_input.get("name") or search_input.get("id") or "q"

    if best_form is None or best_score < 2:
        return None

    # Collect hidden input fields (CSRF tokens, site IDs, task/option params
    # for Joomla's com_search, etc.)
    hidden_fields = {}
    for inp in best_form.find_all("input", type="hidden"):
        name = inp.get("name")
        value = inp.get("value", "")
        if name:
            hidden_fields[name] = value

    action = best_form.get("action", "")
    return action, best_input_name, hidden_fields, best_method


def _build_search_url(action: str, input_name: str, keyword: str,
                      hidden_fields: dict, base_url: str) -> str:
    """Constructs the absolute search URL with keyword and hidden fields."""
    # Resolve relative action against base URL
    absolute_action = urllib.parse.urljoin(base_url, action) if action else base_url

    params = {input_name: keyword}
    params.update(hidden_fields)

    # If action already contains query params, merge intelligently
    parsed_action = urllib.parse.urlparse(absolute_action)
    existing_params = dict(urllib.parse.parse_qsl(parsed_action.query))
    existing_params.update(params)

    new_query = urllib.parse.urlencode(existing_params)
    return urllib.parse.urlunparse(parsed_action._replace(query=new_query))


def _extract_result_urls(soup: BeautifulSoup, search_url: str,
                         origin_domain: str) -> Tuple[List[str], Optional[str]]:
    """
    Extracts content URLs from a search results page.

    Returns:
        - List of discovered content URLs (same-domain, non-navigation, non-asset).
        - Next page URL string if pagination is detected, else None.
    """
    discovered = []
    seen = set()
    next_page_url = None

    # Helper to parse page number from a URL
    def get_page_num(url: str) -> Optional[int]:
        parsed_url = urllib.parse.urlparse(url)
        query_params = urllib.parse.parse_qs(parsed_url.query)
        for param in ('page', 'p', 'pg', 'paged', 'start', 'offset', 'from'):
            if param in query_params:
                val = query_params[param][0]
                if val.isdigit():
                    return int(val)
        return None

    current_page = get_page_num(search_url) or 1
    target_next_page = current_page + 1

    candidate_next_pages = []

    for a in soup.find_all("a", href=True):
        href = a.get("href", "").strip()
        if not href:
            continue

        abs_url = urllib.parse.urljoin(search_url, href)
        parsed = urllib.parse.urlparse(abs_url)

        # Only http/https
        if parsed.scheme not in ("http", "https"):
            continue

        # Must be same domain
        if not _is_same_domain(abs_url, origin_domain):
            continue

        # Skip static assets and pure anchors
        if _is_skippable_url(abs_url):
            continue

        # Detect pagination link — capture as next_page, don't add to results
        rel = a.get("rel", [])
        if isinstance(rel, list):
            rel = " ".join(rel)
        
        text = a.get_text().strip().lower()
        
        # Scenario A: Explicit rel="next"
        if "next" in rel.lower():
            next_page_url = abs_url
            continue

        # Scenario B: Text indicates next/forward/etc.
        is_text_next = any(x in text for x in ("next", ">", "»", "forward"))
        if is_text_next and _PAGINATION_RE.search(abs_url):
            next_page_url = abs_url
            continue

        # Scenario C: Keep track of pagination links for numerical page check
        if _PAGINATION_RE.search(abs_url):
            link_page = get_page_num(abs_url)
            if link_page == target_next_page:
                candidate_next_pages.append(abs_url)
            continue

        # Skip general navigation/pagination pages
        if _is_navigation_url(abs_url, search_url):
            continue

        # NEW: Skip search result pages and paginated search pages
        # This catches /page/2/?s=query (WordPress) and /search?q=query endpoints
        # that appear as links ON the search results page we just fetched.
        if _is_search_url(abs_url):
            continue

        # Skip tag/category/label/topic taxonomy pages (tag-cloud/sidebar
        # widgets rendered on the search-results page itself, not real
        # article results — see _is_taxonomy_url docstring).
        if _is_taxonomy_url(abs_url):
            continue

        # Deduplicate (strip fragment)
        clean_url = urllib.parse.urlunparse(parsed._replace(fragment=""))
        if clean_url not in seen:
            seen.add(clean_url)
            discovered.append(clean_url)

    # Also check <link rel="next"> in <head> for paginated search results
    if not next_page_url:
        link_next = soup.find("link", rel=lambda r: r and "next" in r)
        if link_next and link_next.get("href"):
            next_page_url = urllib.parse.urljoin(search_url, link_next.get("href"))

    # Fallback to numerical target next page candidate
    if not next_page_url and candidate_next_pages:
        next_page_url = candidate_next_pages[0]

    return discovered, next_page_url


class SiteSearchDetector:
    """
    Detects site-native search on a URL, executes the search with a keyword,
    and returns all discovered result URLs.

    Usage:
        detector = SiteSearchDetector(crawler_instance)
        urls = detector.discover(url="https://example.com/news", keyword="climate")
        if urls is None:
            # No site search found — fall through to existing crawl logic
            pass
        else:
            # Use urls as candidate_urls
            pass
    """

    def __init__(self, crawler):
        """
        Args:
            crawler: An existing backend.crawler.Crawler instance.
                     Reuses its fetch_page() and session — never creates its own.
        """
        self._crawler = crawler

    def _fetch_html(self, url: str, engine: str = "fast",
                    ignore_robots: bool = False) -> Optional[str]:
        """Fetches HTML using the shared crawler. Returns None on any failure."""
        try:
            return self._crawler.fetch_page(url, engine=engine,
                                            ignore_robots=ignore_robots)
        except Exception:
            return None

    def _fetch_html_post(self, url: str, data: dict,
                         ignore_robots: bool = False) -> Optional[str]:
        """
        Submits a search request via POST, mirroring the site's own native
        search form (e.g. Joomla's mod_search/com_search, which posts to
        index.php by default). Reuses the shared crawler's session/headers
        so cookies, proxy config, and User-Agent stay consistent with the
        rest of the pipeline. Returns None on any failure — caller falls
        through to existing crawl logic, never raises.
        """
        try:
            if not ignore_robots and not self._crawler.is_allowed_by_robots(url):
                return None
            response = self._crawler.session.post(
                url, data=data, timeout=(5, 25), allow_redirects=True
            )
            response.raise_for_status()
            return response.text
        except Exception:
            return None

    def _detect_on_page(self, url: str, engine: str,
                        ignore_robots: bool) -> Optional[Tuple[str, str, dict, str, str]]:
        """
        Tries to detect a search form on the given URL.

        Returns: (action, input_name, hidden_fields, base_url, method) or None.
        """
        html = self._fetch_html(url, engine, ignore_robots)
        if not html:
            return None

        soup = BeautifulSoup(html, "html.parser")
        result = _detect_search_form(soup)
        if result:
            action, input_name, hidden_fields, method = result
            return action, input_name, hidden_fields, url, method

        return None

    def discover(
        self,
        url: str,
        keyword: str,
        engine: str = "fast",
        ignore_robots: bool = False,
        cutoff_date: Optional[datetime] = None,
    ) -> Optional[List[str]]:
        """
        Main entry point. Attempts site search detection and discovery.

        Detection order:
          1. Try the submitted URL itself.
          2. If not found, try the homepage (scheme://netloc/).

        cutoff_date: if provided, a result URL whose publication date can be
            confidently determined from the URL itself (no download required)
            and is older than cutoff_date is discarded immediately and never
            returned — mirrors the same pre-download date pre-filter used by
            sitemap/feed/multi-level discovery. A URL with no determinable
            date is always kept and falls through to the existing full-crawl
            date check.

        Returns:
          - List[str]: discovered URLs if site search was found and used.
          - None: if no site search detected OR if any error occurs during discovery.
            Caller must treat None as "fall through to existing crawl logic".
        """
        try:
            origin = _get_origin(url)
            origin_domain = _get_domain(url)
            homepage = origin + "/"

            # Step 1: Try to detect on the submitted URL
            detection = self._detect_on_page(url, engine, ignore_robots)

            # Step 2: If not found, try the homepage (only if different from submitted URL)
            if detection is None and url.rstrip("/") != homepage.rstrip("/"):
                detection = self._detect_on_page(homepage, engine, ignore_robots)

            if detection is None:
                return None  # No site search found — caller falls through

            action, input_name, hidden_fields, base_url, method = detection

            # Step 3: Build the search request.
            # GET forms: query-string URL, exactly as before.
            # POST forms (e.g. Joomla's mod_search/com_search, which is POST
            # by default): submit the actual POST request instead of hoping
            # the server also honors the params as a GET query string. Some
            # frameworks only read $_POST-equivalent data, so appending the
            # params to the URL and issuing a GET would silently return the
            # normal homepage/listing instead of search results.
            absolute_action = urllib.parse.urljoin(base_url, action) if action else base_url
            params = {input_name: keyword}
            params.update(hidden_fields)

            if method == "post":
                search_url = absolute_action
                results_html = self._fetch_html_post(search_url, params, ignore_robots)
            else:
                search_url = _build_search_url(
                    action, input_name, keyword, hidden_fields, base_url
                )
                results_html = self._fetch_html(search_url, engine, ignore_robots)

            if not results_html:
                return None  # Search page fetch failed — fall through

            # Step 5: Extract URLs from results, follow pagination
            all_discovered: List[str] = []
            seen_pages: set = {search_url}
            current_url = search_url
            current_html = results_html
            pages_followed = 0

            while True:
                soup = BeautifulSoup(current_html, "html.parser")
                page_urls, next_page = _extract_result_urls(
                    soup, current_url, origin_domain
                )

                for u in page_urls:
                    if u in all_discovered:
                        continue
                    if cutoff_date is not None:
                        _hint_date = extract_date_from_url(u)
                        if _hint_date is not None:
                            if _hint_date.tzinfo is None:
                                _hint_date = _hint_date.replace(tzinfo=timezone.utc)
                            if _hint_date < cutoff_date:
                                print(f"[Discovery] Skipping old article (pre-filter): {u}")
                                continue
                    all_discovered.append(u)

                # Stop if we have enough URLs (None = unlimited)
                if MAX_DISCOVERY_URLS is not None and len(all_discovered) >= MAX_DISCOVERY_URLS:
                    break

                # Stop if no next page or we've followed enough pages (None = unlimited)
                if (not next_page or next_page in seen_pages
                        or (MAX_PAGINATION_PAGES is not None and pages_followed >= MAX_PAGINATION_PAGES)):
                    break

                # Follow pagination
                seen_pages.add(next_page)
                next_html = self._fetch_html(next_page, engine, ignore_robots)
                if not next_html:
                    break

                current_url = next_page
                current_html = next_html
                pages_followed += 1

            # Return None if we found zero URLs (likely a detection false-positive)
            # so the caller falls through to the existing link-expansion logic
            if not all_discovered:
                return None

            return all_discovered if MAX_DISCOVERY_URLS is None else all_discovered[:MAX_DISCOVERY_URLS]

        except Exception:
            # Never raise to caller — always return None on any unhandled error
            return None

    # ── Dynamic (JS-driven) site search ───────────────────────────────────────
    def discover_dynamic(
        self,
        url: str,
        keyword: str,
        origin_domain: Optional[str] = None,
        cutoff_date: Optional[datetime] = None,
    ) -> Optional[List[str]]:
        """
        Selenium-driven fallback for sites whose search is a JS widget rather
        than a plain HTML <form> — search icons that open an overlay, AJAX/fetch
        search, React/Vue/Angular components, Algolia/ElasticSearch frontends.

        Reuses the shared crawler's cached Selenium driver (never opens its own
        browser instance). Never raises — returns None on any failure or if no
        usable search UI is found, so the caller can fall through.

        cutoff_date: see discover() — same pre-download, URL-based date
        pre-filter; undated results are always kept.
        """
        try:
            from backend.crawler import SELENIUM_AVAILABLE
        except Exception:
            SELENIUM_AVAILABLE = False

        if not SELENIUM_AVAILABLE:
            return None

        try:
            from selenium.webdriver.common.by import By
            from selenium.webdriver.common.keys import Keys
            from selenium.webdriver.support.ui import WebDriverWait
            from selenium.webdriver.support import expected_conditions as EC
            from selenium.common.exceptions import (
                TimeoutException, ElementNotInteractableException,
                StaleElementReferenceException, NoSuchElementException,
            )
        except Exception:
            return None

        import time as _time

        try:
            driver = self._crawler._get_selenium_driver()
            origin_domain = origin_domain or _get_domain(url)

            driver.get(url)
            try:
                WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located((By.TAG_NAME, "body"))
                )
            except TimeoutException:
                pass

            def _find_visible(selectors):
                for sel in selectors:
                    try:
                        for el in driver.find_elements(By.CSS_SELECTOR, sel):
                            try:
                                if el.is_displayed() and el.is_enabled():
                                    return el
                            except StaleElementReferenceException:
                                continue
                    except Exception:
                        continue
                return None

            # Step 1: look for an already-visible search input.
            search_input = _find_visible(_JS_SEARCH_INPUT_SELECTORS)

            # Step 2: if none visible, click a likely search-trigger icon/button
            # to open the search overlay, then look again.
            if search_input is None:
                trigger = _find_visible(_JS_SEARCH_TRIGGER_SELECTORS)
                if trigger is not None:
                    try:
                        driver.execute_script("arguments[0].click();", trigger)
                        _time.sleep(1.2)
                        search_input = _find_visible(_JS_SEARCH_INPUT_SELECTORS)
                    except Exception:
                        search_input = None

            if search_input is None:
                return None  # No usable search UI found — caller falls through

            # Step 3: type the keyword and submit.
            url_before = driver.current_url
            try:
                search_input.click()
                search_input.clear()
            except (ElementNotInteractableException, StaleElementReferenceException):
                pass
            try:
                search_input.send_keys(keyword)
                search_input.send_keys(Keys.RETURN)
            except Exception:
                return None

            # Step 4: wait for results to render — either the URL changes
            # (server-rendered search page) or the DOM updates in place (AJAX).
            try:
                WebDriverWait(driver, 8).until(lambda d: d.current_url != url_before)
            except TimeoutException:
                _time.sleep(2.5)  # AJAX search — give the in-place render time

            # Step 5: extract result links, following "load more"/next-page
            # controls a few times to gather a fuller result set.
            all_discovered: List[str] = []
            seen_local: set = set()
            pages_followed = 0

            while True:
                soup = BeautifulSoup(driver.page_source, "html.parser")
                page_urls, _ = _extract_result_urls(soup, driver.current_url, origin_domain)
                for u in page_urls:
                    if u in seen_local:
                        continue
                    if cutoff_date is not None:
                        _hint_date = extract_date_from_url(u)
                        if _hint_date is not None:
                            if _hint_date.tzinfo is None:
                                _hint_date = _hint_date.replace(tzinfo=timezone.utc)
                            if _hint_date < cutoff_date:
                                print(f"[Discovery] Skipping old article (pre-filter): {u}")
                                seen_local.add(u)
                                continue
                    all_discovered.append(u)
                    seen_local.add(u)

                if MAX_DISCOVERY_URLS is not None and len(all_discovered) >= MAX_DISCOVERY_URLS:
                    break
                if MAX_PAGINATION_PAGES is not None and pages_followed >= MAX_PAGINATION_PAGES:
                    break

                load_more = _find_visible(_JS_LOAD_MORE_SELECTORS)
                if load_more is None:
                    break
                try:
                    driver.execute_script("arguments[0].scrollIntoView(true);", load_more)
                    driver.execute_script("arguments[0].click();", load_more)
                    _time.sleep(1.5)
                    pages_followed += 1
                except Exception:
                    break

            return all_discovered if MAX_DISCOVERY_URLS is None else all_discovered[:MAX_DISCOVERY_URLS] if all_discovered else None

        except Exception:
            return None