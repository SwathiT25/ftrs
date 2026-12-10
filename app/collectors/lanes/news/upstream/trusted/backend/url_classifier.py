"""
url_classifier.py
URL content-type classifier for KeywordScout v2.0.

Filters non-content URLs (search result pages, paginated search pages,
no-results pages) from candidate_urls before they enter the crawl pipeline.

This module is PURELY a filter — no network I/O, no state mutation.
All classification is done on the URL string alone. O(1) per URL.

Dependencies: re, urllib.parse (stdlib only). No new dependencies.
"""
import os
import json
import re
import urllib.parse
from typing import List, Optional

# Query parameter names that signal a search query is in the URL
_SEARCH_QUERY_PARAMS = frozenset({
    "q", "query", "search", "s", "keyword", "keywords", "k",
    "keys", "searchword", "search_api_views_fulltext",
    "text", "term", "find", "sr", "search_query", "search_keyword",
    "buscar", "suche",
})

# Path segments that indicate a search endpoint
_SEARCH_PATH_RE = re.compile(
    r'(/search(?:/|$|\?))'
    r'|(/find(?:/|$|\?))'
    r'|(/results(?:/|$|\?))'
    r'|(/searchresults(?:/|$|\?))'
    r'|(/search-results(?:/|$|\?))'
    r'|(/site-search(?:/|$|\?))'
    r'|(/query(?:/|$|\?))',
    re.IGNORECASE
)

# WordPress path pagination pattern
_WP_PATH_PAGINATION_RE = re.compile(r'/page/\d+/?', re.IGNORECASE)

# Search query param in query string
_SEARCH_PARAM_IN_QUERY_RE = re.compile(
    r'[?&](q|s|query|search|keyword|keywords|find|keys|searchword|term)=',
    re.IGNORECASE
)

# "No results" signals anywhere in the URL
_NO_RESULTS_RE = re.compile(
    r'no[_-]?results|0[_-]?results|not[_-]?found|noresult',
    re.IGNORECASE
)


def _has_search_query_param(parsed: urllib.parse.ParseResult) -> bool:
    """Returns True if the URL has a recognized search query parameter NAME."""
    if not parsed.query:
        return False
    for param_name, _ in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        if param_name.lower() in _SEARCH_QUERY_PARAMS:
            return True
    return False


def is_search_result_page(url: str) -> bool:
    """
    Returns True if the URL is a search result listing page, paginated search
    page, or no-results page. Returns False for all regular content URLs.

    Conservative: when in doubt, returns False (let the URL through).
    A false negative (letting a search page through) is less damaging than a
    false positive (blocking a legitimate article).
    """
    if not url or not url.startswith("http"):
        return False

    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return False

    # Rule 1: Path matches a known search endpoint
    if _SEARCH_PATH_RE.search(parsed.path):
        return True

    # Rule 2: Has a recognized search query parameter name
    if _has_search_query_param(parsed):
        return True

    # Rule 3: WordPress paginated search — /page/N/ in path + search param in query
    # (Pagination alone is NOT filtered — only pagination + search together)
    if _WP_PATH_PAGINATION_RE.search(parsed.path) and _SEARCH_PARAM_IN_QUERY_RE.search('?' + parsed.query):
        return True

    # Rule 4: "No results" signal anywhere in the URL
    if _NO_RESULTS_RE.search(url):
        return True

    return False


def bare_domain(netloc_or_url: str) -> str:
    """
    Normalizes a netloc or full URL down to its bare registrable host:
    lowercased, port stripped, leading 'www.' stripped.
    """
    if not netloc_or_url:
        return ""
    value = netloc_or_url
    if "://" in value:
        value = urllib.parse.urlparse(value).netloc
    value = value.lower().split(":")[0].strip()
    if value.startswith("www."):
        value = value[4:]
    return value


def is_same_domain(url_or_domain: str, allowed_domain: str) -> bool:
    """
    Strict domain-isolation check.

    Returns True only if `url_or_domain` (a URL or a bare/netloc domain
    string) is exactly `allowed_domain` or a genuine subdomain of it
    (e.g. "news.chinadaily.com.cn" matches "chinadaily.com.cn").

    Deliberately NOT a plain `str.endswith()` check: that would let
    "fakechinadaily.com.cn".endswith("chinadaily.com.cn") slip through as a
    false match. A dot boundary is required before the allowed suffix.
    """
    if not allowed_domain:
        return True
    allowed = bare_domain(allowed_domain)
    candidate = bare_domain(url_or_domain)
    if not candidate or not allowed:
        return False
    return candidate == allowed or candidate.endswith("." + allowed)


