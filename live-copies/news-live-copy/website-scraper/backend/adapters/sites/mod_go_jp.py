"""
backend/adapters/sites/mod_go_jp.py

Bespoke adapter for mod.go.jp (Japan Ministry of Defense), /en/ path.

Why not declarative: mod.go.jp's per-year archive listing pages
(https://www.mod.go.jp/en/archive/<year>/) show a real, parseable publish
date (<time datetime="2026-08-03">) right next to each article link -- but
the article page itself (https://www.mod.go.jp/en/article/<yyyy>/<mm>/<hash>.html)
carries no date metadata at all (no <time>, no article:published_time, no
JSON-LD). DeclarativeAdapter's date_selector only ever looks at the article
page, so it structurally cannot recover a date here. This adapter instead
captures (link, date, title) together while walking the listing pages, and
only fetches each article page for the full body text.

No pagination parameter exists on the listing itself -- instead the site
is archived one full page per calendar year
(https://www.mod.go.jp/en/archive/<year>/), each containing every article
published that year. We walk year by year from a safe floor (2012, the
oldest year confirmed live during discovery) up to the current year + 1,
stopping after a few consecutive 404s/empty pages.
"""
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from backend.adapters.base import ArticleRecord, SiteAdapter
from backend.adapters.transport import TransportError, get_html

ORIGIN = "https://www.mod.go.jp"
LISTING_TEMPLATE = ORIGIN + "/en/archive/{year}/"
START_YEAR = 2012
MAX_CONSECUTIVE_EMPTY = 3
# Runaway-loop backstop for keyword mode (no date cutoff to bound the walk
# otherwise): each year's archive page can hold 100-200+ articles and there
# are 15 years of them, so an unbounded walk means 1500+ full article
# fetches per keyword run. Cap total article fetches per collect() call so
# verification and production runs stay tractable; this is a pragmatic
# bound, not a hard product requirement like the China 90-day cutoff.
MAX_ARTICLES_FETCHED = 400


def _parse_listing_date(raw: str) -> Optional[datetime]:
    if not raw:
        return None
    try:
        return datetime.strptime(raw.strip()[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class ModGoJpAdapter(SiteAdapter):
    name = "bespoke:mod.go.jp"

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

        crawler = Crawler()
        current_year = datetime.now(timezone.utc).year
        newly_seen = list(seen_urls)
        consecutive_empty = 0
        stop = False
        fetched = 0

        # Newest year first: with MAX_ARTICLES_FETCHED bounding the walk,
        # this ensures the budget is spent on recent news rather than being
        # exhausted on the oldest (2012-era) archive pages first.
        year = cursor.get("next_year", current_year)
        while year >= START_YEAR and consecutive_empty < MAX_CONSECUTIVE_EMPTY and not stop and fetched < MAX_ARTICLES_FETCHED:
            listing_url = LISTING_TEMPLATE.format(year=year)
            try:
                listing_html = get_html(listing_url)
            except TransportError as exc:
                print(f"[ModGoJpAdapter] listing fetch failed for {listing_url}: {exc}")
                consecutive_empty += 1
                year -= 1
                continue

            soup = BeautifulSoup(listing_html, "html.parser")
            blocks = soup.select("li.article-list__item")
            found_any = False

            for block in blocks:
                if fetched >= MAX_ARTICLES_FETCHED:
                    break
                link_tag = block.select_one('a[href*="/en/article/"]')
                if not link_tag or not link_tag.get("href"):
                    continue
                article_url = urljoin(listing_url, link_tag["href"])
                if article_url in seen_urls:
                    continue
                found_any = True

                date_tag = block.select_one("time[datetime]")
                pub_date = _parse_listing_date(date_tag.get("datetime")) if date_tag else None
                listing_title = link_tag.get_text(strip=True) or None

                if isinstance(pub_date, datetime):
                    if since and pub_date < since:
                        if full_dump:
                            stop = True
                        seen_urls.add(article_url)
                        newly_seen.append(article_url)
                        continue
                    if until and pub_date > until:
                        seen_urls.add(article_url)
                        newly_seen.append(article_url)
                        continue

                seen_urls.add(article_url)
                newly_seen.append(article_url)

                try:
                    article_html = get_html(article_url)
                    analysis = crawler.analyze_page(html_content=article_html, url=article_url, keyword="")
                    fetched += 1
                except Exception as exc:
                    print(f"[ModGoJpAdapter] article fetch/analyze failed for {article_url}: {exc}")
                    continue

                title = listing_title or analysis.get("title") or "Untitled"
                body_text = analysis.get("full_content") or ""

                haystack = f"{title}\n{body_text}".lower()
                matched_keywords = [k for k in search_terms if k in haystack]
                if not full_dump and search_terms and not matched_keywords:
                    continue

                yield ArticleRecord(
                    url=article_url,
                    title=title,
                    full_content=body_text,
                    description=analysis.get("description") or "",
                    author=analysis.get("author") or "Unknown",
                    language=analysis.get("language"),
                    image_url=analysis.get("image_url"),
                    published_date=pub_date,
                    matched_keywords=matched_keywords,
                    raw=None,
                )

            consecutive_empty = 0 if found_any else consecutive_empty + 1
            year -= 1

        cursor["next_year"] = year
        cursor["seen_urls"] = newly_seen[-50000:]
        self._cursor = cursor

    def get_cursor(self) -> Dict[str, Any]:
        return self._cursor
