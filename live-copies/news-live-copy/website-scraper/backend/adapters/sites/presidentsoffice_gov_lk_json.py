"""
backend/adapters/sites/presidentsoffice_gov_lk_json.py

Bespoke adapter for presidentsoffice.gov.lk's real content source.

The site's /news/ page is a pure client-side-rendered Next.js app: its
"View More" article cards are onClick-only <button> elements with no href
and no slug anywhere in the static HTML or any bundled JS string literal --
there is nothing to scrape from the rendered page itself. Found the real
data source by capturing network responses during a CloakBrowser page load
(see cloakbrowser_service/server.py's capture_api_responses option, added
for exactly this): the page's own JS fetches a plain static JSON API,
unrelated to the old (and genuinely stale) sitemap.xml this domain was
previously scored against:

    https://static.presidentsoffice.gov.lk/json/news/meta.json
        -> {"totalCount": 958, "totalPages": 48, "pageSize": 20}
    https://static.presidentsoffice.gov.lk/json/news/page-{n}.json
        -> list of 20 items, newest first, each with englishTitle,
           englishDescription (the FULL article body, not a teaser --
           confirmed by direct inspection), englishSlug, and date.

Plain `requests` gets a Cloudflare Managed Challenge on this API host
(static.presidentsoffice.gov.lk); curl_cffi's Chrome TLS impersonation
(already the default in backend/adapters/transport.py) gets a clean 200,
so this adapter needs no special transport handling -- get_json() already
does the right thing.
"""
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional

from backend.adapters.base import ArticleRecord, SiteAdapter
from backend.adapters.transport import TransportError, get_json

ORIGIN = "https://static.presidentsoffice.gov.lk/json/news"
ARTICLE_URL_TEMPLATE = "https://presidentsoffice.gov.lk/news/?slug={slug}"
MAX_PAGES_SAFETY = 60  # totalPages was 48 at write time; a little headroom


def _parse_date(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


class PresidentsOfficeGovLkJsonAdapter(SiteAdapter):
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
        self._cursor = dict(cursor or {})
        search_terms = [k.strip().lower() for k in (keywords or []) if k and k.strip()]

        if since is not None and since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        if until is not None and until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)

        try:
            meta, _ = get_json(f"{ORIGIN}/meta.json")
            total_pages = min(int(meta.get("totalPages", 1)), MAX_PAGES_SAFETY)
        except (TransportError, ValueError, TypeError) as exc:
            print(f"[PresidentsOfficeGovLkJsonAdapter] meta.json fetch failed: {exc}")
            return

        for page_num in range(total_pages):
            try:
                items, _ = get_json(f"{ORIGIN}/page-{page_num}.json")
            except TransportError as exc:
                print(f"[PresidentsOfficeGovLkJsonAdapter] page-{page_num}.json fetch failed: {exc}")
                continue
            if not isinstance(items, list) or not items:
                break

            stop_paging = False
            for item in items:
                pub_date = _parse_date(item.get("date")) or _parse_date(item.get("createdAt"))
                if pub_date is not None:
                    # Pages are newest-first -- once we're below the window,
                    # every later page is older still.
                    if since is not None and pub_date < since:
                        stop_paging = True
                        break
                    if until is not None and pub_date > until:
                        continue

                title = item.get("englishTitle") or "Untitled"
                body = item.get("englishDescription") or ""
                slug = item.get("englishSlug")
                if not slug:
                    continue

                matched_keywords = []
                if search_terms:
                    haystack = f"{title} {body}".lower()
                    matched_keywords = [t for t in search_terms if t in haystack]
                    if not matched_keywords:
                        continue

                yield ArticleRecord(
                    url=ARTICLE_URL_TEMPLATE.format(slug=slug),
                    title=title[:200],
                    full_content=body,
                    description=body[:500],
                    author="President's Media Division",
                    language="en",
                    image_url=item.get("englishImage") or item.get("commonImage"),
                    published_date=pub_date,
                    matched_keywords=matched_keywords,
                    raw=None,
                )

            if stop_paging:
                break

    def get_cursor(self) -> Dict[str, Any]:
        return self._cursor