def is_same_domain_any(url_or_domain: str, allowed_domains) -> bool:
    """True if url_or_domain strictly matches ANY domain in allowed_domains."""
    if not allowed_domains:
        return True
    return any(is_same_domain(url_or_domain, d) for d in allowed_domains)


# ── Non-news / discovery-blocklist patterns ──────────────────────────────────
# URLs that must NEVER enter the discovery queue: login/account/subscription
# systems, forums, admin panels, feed/search endpoints, and similar
# non-article infrastructure that a news site's own navigation links to.
# Matched against hostname (subdomains like "bbs.example.com",
# "subscription.example.com") AND path/query.
_NON_NEWS_SUBDOMAIN_RE = re.compile(
    r'^(subscription|new-subscription|subscribe|member|members|account|'
    r'accounts|login|signin|sign-in|register|signup|sign-up|forum|forums|'
    r'bbs|profile|admin|myaccount|checkout|cart|billing|payment)\.',
    re.IGNORECASE
)

_NON_NEWS_PATH_RE = re.compile(
    r'/(login|logout|signin|sign-in|signup|sign-up|register|registration|'
    r'member|members|membership|account|myaccount|profile|admin|'
    r'wp-admin|wp-login|subscribe|subscription|subscriptions|forum|forums|'
    r'bbs|board|community/(login|register)|password|reset-password|'
    r'forgot-password|captcha|checkout|cart|billing|payment|'
    r'reader/logon|common404\.aspx|terms-conditions|advertising-rates|photo-gallery|careers)'
    r'(?:/|\.php|\.aspx?|$|\?)',
    re.IGNORECASE
)

_NON_NEWS_QUERY_KEYS = frozenset({
    "action", "do", "task",
})
_NON_NEWS_QUERY_VALUE_RE = re.compile(
    r'login|logout|signin|signup|register|member|subscribe|subscription|'
    r'forum|bbs|captcha|profile|admin|password',
    re.IGNORECASE
)

# Bare script filenames commonly used by forum/CMS/login systems
_NON_NEWS_FILENAME_RE = re.compile(
    r'/(member|register|login|signin|signup|account|profile|admin)\.php$',
    re.IGNORECASE
)

# RSS/feed/tag endpoints — useful as discovery *sources* elsewhere, but not
# themselves pages that should be expanded/enqueued during link discovery.
_FEED_OR_TAG_RE = re.compile(
    r'/(rss|feed|feeds|tag|tags)(?:/|\.xml|$|\?)',
    re.IGNORECASE
)

# JavaScript / non-http pseudo-links that must never be enqueued.
_JS_OR_PSEUDO_SCHEME_RE = re.compile(
    r'^\s*(javascript:|mailto:|tel:|#|void\(0\))', re.IGNORECASE
)

# Cloudflare's own internal endpoints (email-obfuscation decoder links,
# challenge-platform assets, rocket-loader, etc.) -- never real content, and
# a unique-hash-per-link path like /cdn-cgi/l/email-protection#<hash> defeats
# normal dedup, so every protected email address on a page becomes its own
# "discovered" URL that 404s. Live-caught on dvb.no: hundreds of these
# spammed the discovery log before ever reaching is_news_article_url.
_CDN_CGI_RE = re.compile(r'/cdn-cgi/', re.IGNORECASE)

# Static asset extensions — never news content.
_STATIC_ASSET_EXT_RE = re.compile(
    r'\.(pdf|docx?|xlsx?|pptx?|jpe?g|png|gif|svg|webp|ico|zip|rar|7z|css|js|mp3|mp4|avi|mov|'
    r'wav|woff2?|ttf|eot|json|xml)$',
    re.IGNORECASE
)


