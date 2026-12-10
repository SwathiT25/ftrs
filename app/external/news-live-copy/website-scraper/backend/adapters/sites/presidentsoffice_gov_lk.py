"""
backend/adapters/sites/presidentsoffice_gov_lk.py

Bespoke adapter for presidentsoffice.gov.lk (Sri Lanka Presidential
Secretariat).

Why not the generic "feed" adapter: the site's /news/ listing is a
client-rendered Next.js page (no server-rendered article links at all --
confirmed live, the HTML bails out to client-side rendering), so discovery
has to come from /sitemap.xml instead. That sitemap is real (768 dated
`/news/<slug>/` entries, lastmod back to Nov 2024) and each article page IS
server-rendered with real content -- but FeedAdapter (platforms/feed.py)
has no per-site cap on how many discovered URLs it fetches, and this
sitemap alone means ~768 full-page fetches with no keyword-based way to
shrink that (matching only happens after fetching). That is impractical to
verify (or even run in production) in one pass. This adapter instead reads
the sitemap directly, sorts by `<lastmod>` (newest first), and bounds the
walk to the MAX_ARTICLES_FETCHED most recent articles -- keyword mode
doesn't need the full multi-year archive walked in one run when the
sitemap itself carries a reliable recency signal to bound by instead.
"""
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional
from xml.etree import ElementTree

from backend.adapters.base import ArticleRecord, SiteAdapter
from backend.adapters.transport import TransportError, get_html

SITEMAP_URL = "https://www.presidentsoffice.gov.lk/sitemap.xml"
MAX_ARTICLES_FETCHED = 150
_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def _fetch_sitemap_xml() -> str:
    """Plain HTTP first; on a 403 (WAF blocks this domain's plain HTTP
    entirely, confirmed live -- CloakBrowser gets 200 on the exact same URL),
    fall back to cloakbrowser_service. Chrome's XML viewer wraps the raw XML
    it renders in `<div id="webkit-xml-viewer-source-xml">...<urlset>...
    </urlset>...</div>` rather than returning it verbatim, so extract just
    the <urlset>...</urlset> substring before handing it to ElementTree."""
    try:
        return get_html(SITEMAP_URL)
    except TransportError:
        from backend import cloakbrowser_client
        result = cloakbrowser_client.fetch(SITEMAP_URL, wait_seconds=6.0, include_html=True, max_links=0)
        if result.get("error") or result.get("challenged"):
            raise TransportError(f"CloakBrowser fallback failed for {SITEMAP_URL}")
        html = result.get("html") or ""
        start = html.find("<urlset")
        end = html.rfind("</urlset>")
        if start == -1 or end == -1:
            raise TransportError(f"CloakBrowser response for {SITEMAP_URL} has no <urlset> content")
        return html[start:end + len("</urlset>")]


def _fetch_sitemap_entries() -> List[Dict[str, Any]]:
    xml_text = _fetch_sitemap_xml()
    root = ElementTree.fromstring(xml_text)
    entries = []
    for url_el in root.findall("sm:url", _NS):
        loc_el = url_el.find("sm:loc", _NS)
        lastmod_el = url_el.find("sm:lastmod", _NS)
        if loc_el is None or not loc_el.text:
            continue
        loc = loc_el.text.strip()
        if "/news/" not in loc or loc.rstrip("/").endswith("/news"):
            continue
        lastmod = None
        if lastmod_el is not None and lastmod_el.text:
            try:
                lastmod = datetime.strptime(lastmod_el.text.strip()[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                lastmod = None
        entries.append({"url": loc, "lastmod": lastmod})
    entries.sort(key=lambda e: e["lastmod"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return entries


class PresidentsOfficeGovLkAdapter(SiteAdapter):
    name = "bespoke:presidentsoffice.gov.lk"

    def __init__(self):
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
        from backend.crawler import Crawler

        cursor = dict(cursor or {})
        self._cursor = cursor
        seen_urls = set(cursor.get("seen_urls", []))
        search_terms = [k.strip().lower() for k in (keywords or []) if k and k.strip()]

        try:
            entries = _fetch_sitemap_entries()
        except (TransportError, ElementTree.ParseError) as exc:
            print(f"[PresidentsOfficeGovLkAdapter] sitemap fetch/parse failed: {exc}")
            self._cursor = cursor
            return

        crawler = Crawler()
        newly_seen = list(seen_urls)
        fetched = 0

        for entry in entries:
            if fetched >= MAX_ARTICLES_FETCHED:
                break
            article_url = entry["url"]
            if article_url in seen_urls:
                continue
            lastmod = entry["lastmod"]

            if isinstance(lastmod, datetime):
                if since and lastmod < since:
                    if full_dump:
                        break
                    seen_urls.add(article_url)
                    newly_seen.append(article_url)
                    continue
                if until and lastmod > until:
                    seen_urls.add(article_url)
                    newly_seen.append(article_url)
                    continue

            seen_urls.add(article_url)
            newly_seen.append(article_url)

            try:
                try:
                    article_html = get_html(article_url)
                except TransportError:
                    # Same WAF that blocks the sitemap over plain HTTP blocks
                    # every article page on this domain too -- confirmed live.
                    from backend import cloakbrowser_client
                    result = cloakbrowser_client.fetch(article_url, wait_seconds=6.0, include_html=True, max_links=0)
                    if result.get("error") or result.get("challenged") or not result.get("html"):
                        raise
                    article_html = result["html"]
                analysis = crawler.analyze_page(html_content=article_html, url=article_url, keyword="")
                fetched += 1
            except Exception as exc:
                print(f"[PresidentsOfficeGovLkAdapter] article fetch/analyze failed for {article_url}: {exc}")
                continue

            title = analysis.get("title") or "Untitled"
            body_text = analysis.get("full_content") or ""
            pub_date = analysis.get("raw_pub_date") if isinstance(analysis.get("raw_pub_date"), datetime) else lastmod

            haystack = f"{title}\n{body_text}".lower()
            matched_keywords = [k for k in search_terms if k in haystack]
            if not full_dump and search_terms and not matched_keywords:
                continue

            yield ArticleRecord(
                url=article_url,
                title=title,
                full_content=body_text,
                description=analysis.get("description") or "",
                author=analysis.get("author") or "Presidential Secretariat",
                language=analysis.get("language"),
                image_url=analysis.get("image_url"),
                published_date=pub_date,
                matched_keywords=matched_keywords,
                raw=None,
            )

        cursor["seen_urls"] = newly_seen[-20000:]
        self._cursor = cursor

    def get_cursor(self) -> Dict[str, Any]:
        return self._cursor
