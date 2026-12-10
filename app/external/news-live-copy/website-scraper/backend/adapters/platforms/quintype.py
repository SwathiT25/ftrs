"""
backend/adapters/platforms/quintype.py

Adapter for the Quintype CMS JSON API (/api/v1/advanced-search), used by
several South Asian digital newsrooms. Confirmed live against
prothomalo.com during planning (see plan.md Tier A2); dhakatribune.com and
bdnews24.com are also Quintype but 403 on plain `requests` -- transport.py's
curl_cffi impersonation is expected to unlock those.

The endpoint takes a free-text `q`, offset/limit paging, and returns story
objects with `headline`, `summary`, `published-at` (epoch ms), `sections`,
and either `text` or a `cards`/`content` structure for the body -- Quintype
sites vary on which body shape they expose, so this adapter checks each in
order and takes whatever is present.
"""
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlparse

from backend.adapters.base import ArticleRecord, SiteAdapter
from backend.adapters.transport import TransportError, get_json

PER_PAGE = 20  # Quintype's advanced-search endpoint caps `limit` around this in practice
MAX_PAGES_SAFETY = 1000


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


def _parse_epoch_ms(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    try:
        return datetime.fromtimestamp(int(raw) / 1000.0, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _extract_body_text(story: Dict[str, Any]) -> str:
    if isinstance(story.get("text"), str) and story["text"].strip():
        return story["text"].strip()
    cards = story.get("cards") or []
    parts = []
    for card in cards:
        story_elements = ((card.get("story-elements") or []) if isinstance(card, dict) else [])
        for el in story_elements:
            if isinstance(el, dict) and el.get("type") == "text" and el.get("text"):
                parts.append(str(el["text"]))
    if parts:
        return "\n".join(parts).strip()
    return str(story.get("summary") or "").strip()


class QuintypeAdapter(SiteAdapter):
    name = "quintype"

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
        endpoint = f"{origin}/api/v1/advanced-search"
        cursor = dict(cursor or {})
        self._cursor = cursor

        search_terms = [k.strip() for k in (keywords or []) if k and k.strip()]
        term_list = [None] if full_dump or not search_terms else search_terms

        for term in term_list:
            cursor_key = term or "__all__"
            offset = cursor.get(cursor_key, {}).get("next_offset", 0)
            if cursor.get(cursor_key, {}).get("done"):
                continue

            pages_seen = 0
            while pages_seen < MAX_PAGES_SAFETY:
                params = {"limit": PER_PAGE, "offset": offset}
                if term:
                    params["q"] = term
                try:
                    body, _headers = get_json(endpoint, params=params)
                except TransportError:
                    # Unlike WordPress's documented "400 == past the last
                    # page" signal, a Quintype TransportError is never a
                    # benign end-of-results marker -- re-raise so dispatch.py
                    # logs it to query.status_message and falls back to the
                    # generic pipeline, instead of this silently looking like
                    # "0 articles found" for what's actually a hard failure
                    # (e.g. dhakatribune.com/bdnews24.com's Cloudflare
                    # Turnstile challenge, confirmed live -- curl_cffi's TLS
                    # impersonation alone can't solve an interactive JS
                    # challenge).
                    raise

                stories = (body or {}).get("stories") or (body or {}).get("items") or []
                if not stories:
                    break

                stop_this_term = False
                for story in stories:
                    if not isinstance(story, dict):
                        continue
                    pub_date = _parse_epoch_ms(story.get("published-at") or story.get("last-published-at"))

                    if full_dump and since and pub_date and pub_date < since:
                        stop_this_term = True
                        break

                    title = str(story.get("headline") or "Untitled").strip()
                    summary = str(story.get("summary") or "").strip()
                    body_text = _extract_body_text(story)
                    # Quintype's own `url` field is authoritative -- some
                    # networks (confirmed on prothomalo.com) publish certain
                    # sections under a different subdomain/brand than the
                    # seed domain, so reconstructing from `slug` + the seed's
                    # origin silently produces a wrong (still-live-looking)
                    # URL. Only fall back to slug+origin when `url` is absent.
                    slug = story.get("slug") or ""
                    story_url = story.get("url")
                    if story_url:
                        link = story_url
                    elif slug:
                        link = f"{origin}/{slug.lstrip('/')}"
                    else:
                        link = seed_url
                    author_obj = story.get("author-name") or (story.get("authors") or [{}])[0]
                    author = author_obj if isinstance(author_obj, str) else (author_obj or {}).get("name", "Unknown")

                    matched_keywords: List[str] = [term] if term else []
                    if full_dump and search_terms:
                        haystack = f"{title}\n{body_text}".lower()
                        matched_keywords = [k for k in search_terms if k.lower() in haystack]

                    yield ArticleRecord(
                        url=link,
                        title=title,
                        full_content=body_text or summary,
                        description=summary,
                        author=str(author or "Unknown")[:100],
                        language=None,
                        image_url=None,
                        published_date=pub_date,
                        matched_keywords=matched_keywords,
                        raw={"id": story.get("id")},
                    )

                if stop_this_term or len(stories) < PER_PAGE:
                    cursor[cursor_key] = {"next_offset": offset, "done": True}
                    break

                offset += PER_PAGE
                pages_seen += 1
                cursor[cursor_key] = {"next_offset": offset, "done": False}
                self._cursor = cursor

        self._cursor = cursor

    def get_cursor(self) -> Dict[str, Any]:
        return self._cursor