def is_non_news_url(url: str) -> bool:
    """
    Returns True if `url` is clearly NOT a news/article/category/archive
    page and must be excluded from the discovery queue before it is ever
    enqueued or fetched. Covers login/register/member/account/subscription/
    forum/bbs/profile/admin/search/tag/rss/feed endpoints, javascript
    pseudo-links, and static assets.

    Conservative in the OTHER direction from `is_search_result_page`: this
    is a discovery-time gate, so being over-inclusive here just means
    skipping obvious junk — article/category/archive/pagination/HTML
    sitemap pages are left untouched.
    """
    if not url:
        return True
    if _JS_OR_PSEUDO_SCHEME_RE.search(url):
        return True
    if _CDN_CGI_RE.search(url):
        return True
    if not url or not url.startswith("http"):
        return True
    if "{{" in url or "}}" in url or "/https://" in url.lower() or "/http://" in url.lower():
        return True
    if "/facebook.com" in url.lower() or "/twitter.com/" in url.lower():
        return True

    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return True

    host = parsed.netloc.lower()
    path = parsed.path.lower()

    if _NON_NEWS_SUBDOMAIN_RE.search(host):
        return True
    if _NON_NEWS_PATH_RE.search(path):
        return True
    if _NON_NEWS_FILENAME_RE.search(path):
        return True
    if _FEED_OR_TAG_RE.search(path):
        return True
    if _STATIC_ASSET_EXT_RE.search(path):
        return True
    if is_search_result_page(url):
        return True
    if parsed.query:
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
            kl = k.lower()
            if kl in _NON_NEWS_QUERY_KEYS and _NON_NEWS_QUERY_VALUE_RE.search(v or ""):
                return True

    return False


# ── Content-based challenge / verification page detection ───────────────────
# Applied to fetched HTML (not just the URL) so Cloudflare challenge pages,
# meta-refresh "verifying your browser" interstitials, and captcha pages are
# never treated as valid listing pages to expand further — even when their
# URL looks like a normal page.
#
# Split into two tiers. Structural markers are page-source identifiers
# (class names, URL paths) that essentially never occur in real prose, so
# they're trusted unconditionally. Prose markers are ordinary English
# phrases/words that *can* legitimately appear in a real article -- live-
# caught false positives: a survey-methodology article mentioning
# "reCAPTCHA verification appeared first", and an opinion piece using
# "please stand by your oath" idiomatically. Both got flagged as challenge
# pages and would have been wrongly discarded. Prose markers are only
# trusted on short pages, matching the precedent in crawler.py's
# is_error_page() (which requires body_text < 1500 chars for its own
# Cloudflare prose signals) -- a real Cloudflare interstitial's visible
# text is a few hundred characters; a real article's isn't.
_STRUCTURAL_CHALLENGE_RE = re.compile(
    r'cf-browser-verification|cf_chl_|__cf_chl|cdn-cgi/challenge-platform|'
    r'g-recaptcha|captcha-container',
    re.IGNORECASE
)
_PROSE_CHALLENGE_MARKERS_RE = re.compile(
    r'checking your browser|just a moment\.\.\.|ddos protection by|'
    r'attention required! \| cloudflare|please stand by|'
    r'verifying you are human|are you a robot|recaptcha|hcaptcha',
    re.IGNORECASE
)
_META_REFRESH_TAG_RE = re.compile(
    r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]*>', re.IGNORECASE
)
# A genuine verification/challenge interstitial's meta-refresh always
# specifies a real delay+target (e.g. content="5;url=/challenge"). An empty
# content="" is inert boilerplate some CMS templates leave in on every page
# -- confirmed live 2026-08-28 on bdnews24.com: real, successfully-fetched
# articles all carry `<meta http-equiv="refresh" content="">`, which was
# discarding every single one of them as a false "challenge page" regardless
# of the mere-presence check below having nothing to do with Cloudflare/
# Turnstile at all. Require an actual numeric delay before treating this as
# real evidence of a redirect interstitial.
_META_REFRESH_CONTENT_RE = re.compile(r'content=["\']?\s*[0-9]', re.IGNORECASE)
_TAG_RE = re.compile(r'<[^>]+>')
_SHORT_PAGE_CHAR_LIMIT = 1500


