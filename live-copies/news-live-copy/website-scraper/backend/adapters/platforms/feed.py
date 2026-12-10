"""
backend/adapters/platforms/feed.py

Adapter for sites with an RSS/Atom feed or XML sitemap but no queryable
JSON API (Tier A3 in plan.md: chinadaily.com.cn, cgtn.com, rfa.org/burmese,
burmese.voanews.com, bnionline.net, and others).

Unlike wordpress.py/quintype.py, a feed/sitemap only gives article *URLs*
(plus sometimes a lastmod/pubDate hint) -- there's no API body to read the
title/content/date from. So this adapter's job is genuinely two steps:
  1. discovery -- reuse backend/sitemap_discovery.py's discover_from_feeds()
     / discover_from_sitemap(), which already do cutoff-date filtering and
     early-stop-on-empty-source handling; no need to reinvent that.
  2. extraction -- fetch each article via transport.get_html() (curl_cffi,
     so this also benefits from the TLS-impersonation fix) and reuse
     Crawler.analyze_page() for parsing, since it already does trafilatura
     body extraction, JSON-LD/meta date detection, simhash, and image
     extraction correctly -- no reason to duplicate that logic here.

Client-side keyword filtering, because feeds/sitemaps have no server-side
search: every discovered URL is fetched and extracted, then kept only if
it matches a keyword (keyword mode) or always kept + tagged (full_dump mode).
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlparse

from backend.adapters.base import ArticleRecord, SiteAdapter
from backend.adapters.transport import TransportError, get_html

MAX_ARTICLES_SAFETY = 20000  # runaway-loop backstop, not a product cap

# Bounds how many articles a full-dump (no-keyword) run will actually fetch
# and extract. Discovery-time cutoff_date filtering already narrows
# candidate_urls to the recency window, but a genuinely high-volume daily
# (confirmed live: thedailystar.net publishes ~100+ articles/day, so even a
# 90-day window's post-cutoff candidate list runs into the thousands) can
# still exceed any reasonable per-run time budget. Same idea as the
# MAX_ARTICLES_FETCHED caps already used by the bespoke adapters
# (presidentsoffice_gov_lk.py, ndri_org_np.py). Deliberately NOT applied in
# keyword mode (full_dump=False) -- CLAUDE.md's "no caps for keyword runs"
# decision stands; this only bounds the no-keyword config-scrape case.
_FEED_FULL_DUMP_MAX_ARTICLES = int(os.environ.get("KS_FEED_FULL_DUMP_MAX_ARTICLES", "500"))

# Fetch+extract concurrency for the per-article loop below. Previously this
# ran strictly one URL at a time (a plain `for url in candidate_urls` loop
# calling get_html()+analyze_page() synchronously), which is the real
# bottleneck on any feed-tier domain with more than a handful of in-window
# candidates -- confirmed live on thedailystar.net: a same-day-updated
# sitemap with thousands of in-window URLs still produced only ~2 articles
# per verification run because the process ran out of its time budget after
# fetching a couple dozen pages one by one. Bounded well below the
# discovery-phase pools elsewhere in the codebase (8-16) since this pool
# also does the (heavier) trafilatura extraction pass per URL, not just a
# lightweight listing-page fetch.
_FEED_FETCH_WORKERS = int(os.environ.get("KS_FEED_FETCH_WORKERS", "8"))


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


class FeedAdapter(SiteAdapter):
    name = "feed"

    def __init__(
        self,
        feed_urls: Optional[List[str]] = None,
        fetch_workers: Optional[int] = None,
        request_delay_seconds: Optional[float] = None,
    ):
        # Optional per-site throttle (set in config/urls.json as `fetch_workers` /
        # `request_delay_seconds`) for sites that answer HTTP 429 to the default
        # 8-parallel article fetch (confirmed live on worldsikh.org, 2026-11-30).
        # Unset => unchanged behaviour (KS_FEED_FETCH_WORKERS workers, no pacing).
        self.fetch_workers = int(fetch_workers) if fetch_workers else None
        self.request_delay_seconds = float(request_delay_seconds) if request_delay_seconds else 0.0
        # Explicit feed URL(s) -- required for a site where the seed URL is a
        # language/section subpath (e.g. rfa.org/burmese, bbc.com/burmese)
        # rather than the whole domain: auto-discovery via
        # discover_from_feeds() operates on the domain root and would miss
        # (or wrongly widen to) the section-specific feed. When unset, falls
        # back to auto-discovery against the seed URL's origin.
        self.feed_urls = feed_urls or []
        self._cursor: Dict[str, Any] = {}

    def collect(
        self,
        seed_url: str,
        keywords: List[str],
        since: Optional[datetime],
        until: Optional[datetime],
        full_dump: bool,
        cursor: Optional[Dict[str, Any]],
    ) -> Iterator[ArticleRecord]:
        from backend.sitemap_discovery import discover_from_feeds, discover_from_sitemap
        from backend.crawler import Crawler
        from backend.url_classifier import bare_domain

        cursor = dict(cursor or {})
        self._cursor = cursor
        domain = bare_domain(seed_url)
        origin = _origin(seed_url)

        already_done = set(cursor.get("done_urls", []))

        candidate_urls: List[str] = []
        # Populated by discover_from_feeds() with each URL's feed-supplied
        # pubDate/updated date -- preferred below over analyze_page()'s
        # page-HTML-derived date, which falls back to an unrelated sentinel
        # date on sites whose article pages carry no machine-readable date
        # (confirmed live on afd.gov.bd, a Drupal feed: real articles were
        # always rejected by the 90-day cutoff because of this).
        feed_entry_dates: Dict[str, datetime] = {}
        feed_entry_contents: Dict[str, Dict[str, str]] = {}

        def _call_discover_feeds(target_url: str, allowed_dom: str):
            try:
                return discover_from_feeds(
                    target_url,
                    max_urls=None,
                    cutoff_date=since,
                    allowed_domain=allowed_dom,
                    entry_dates=feed_entry_dates,
                    entry_contents=feed_entry_contents,
                )
            except TypeError:
                return discover_from_feeds(
                    target_url,
                    max_urls=None,
                    cutoff_date=since,
                    allowed_domain=allowed_dom,
                    entry_dates=feed_entry_dates,
                )

        if self.feed_urls:
            # discover_from_feeds() tries `base_url` itself as a feed
            # candidate before falling back to guessed paths, so an exact
            # feed URL works directly here -- no separate "just parse this
            # one feed" helper needed.
            for feed_url in self.feed_urls:
                try:
                    feed_dom = bare_domain(feed_url) or domain
                    candidate_urls.extend(_call_discover_feeds(feed_url, feed_dom))
                except Exception as exc:
                    print(f"[FeedAdapter] {domain}: discover_from_feeds({feed_url}) failed: {exc}")
            # When explicit curated feed_urls already yielded candidate articles,
            # skip scanning the root domain sitemap.xml so multi-tenant/large platforms
            # (e.g. OJS portals) don't spend hundreds of seconds walking unrelated sitemaps.
            if not candidate_urls:
                from backend.site_policy import get_site_policy
                _origin_blocked = (get_site_policy(seed_url).get("access_status") or "").upper() in ("BLOCKED", "DEAD")
                if not _origin_blocked:
                    try:
                        candidate_urls.extend(discover_from_sitemap(origin, max_urls=None, cutoff_date=since, allowed_domain=domain))
                    except Exception as exc:
                        print(f"[FeedAdapter] {domain}: discover_from_sitemap({origin}) failed: {exc}")
        else:
            try:
                candidate_urls.extend(_call_discover_feeds(origin, domain))
            except Exception as exc:
                print(f"[FeedAdapter] {domain}: discover_from_feeds({origin}) failed: {exc}")
            try:
                candidate_urls.extend(discover_from_sitemap(origin, max_urls=None, cutoff_date=since, allowed_domain=domain))
            except Exception as exc:
                print(f"[FeedAdapter] {domain}: discover_from_sitemap({origin}) failed: {exc}")

        candidate_urls = list(dict.fromkeys(candidate_urls))[:MAX_ARTICLES_SAFETY]
        search_terms = [k.strip().lower() for k in (keywords or []) if k and k.strip()]

        to_fetch = [u for u in candidate_urls if u not in already_done]
        if full_dump:
            to_fetch = to_fetch[:_FEED_FULL_DUMP_MAX_ARTICLES]

        newly_done = list(already_done)

        _pace_lock = threading.Lock()
        _next_request_at = [0.0]

        def _pace():
            # Spaces article requests at least request_delay_seconds apart, across all workers.
            if self.request_delay_seconds <= 0:
                return
            with _pace_lock:
                wait = _next_request_at[0] - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                _next_request_at[0] = time.monotonic() + self.request_delay_seconds

        def _fetch_and_analyze(url: str):
            # Each worker gets its own Crawler -- never sharing across concurrent threads.
            local_crawler = Crawler()
            try:
                _pace()
                html_content = get_html(url)
                analysis = local_crawler.analyze_page(html_content=html_content, url=url, keyword="")
                if len((analysis.get("full_content") or "").strip()) >= 60:
                    return analysis
            except Exception as fetch_exc:
                rss_meta = feed_entry_contents.get(url)
                if rss_meta and len((rss_meta.get("body") or "").strip()) >= 60:
                    return {
                        "title": rss_meta.get("title") or "Untitled",
                        "full_content": rss_meta.get("body") or "",
                        "description": rss_meta.get("description") or "",
                        "author": rss_meta.get("author") or "Unknown",
                        "language": None,
                        "image_url": None,
                        "raw_pub_date": feed_entry_dates.get(url),
                    }
                raise fetch_exc
            rss_meta = feed_entry_contents.get(url)
            if rss_meta and len((rss_meta.get("body") or "").strip()) >= 60:
                return {
                    "title": rss_meta.get("title") or analysis.get("title") or "Untitled",
                    "full_content": rss_meta.get("body") or "",
                    "description": rss_meta.get("description") or analysis.get("description") or "",
                    "author": rss_meta.get("author") or analysis.get("author") or "Unknown",
                    "language": analysis.get("language"),
                    "image_url": analysis.get("image_url"),
                    "raw_pub_date": feed_entry_dates.get(url) or analysis.get("raw_pub_date"),
                }
            return analysis

        pool = ThreadPoolExecutor(max_workers=min(self.fetch_workers or _FEED_FETCH_WORKERS, len(to_fetch) or 1))
        future_to_url = {pool.submit(_fetch_and_analyze, url): url for url in to_fetch}
        try:
            for future in as_completed(future_to_url):
                url = future_to_url[future]
                try:
                    analysis = future.result()
                except Exception as exc:
                    print(f"[FeedAdapter] {domain}: fetch/analyze failed for {url}: {exc}")
                    newly_done.append(url)
                    continue

                # Prefer the feed's own pubDate/updated date over analyze_page()'s
                # page-HTML-derived one -- the feed entry is direct, structured,
                # site-provided metadata, whereas the page-level extractor is a
                # best-effort heuristic (meta tags/JSON-LD/visible date elements)
                # that some sites (Drupal government feeds) don't expose at all.
                pub_date = feed_entry_dates.get(url) or analysis.get("raw_pub_date")
                if isinstance(pub_date, datetime):
                    if since and pub_date < since and full_dump:
                        newly_done.append(url)
                        continue
                    if until and pub_date > until:
                        newly_done.append(url)
                        continue

                title = analysis.get("title") or "Untitled"
                body_text = analysis.get("full_content") or ""
                haystack = f"{title}\n{body_text}".lower()
                matched_keywords = [k for k in search_terms if k in haystack]

                newly_done.append(url)
                if not full_dump and search_terms and not matched_keywords:
                    continue  # no server-side search on this tier -- filter client-side

                yield ArticleRecord(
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
        finally:
            cursor["done_urls"] = newly_done[-MAX_ARTICLES_SAFETY:]
            self._cursor = cursor
            pool.shutdown(wait=False, cancel_futures=True)

    def get_cursor(self) -> Dict[str, Any]:
        return self._cursor
