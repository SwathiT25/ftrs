"""
backend/adapters/platforms/wordpress.py

Adapter for the WordPress REST API (/wp-json/wp/v2/posts). Confirmed live
during planning against 18+ sites in config/urls.json (see plan.md Tier A1),
including eurasiareview.com -- notable because that site's normal HTML path
is Cloudflare-blocked, yet its REST API answers plain GET requests fine and
returned 1,105 keyword matches across 12 pages for a single test keyword.

Discovery AND extraction happen in one JSON call per page:
  - `search=<term>` does server-side keyword filtering
  - `after=`/`before=` do server-side ISO-8601 date filtering
  - `per_page=100` + the `X-WP-TotalPages` response header give exact,
    cheap pagination (no guessing, no "keep clicking next" heuristics)
  - `content.rendered` is the full article HTML/text, so no separate
    article-page fetch is needed at all.

No cap: with no `search` term (full_dump / keyword-free mode) or with a
`search` term, we always page through to `X-WP-TotalPages` -- see
plan.md's "no caps for keyword runs" decision.
"""
import re
from datetime import datetime, timezone
from html import unescape
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlparse

from backend.adapters.base import ArticleRecord, SiteAdapter
from backend.adapters.transport import TransportError, get_json

PER_PAGE = 100
MAX_PAGES_SAFETY = 500  # ~50k articles per term; a real runaway-loop backstop, not a product cap


def _strip_html(html: str) -> str:
    if not html:
        return ""
    text = re.sub(r"<[^>]+>", " ", html)
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


def _parse_wp_date(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        return datetime.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class WordPressAdapter(SiteAdapter):
    name = "wordpress"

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
        origin = _origin(seed_url)
        endpoint = f"{origin}/wp-json/wp/v2/posts"
        cursor = dict(cursor or {})
        self._cursor = cursor

        search_terms = [k.strip() for k in (keywords or []) if k and k.strip()]
        # The WP REST `search` param is a single string, not an OR-of-terms.
        # Keyword mode: one paginated query per term (results across terms
        # are deduplicated downstream by content_hash). full_dump mode runs
        # a single unfiltered query and tags matches client-side instead.
        term_list = [None] if full_dump or not search_terms else search_terms

        for term in term_list:
            cursor_key = term or "__all__"
            page = cursor.get(cursor_key, {}).get("next_page", 1)
            if cursor.get(cursor_key, {}).get("done"):
                continue

            while page <= MAX_PAGES_SAFETY:
                params = {"per_page": PER_PAGE, "page": page, "orderby": "date", "order": "desc"}
                if term:
                    params["search"] = term
                if since:
                    params["after"] = since.strftime("%Y-%m-%dT%H:%M:%S")
                if until:
                    params["before"] = until.strftime("%Y-%m-%dT%H:%M:%S")

                try:
                    posts, headers = get_json(endpoint, params=params)
                except TransportError as exc:
                    # WP returns 400 for "page beyond rest_post_invalid_page_number" --
                    # that's the documented end-of-results signal, not a real error.
                    if exc.status_code == 400:
                        break
                    raise

                if not posts:
                    break

                stop_this_term = False
                for post in posts:
                    if not isinstance(post, dict):
                        continue
                    pub_date = _parse_wp_date(post.get("date_gmt") or post.get("date"))

                    if full_dump and since and pub_date and pub_date < since:
                        # Results are newest-first: the first out-of-window
                        # article means everything after it is older still.
                        # Stop paginating rather than reading the full archive.
                        stop_this_term = True
                        break

                    title = _strip_html((post.get("title") or {}).get("rendered", ""))
                    content_html = (post.get("content") or {}).get("rendered", "")
                    excerpt = _strip_html((post.get("excerpt") or {}).get("rendered", ""))
                    link = post.get("link") or seed_url
                    body_text = _strip_html(content_html)

                    matched_keywords: List[str] = [term] if term else []
                    if full_dump and search_terms:
                        haystack = f"{title}\n{body_text}".lower()
                        matched_keywords = [k for k in search_terms if k.lower() in haystack]

                    yield ArticleRecord(
                        url=link,
                        title=title or "Untitled",
                        full_content=body_text,
                        description=excerpt,
                        author="Unknown",
                        language=None,
                        image_url=None,
                        published_date=pub_date,
                        matched_keywords=matched_keywords,
                        raw={"id": post.get("id")},
                    )

                total_pages = 1
                try:
                    total_pages = int(headers.get("x-wp-totalpages", "1") or "1")
                except (TypeError, ValueError):
                    pass

                if page == 1 or page % 10 == 0 or page >= total_pages:
                    print(f"[WordPressAdapter] {endpoint}: term={term!r} page {page}/{total_pages}")

                if stop_this_term or page >= total_pages:
                    cursor[cursor_key] = {"next_page": page, "done": True}
                    break

                page += 1
                cursor[cursor_key] = {"next_page": page, "done": False}
                self._cursor = cursor

        self._cursor = cursor

    def get_cursor(self) -> Dict[str, Any]:
        return self._cursor