def is_challenge_or_verification_page(html: str) -> bool:
    """
    Returns True if fetched HTML looks like a Cloudflare/anti-bot challenge
    page, a meta-refresh verification interstitial, or a captcha page. Such
    pages must not be expanded for further link discovery, nor stored as a
    matched article.
    """
    if not html:
        return False
    sample = html[:5000]
    structural_match = _STRUCTURAL_CHALLENGE_RE.search(sample)
    if structural_match:
        # Same bug class already fixed once above for meta-refresh (see that
        # comment, 2026-08-28/bdnews24.com): a marker's mere PRESENCE isn't
        # proof the whole page is a challenge interstitial. cdn-cgi/
        # challenge-platform in particular is Cloudflare's routine
        # bot-management beacon script, commonly present even on fully
        # successful, non-challenged page loads -- a real long article can
        # carry it near the top and still be a real article. Require the
        # page to ALSO be short, matching the safeguard the prose-marker
        # branch below already has, before treating this as a genuine
        # interstitial rather than routine Cloudflare plumbing on a real page.
        visible_text = _TAG_RE.sub(' ', sample).strip()
        if len(visible_text) < _SHORT_PAGE_CHAR_LIMIT:
            return True
        print(f"[is_challenge_or_verification_page] structural marker "
              f"{structural_match.group(0)!r} matched but page has "
              f"{len(visible_text)} visible chars (>= {_SHORT_PAGE_CHAR_LIMIT}) "
              f"-- treating as a real page, not a challenge interstitial.")
    meta_refresh_match = _META_REFRESH_TAG_RE.search(sample)
    if meta_refresh_match and _META_REFRESH_CONTENT_RE.search(meta_refresh_match.group(0)):
        return True
    if _PROSE_CHALLENGE_MARKERS_RE.search(sample):
        visible_text = _TAG_RE.sub(' ', sample).strip()
        if len(visible_text) < _SHORT_PAGE_CHAR_LIMIT:
            return True
    return False


# Issue 2b: boilerplate/widget content (a "Related Articles" sidebar, a
# paywall gate, a truncated teaser) can pass the challenge-page check above
# and every length/date threshold verify_site.py scores, yet still not be a
# real article body. Only flags SHORT text (< 2000 chars) carrying one of a
# few concrete boilerplate markers -- a long article that happens to contain
# one of these phrases in passing is left alone.
_RELATED_HEADING_RE = re.compile(
    r'^#{1,6}\s*(related articles|you may also like|more from)\s*[:.\-–—]*\s*$',
    re.IGNORECASE
)
_PAYWALL_GATE_RE = re.compile(
    r'you need to be logged in to view this content', re.IGNORECASE
)
_ELLIPSIS_BRACKET_RE = re.compile(r'\[…\]|\[\.\.\.\]')
_BOILERPLATE_LEN_LIMIT = 2000


def _looks_like_article_body(text: str) -> bool:
    """
    Returns False (reject as NOT a real article body) only for SHORT text
    (< 2000 chars) that also shows a concrete boilerplate/widget marker:
    a markdown "### " heading opener, 2+ bracketed-ellipsis truncation
    markers ("[…]"/"[...]"), a login/paywall gate phrase, or a first
    heading line that reads like a "related content" widget rather than an
    article title. Everything else is assumed to be a real article body.
    """
    if not text:
        return True
    stripped = text.strip()
    if len(stripped) >= _BOILERPLATE_LEN_LIMIT:
        return True

    if stripped.startswith("### "):
        return False

    ellipsis_count = len(_ELLIPSIS_BRACKET_RE.findall(text))
    if ellipsis_count >= 2:
        return False

    if _PAYWALL_GATE_RE.search(text):
        return False

    for line in stripped.splitlines():
        line = line.strip()
        if line.startswith("#"):
            if _RELATED_HEADING_RE.match(line):
                return False
            break  # only the FIRST heading line counts; later ones (a real
            # article can legitimately have a "Related Articles" section
            # further down) are not evidence the body itself is boilerplate.

    return True


# A "read more"-style truncation reported by a user turned out, on direct
# inspection of the stored rows, to never actually be a cut-off article body
# -- the real article text was complete in every sampled case. What's
# genuinely happening: a trailing "ALSO READ: <related article title>..."
# teaser link (the related title itself truncated by the SOURCE page's own
# CSS/JS, not by us), or on nagalandpost.com a decorative "···········"
# divider before a related-posts widget, gets appended to the real content
# and IS what ends in an ellipsis. Confirmed live: 30 rows in scraped_news
# (0.05% of 60,397) end this way; every one sampled had a complete article
# above the junk. Strip the trailing junk rather than rejecting the article.
_TRAILING_TEASER_RE = re.compile(
    r'\n?\s*(?:ALSO\s+READ|READ\s+ALSO|RELATED)\s*:.*\Z',
    re.IGNORECASE | re.DOTALL,
)
_TRAILING_DIVIDER_RE = re.compile(r'[\s]*[.…]{3,}\s*\Z')


