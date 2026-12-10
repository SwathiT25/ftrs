"""
backend/adapters/platforms/declarative.py

Adapter for sites with no API (Tier B in plan.md) but a stable, parseable
listing + article HTML structure. Driven entirely by a JSON "spec" object
(see backend/adapters/README.md for the schema) so most Tier B sites need
zero Python -- just a spec entry in config/site_adapters/<group>.json.

Spec shape:
{
  "listing_url_template": "https://example.com/news?page={page}",  # or a list of
                                          # templates, for sites that split news
                                          # across parallel sections each with
                                          # its own pagination (e.g. /news/politics,
                                          # /news/world) -- each walked independently
  "page_start": 1,
  "article_link_selector": "a.entry-title",
  "article_link_attr": "href",           # optional, default "href"
  "title_selector": "h1",
  "content_selector": "div.article-body",
  "date_selector": "time[datetime]",     # optional
  "date_attr": "datetime",               # optional, default "datetime"; falls
                                          # back to JSON-LD/meta via analyze_page
  "max_pages": null,                     # optional int; null = walk until empty/duplicate
  "page_step": 1,                        # optional; increment added to {page} each loop --
                                          # set to the page SIZE for offset-style pagination
                                          # (e.g. "?limit=100&start={page}" needs page_step=100,
                                          # not the default 1-per-page-number increment)
  "listing_newest_first": true,          # optional; set false if the listing
                                          # isn't chronological, so a no-keyword
                                          # full scrape doesn't stop early
  "native_search": false,                # optional; try the site's own search
                                          # box for each keyword before walking
                                          # paginated listing pages
  "sitemap_fallback": false,             # optional; additively merge in
                                          # sitemap.xml/RSS discovery alongside
                                          # the listing walk
  "always_walk_listing": false           # optional; keep walking the listing
                                          # pages even when native_search found
                                          # results (default: skip the walk)
}

Only `listing_url_template` and `article_link_selector` are required.
Missing title/content/date selectors fall back to Crawler.analyze_page()'s
generic extraction (trafilatura + JSON-LD + meta tags), same as feed.py.
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from backend.adapters.base import ArticleRecord, SiteAdapter
from backend.adapters.transport import TransportError, get_html

MAX_PAGES_SAFETY = 2000
MAX_CONSECUTIVE_EMPTY = 3
# A single out-of-window ("STOP") item no longer aborts the whole domain's
# walk on its own -- some sites' listing pages mix a few genuinely-fresh
# items with an older non-chronological "most read"/archive block right
# after them (confirmed live on elevenmyanmar.com: items 1-3 were
# same-day, item 4 was a 2019 archive pick). Only stop once this many
# consecutive items in a row are out-of-window, resetting the counter the
# moment an in-window item is seen. `listing_newest_first` still gates
# whether this early-stop logic applies at all -- this only changes how
# tolerant the logic is once it's enabled.
MAX_CONSECUTIVE_STALE = 3


_MONTH_NUMBERS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}


def _url_date(url: str, spec: Dict[str, Any]) -> Optional[datetime]:
    """OPT-IN: publication date encoded in the article URL (midnight UTC), or None.

    Only active when the spec sets `url_date_regex` with three groups
    (year, month name-or-number, day), e.g. "/(\\d{4})/([A-Za-z]+|\\d{1,2})/(\\d{1,2})/"
    for URLs like /article/2026/november/30/Some-Title. Lets the listing walk skip
    articles whose whole day is before `since` WITHOUT fetching them (each fetch can
    cost ~9 s on browser-routed sites). Sites without the key are unaffected.
    """
    rx = spec.get("url_date_regex")
    if not rx:
        return None
    try:
        m = re.search(rx, url)
        if not m:
            return None
        y, mo, d = m.group(1), m.group(2), m.group(3)
        month = int(mo) if mo.isdigit() else _MONTH_NUMBERS.get(mo.lower())
        if not month:
            return None
        return datetime(int(y), month, int(d), tzinfo=timezone.utc)
    except Exception:
        return None


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


class DeclarativeAdapter(SiteAdapter):
    name = "declarative"

    def __init__(self, spec: Dict[str, Any]):
        self.spec = spec
        self._cursor: Dict[str, Any] = {}

    def _extract(self, url: str, crawler, since, until, full_dump, search_terms) -> Optional[ArticleRecord]:
        """Fetch + extract one article URL per the spec's selectors, applying
        the same date/keyword gates as the main listing walk. Returns None
        (never raises) if the fetch fails or the article is filtered out."""
        spec = self.spec
        if url.startswith("http://island.lk"):
            url = url.replace("http://island.lk", "https://island.lk", 1)
        try:
            article_html = get_html(url)
        except TransportError as exc:
            print(f"[DeclarativeAdapter] article fetch failed for {url}: {exc}")
            return None

        article_soup = BeautifulSoup(article_html, "html.parser")
        analysis = crawler.analyze_page(html_content=article_html, url=url, keyword="")

        title = analysis.get("title") or "Untitled"
        if spec.get("title_selector"):
            node = article_soup.select_one(spec["title_selector"])
            if node and node.get_text(strip=True):
                title = node.get_text(strip=True)

        body_text = analysis.get("full_content") or ""
        if spec.get("content_selector"):
            node = article_soup.select_one(spec["content_selector"])
            if node:
                text = node.get_text(separator=" ", strip=True)
                if text and len(text) > 100:
                    body_text = text

        from backend.crawler import Crawler
        pub_date = analysis.get("raw_pub_date")
        if spec.get("date_selector"):
            node = article_soup.select_one(spec["date_selector"])
            if node:
                raw_val = node.get(spec.get("date_attr", "datetime")) or node.get_text(strip=True)
                parsed = Crawler._parse_iso_date(raw_val) if raw_val else None
                if not parsed and raw_val:
                    # Human-readable date fallback: e.g. "September 21 , 2026" or "21 September 2026"
                    import re as _re
                    _MONTHS = {
                        "january": 1, "february": 2, "march": 3, "april": 4,
                        "may": 5, "june": 6, "july": 7, "august": 8,
                        "september": 9, "october": 10, "november": 11, "december": 12,
                        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7,
                        "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
                    }
                    _m = _re.search(
                        r"([A-Za-z]+)\s+([\d]{1,2})\s*[,]?\s*([\d]{4})", raw_val
                    ) or _re.search(
                        r"([\d]{1,2})\s+([A-Za-z]+)\s+([\d]{4})", raw_val
                    )
                    if _m:
                        g = _m.groups()
                        if g[0].isdigit():
                            # DD Mon YYYY
                            day, mon_str, year = int(g[0]), g[1].lower(), int(g[2])
                        else:
                            # Mon DD YYYY
                            mon_str, day, year = g[0].lower(), int(g[1]), int(g[2])
                        mon = _MONTHS.get(mon_str)
                        if mon:
                            try:
                                from datetime import timezone as _tz
                                parsed = datetime(year, mon, day, tzinfo=_tz.utc)
                            except Exception:
                                pass
                    if not parsed:
                        # DD-MM-YYYY or DD/MM/YYYY fallback (e.g. "Updated: 28-07-2026, 00:01")
                        _md = _re.search(r"(\d{1,2})[-/](\d{1,2})[-/](\d{4})", raw_val)
                        if _md:
                            try:
                                from datetime import timezone as _tz
                                d_val, m_val, y_val = int(_md.group(1)), int(_md.group(2)), int(_md.group(3))
                                if 1 <= m_val <= 12 and 1 <= d_val <= 31:
                                    parsed = datetime(y_val, m_val, d_val, tzinfo=_tz.utc)
                            except Exception:
                                pass
                if parsed:
                    pub_date = parsed

        if not pub_date and url:
            import re
            # Numeric YYYY/MM/DD in URL
            m = re.search(r"[/_-](\d{4})[/_-](\d{2})[/_-](\d{2})[/_-]?", url)
            if m:
                try:
                    from datetime import timezone
                    pub_date = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
                except Exception:
                    pass
            # Spelled-out month in URL: /2026/september/21/ (e.g. vifindia.org)
            if not pub_date:
                _MONTH_URL = {
                    "january": 1, "february": 2, "march": 3, "april": 4,
                    "may": 5, "june": 6, "july": 7, "august": 8,
                    "september": 9, "october": 10, "november": 11, "december": 12,
                }
                mu = re.search(r"/(\d{4})/([a-zA-Z]+)/(\d{1,2})(?:/|$)", url)
                if mu:
                    mon_name = mu.group(2).lower()
                    mon_num = _MONTH_URL.get(mon_name)
                    if mon_num:
                        try:
                            from datetime import timezone
                            pub_date = datetime(int(mu.group(1)), mon_num, int(mu.group(3)), tzinfo=timezone.utc)
                        except Exception:
                            pass

        if isinstance(pub_date, datetime):
            if since and pub_date < since:
                return "STOP" if full_dump and spec.get("listing_newest_first", True) else None
            if until and pub_date > until:
                return None

        haystack = f"{title}\n{body_text}".lower()
        matched_keywords = [k for k in search_terms if k in haystack]
        if not full_dump and search_terms and not matched_keywords:
            return None

        return ArticleRecord(
            url=url,
            title=title,
            full_content=body_text,
            description=analysis.get("description") or "",
            author=analysis.get("author") or "Unknown",
            language=analysis.get("language"),
            image_url=analysis.get("image_url"),
            published_date=pub_date if isinstance(pub_date, datetime) else None,
            matched_keywords=matched_keywords,
            raw=None,
        )

    def _discover_supplementary(self, seed_url: str, keywords: List[str], since, full_dump) -> List[str]:
        """Opt-in, spec-driven extra discovery sources, additive to the
        listing walk. Every source is wrapped in its own try/except -- a
        dead sitemap or a false-positive search form must degrade to the
        plain listing walk, never fail the domain."""
        spec = self.spec
        extra_urls: List[str] = []

        if spec.get("native_search") and keywords and not full_dump:
            try:
                from backend.crawler import Crawler
                from backend.site_search_detector import SiteSearchDetector
                detector = SiteSearchDetector(Crawler())
                for kw in keywords:
                    if not kw or not kw.strip():
                        continue
                    found = detector.discover(url=seed_url, keyword=kw, cutoff_date=since)
                    if found is None:
                        found = detector.discover_dynamic(url=seed_url, keyword=kw, cutoff_date=since)
                    if found:
                        extra_urls.extend(found)
            except Exception as exc:
                print(f"[DeclarativeAdapter] native_search discovery failed for {seed_url}: {exc}")

        if spec.get("sitemap_fallback"):
            try:
                from backend.sitemap_discovery import discover_from_feeds, discover_from_sitemap
                from backend.url_classifier import bare_domain
                domain = bare_domain(seed_url)
                origin = _origin(seed_url)
                extra_urls.extend(discover_from_sitemap(origin, max_urls=None, cutoff_date=since, allowed_domain=domain) or [])
                extra_urls.extend(discover_from_feeds(origin, max_urls=None, cutoff_date=since, allowed_domain=domain) or [])
            except Exception as exc:
                print(f"[DeclarativeAdapter] sitemap_fallback discovery failed for {seed_url}: {exc}")

        return list(dict.fromkeys(extra_urls))

    def collect(
        self,
        seed_url: str,
        keywords: List[str],
        since: Optional[datetime],
        until: Optional[datetime],
        full_dump: bool,
        cursor: Optional[Dict[str, Any]],
    ) -> Iterator[ArticleRecord]:
        from backend.crawler import Crawler

        spec = self.spec
        cursor = dict(cursor or {})
        self._cursor = cursor

        page_step = spec.get("page_step", 1)
        seen_urls = set(cursor.get("seen_urls", []))
        max_pages = spec.get("max_pages") or MAX_PAGES_SAFETY
        search_terms = [k.strip().lower() for k in (keywords or []) if k and k.strip()]

        # A site can split "news" across several parallel sections (e.g.
        # sangar.info: /news/n general, /news/r resistance, /news/t Taliban --
        # each its own listing with its own pagination). Support either a
        # single template (str, original behavior/cursor key) or a list of
        # templates, each walked independently with its own page cursor so
        # one section's pagination doesn't perturb another's.
        raw_templates = spec["listing_url_template"]
        multi = isinstance(raw_templates, list)
        templates = raw_templates if multi else [raw_templates]

        crawler = Crawler()

        supplementary_urls = [
            u for u in self._discover_supplementary(seed_url, keywords, since, full_dump)
            if u not in seen_urls
        ]
        yielded_from_supplementary = 0
        consecutive_stale_supplementary = 0
        for url in supplementary_urls:
            seen_urls.add(url)
            record = self._extract(url, crawler, since, until, full_dump, search_terms)
            if record == "STOP":
                consecutive_stale_supplementary += 1
                if consecutive_stale_supplementary >= MAX_CONSECUTIVE_STALE:
                    break
                continue
            consecutive_stale_supplementary = 0
            if record:
                yield record
                yielded_from_supplementary += 1

        # Only skip the (usually more reliable, selector-driven) listing walk
        # when the supplementary sitemap/native-search sources actually
        # produced real, in-window articles -- not merely candidate URLs.
        # Live-caught on hornbilltv.com: sitemap_fallback found exactly one
        # URL, a years-old article outside the recency window that got
        # filtered out entirely, which under the old bool(supplementary_urls)
        # check still suppressed the listing walk -- even though that walk
        # finds 40+ genuinely fresh articles on the homepage every run.
        skip_listing_walk = yielded_from_supplementary > 0 and not spec.get("always_walk_listing", False)

        next_pages = {}
        for idx, template in enumerate(templates):
            cursor_key = f"next_page_{idx}" if multi else "next_page"
            page = cursor.get(cursor_key, spec.get("page_start", 1))
            pages_done = 0
            consecutive_empty = 0
            consecutive_stale = 0
            stop = False

            while not skip_listing_walk and pages_done < max_pages and consecutive_empty < MAX_CONSECUTIVE_EMPTY and not stop:
                listing_url = template.format(page=page)
                try:
                    listing_html = get_html(listing_url)
                except TransportError as exc:
                    print(f"[DeclarativeAdapter] listing fetch failed for {listing_url}: {exc}")
                    consecutive_empty += 1
                    page += page_step
                    pages_done += 1
                    continue

                soup = BeautifulSoup(listing_html, "html.parser")
                links = soup.select(spec["article_link_selector"])
                attr = spec.get("article_link_attr", "href")
                base_url = spec.get("base_url") or listing_url
                article_urls = []
                for tag in links:
                    href = tag.get(attr)
                    if href:
                        article_urls.append(urljoin(base_url, href))
                article_urls = list(dict.fromkeys(article_urls))
                new_urls = [u for u in article_urls if u not in seen_urls]

                if not new_urls:
                    consecutive_empty += 1
                    page += page_step
                    pages_done += 1
                    continue
                consecutive_empty = 0

                for url in new_urls:
                    seen_urls.add(url)
                    # Opt-in (spec "url_date_regex"): skip articles whose whole URL day is
                    # before `since` without fetching them; counts toward the stale streak
                    # exactly like an out-of-window article would.
                    if since and spec.get("listing_newest_first"):
                        _ud = _url_date(url, spec)
                        _since_utc = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
                        if _ud is not None and (_ud + timedelta(days=1)) <= _since_utc:
                            consecutive_stale += 1
                            if consecutive_stale >= MAX_CONSECUTIVE_STALE:
                                stop = True
                                break
                            continue
                    record = self._extract(url, crawler, since, until, full_dump, search_terms)
                    if record == "STOP":
                        consecutive_stale += 1
                        if consecutive_stale >= MAX_CONSECUTIVE_STALE:
                            stop = True
                            break
                        continue
                    consecutive_stale = 0
                    if record:
                        yield record

                page += page_step
                pages_done += 1

            next_pages[cursor_key] = page

        cursor.update(next_pages)
        cursor["seen_urls"] = list(seen_urls)[-50000:]
        self._cursor = cursor

    def get_cursor(self) -> Dict[str, Any]:
        return self._cursor