def strip_trailing_boilerplate(text: str) -> str:
    """Removes a trailing related-article teaser line or decorative
    ellipsis/dot divider from otherwise-real extracted content. Does NOT
    touch a single trailing "…"/"..." at the end of a genuine sentence --
    only 3+ repeated dot/ellipsis characters (a divider), or an explicit
    "ALSO READ:"/"RELATED:" line, are stripped."""
    if not text:
        return text
    stripped = _TRAILING_TEASER_RE.sub("", text)
    stripped = _TRAILING_DIVIDER_RE.sub("", stripped)
    return stripped.rstrip()


# ── Discovery page-type classification ───────────────────────────────────────
# Used to order the discovery frontier (homepage -> category -> HTML sitemap
# -> archive -> pagination -> article) and to tag entries in the persistent
# Discovery Cache. URL/path heuristics only — no network access.
_PAGINATION_PATH_RE = re.compile(r'/page/\d+/?$', re.IGNORECASE)
_PAGINATION_QUERY_RE = re.compile(r'(?:^|[?&])(page|p|paged)=\d+', re.IGNORECASE)
_HTML_SITEMAP_PATH_RE = re.compile(r'sitemap', re.IGNORECASE)
_ARCHIVE_PATH_RE = re.compile(
    r'/archives?(?:/|$)|/\d{4}/\d{2}/?$|/\d{4}-\d{2}/?$|/\d{4}/?$',
    re.IGNORECASE
)
_RSS_FEED_PATH_RE = re.compile(r'/(feed|rss|atom)(?:/|\.xml|$)', re.IGNORECASE)
_DATE_IN_PATH_RE = re.compile(
    r'/\d{4}[-/]?\d{2}[-/]?\d{2}/|/\d{4}\d{2}/|t\d{8}_', re.IGNORECASE
)

# Priority rank used to order the BFS discovery frontier: lower runs first.
# homepage -> category -> HTML sitemap -> archive -> pagination -> anything
# else. Article URLs are never expanded, so they never enter this frontier.
PAGE_TYPE_PRIORITY = {
    "homepage": 0,
    "category": 1,
    "html_sitemap": 2,
    "archive": 3,
    "pagination": 4,
    "rss_feed": 4,
    "listing": 5,
    "article": 6,
}


def _looks_like_article_path(path_clean: str) -> bool:
    """Self-contained article-shape heuristic (path-only, no import cycle)."""
    if not path_clean:
        return False
    parts = path_clean.split('/')
    has_digits = any(c.isdigit() for c in parts[-1]) if parts else False
    has_date_in_path = bool(_DATE_IN_PATH_RE.search('/' + path_clean + '/'))
    ends_with_html = any(path_clean.endswith(ext) for ext in (".html", ".shtml", ".htm"))

    if has_date_in_path:
        return True
    if len(parts) <= 2 and not has_digits:
        return False
    if len(parts) >= 2 and (has_digits or ends_with_html):
        return True
    return False


def classify_page_type(url: str) -> str:
    """
    Classifies a discovery URL by structural type, used both to prioritize
    the live discovery frontier (homepage -> category -> HTML sitemap ->
    archive -> pagination -> article) and to tag entries written to the
    persistent Discovery Cache. Returns one of: "homepage", "pagination",
    "html_sitemap", "archive", "rss_feed", "category", "article".
    """
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return "listing"

    path = parsed.path.lower()
    path_clean = path.strip('/')

    if not path_clean:
        return "homepage"
    if _RSS_FEED_PATH_RE.search(path):
        return "rss_feed"
    if _PAGINATION_PATH_RE.search(path) or _PAGINATION_QUERY_RE.search(parsed.query or ""):
        return "pagination"
    if _HTML_SITEMAP_PATH_RE.search(path) and not path.endswith(".xml"):
        return "html_sitemap"
    if _ARCHIVE_PATH_RE.search(path):
        return "archive"
    if _looks_like_article_path(path_clean):
        return "article"
    return "category"


# ── Invalid discovery source classification ──────────────────────────────────
# A discovery/listing page that returns any of these must be marked invalid:
# never retried again in the same crawl, never expanded, and (via the
# persistent Discovery Cache) never reused again in future crawls once it
# has failed repeatedly or permanently (404/410).
_LOGIN_REQUIRED_RE = re.compile(
    r'login required|please log ?in|please sign ?in|you must (be logged in|sign in)|'
    r'members only|subscribers only|subscription required|sign in to continue|'
    r'log in to view|log in to continue',
    re.IGNORECASE
)
_ACCESS_DENIED_RE = re.compile(
    r'access denied|permission denied|you don.t have permission|request blocked',
    re.IGNORECASE
)
_CAPTCHA_RE = re.compile(
    r'captcha|recaptcha|hcaptcha|verifying you are human|are you a robot|'
    r'prove you are human',
    re.IGNORECASE
)
_CLOUDFLARE_RE = re.compile(
    r'cloudflare|cf-browser-verification|cf_chl_|__cf_chl|cdn-cgi/challenge-platform|'
    r'checking your browser|ddos protection by|attention required! \| cloudflare',
    re.IGNORECASE
)
_META_REFRESH_TEXT_RE = re.compile(r'meta-refresh', re.IGNORECASE)
_NOT_FOUND_RE = re.compile(r'\b404\b|not found', re.IGNORECASE)
_GONE_RE = re.compile(r'\b410\b|\bgone\b', re.IGNORECASE)

# Reasons that permanently retire a discovery source the moment they occur
# (no retry budget needed — the page structurally cannot recover).
PERMANENT_INVALID_REASONS = frozenset({"404", "410"})

# All reasons that mark a discovery page invalid for the CURRENT crawl.
INVALID_DISCOVERY_REASONS = frozenset({
    "404", "410", "meta_refresh_challenge", "cloudflare_challenge",
    "captcha", "login_required", "access_denied", "other_error",
})


def classify_invalid_discovery_reason(
    status_code: Optional[int] = None,
    error_text: str = "",
) -> Optional[str]:
    """
    Classifies a failed/blocked discovery-page fetch. Returns one of:
    "404", "410", "meta_refresh_challenge", "cloudflare_challenge",
    "captcha", "login_required", "access_denied", "other_error" — or None
    if nothing indicates the page should be treated as an invalid
    discovery source.

    status_code: HTTP status code of the response, if known.
    error_text: exception message and/or a short HTML/body sample to scan
        for challenge/login/access-denied/soft-404 markers.
    """
    if status_code == 404:
        return "404"
    if status_code == 410:
        return "410"

    text = error_text or ""
    text_lower = text.lower()

    if _META_REFRESH_TEXT_RE.search(text_lower):
        return "meta_refresh_challenge"
    if _CLOUDFLARE_RE.search(text):
        return "cloudflare_challenge"
    if _CAPTCHA_RE.search(text):
        return "captcha"
    if _LOGIN_REQUIRED_RE.search(text):
        return "login_required"
    if status_code == 403 or _ACCESS_DENIED_RE.search(text):
        return "access_denied"
    if _NOT_FOUND_RE.search(text):
        return "404"
    if _GONE_RE.search(text):
        return "410"
    if status_code is not None and status_code >= 400:
        return "other_error"
    if text:
        return "other_error"
    return None


def filter_candidate_urls(urls: List[str]) -> List[str]:
    """
    Removes search result pages and pagination pages from a candidate URL list.
    Returns only content-eligible URLs. Preserves order. Does not deduplicate.

    Args:
        urls: List of absolute URL strings (already deduplicated by caller).

    Returns:
        Filtered list with search/pagination/no-results pages removed.
    """
    filtered = []
    removed = []

    for url in urls:
        if is_search_result_page(url):
            removed.append(url)
        else:
            filtered.append(url)

    if removed:
        print(f"[URLClassifier] Removed {len(removed)} search/pagination URLs. "
              f"{len(filtered)} content URLs remain.")
        for u in removed:
            print(f"[URLClassifier]   x {u}")

    return filtered


# ── Chinese Sources / Region Classifier ───────────────────────────────────────────

_CHINESE_SOURCES_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config",
    "chinese_sources.json"
)

_URLS_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config",
    "urls.json"
)

_chinese_domains = set()
_chinese_tlds = set()
_chinese_sources_loaded = False

def load_chinese_sources(force: bool = False):
    """Loads/reloads Chinese source domains and TLDs from config files."""
    global _chinese_domains, _chinese_tlds, _chinese_sources_loaded
    if _chinese_sources_loaded and not force:
        return

    # 1. Load defaults or from config/chinese_sources.json
    if os.path.exists(_CHINESE_SOURCES_CONFIG_PATH):
        try:
            with open(_CHINESE_SOURCES_CONFIG_PATH, "r", encoding="utf-8") as f:
                config = json.load(f)
                _chinese_domains = {d.lower().strip() for d in config.get("domains", []) if d.strip()}
                _chinese_tlds = {t.lower().strip() for t in config.get("tlds", []) if t.strip()}
        except Exception as e:
            print(f"[url_classifier] Error loading chinese_sources.json: {e}")
    
    if not _chinese_domains:
        _chinese_domains = {
            "chinadaily.com.cn",
            "cgtn.com",
            "globaltimes.cn",
            "fmprc.gov.cn",
            "stats.gov.cn"
        }
    if not _chinese_tlds:
        _chinese_tlds = {".cn"}

    # 2. Dynamically scan config/urls.json for any PRC/China host (exclude non-PRC topic portals)
    _NON_CHINA_TOPIC_DOMAINS = {"chinafile.com", "chinadata.live", "orbitalradar.com", "spacelaunchschedule.com"}
    if os.path.exists(_URLS_CONFIG_PATH):
        try:
            with open(_URLS_CONFIG_PATH, "r", encoding="utf-8") as f:
                urls_data = json.load(f)
                for entry in urls_data.get("urls", []):
                    if entry.get("group") == "china" and entry.get("url"):
                        u_netloc = bare_domain(entry["url"])
                        if u_netloc and u_netloc not in _NON_CHINA_TOPIC_DOMAINS:
                            _chinese_domains.add(u_netloc)
        except Exception as e:
            print(f"[url_classifier] Error loading urls.json for Chinese domains: {e}")

    _chinese_sources_loaded = True


_VPN_REQUIRED_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config",
    "vpn_required_domains.json",
)


def load_vpn_required_entries() -> dict:
    """Loads Stage 4 isolated VPN/regional restriction domain entries keyed by bare domain."""
    out = {}
    if os.path.exists(_VPN_REQUIRED_CONFIG_PATH):
        try:
            with open(_VPN_REQUIRED_CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                for item in data.get("domains", []):
                    dom = bare_domain(item.get("domain") or item.get("url") or "")
                    if dom:
                        out[dom] = item
        except Exception as e:
            print(f"[url_classifier] Error loading vpn_required_domains.json: {e}")
    return out


def get_vpn_requirement_info(url_or_domain: str) -> Optional[dict]:
    dom = bare_domain(url_or_domain)
    if not dom:
        return None
    entries = load_vpn_required_entries()
    if dom in entries:
        return entries[dom]
    for k, v in entries.items():
        if dom.endswith("." + k):
            return v
    return None


def is_vpn_isolated_without_proxy(url: str) -> bool:
    """True if this site genuinely requires ExpressVPN/regional routing not available
    on the current non-VPN server (skip repeated retries when KS_DISABLE_VPN=true)."""
    info = get_vpn_requirement_info(url)
    if info is not None:
        return bool(info.get("skip_retries_without_vpn", True))
    return bool(is_chinese_url(url))


def is_chinese_url(url: str) -> bool:
    """
    Returns True if the URL is classified as Chinese based on:
    1. Suffix/match against domains in the config-driven list.
    2. Ends with a target TLD (e.g. '.cn').
    """
    if not url or not url.startswith("http"):
        return False
    
    load_chinese_sources()
    
    try:
        parsed = urllib.parse.urlparse(url)
        netloc = parsed.netloc.lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        
        # Direct check or subdomain check
        if netloc in _chinese_domains:
            return True
            
        for cd in _chinese_domains:
            if netloc.endswith("." + cd):
                return True
                
        # TLD check
        for tld in _chinese_tlds:
            if netloc.endswith(tld) or f"{tld}." in netloc or f"{tld}/" in url:
                if netloc == tld.lstrip('.') or netloc.endswith(tld):
                    return True
    except Exception:
        pass
    return False