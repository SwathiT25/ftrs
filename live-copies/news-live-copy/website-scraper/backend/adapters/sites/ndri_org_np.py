"""
backend/adapters/sites/ndri_org_np.py

Bespoke adapter for ndri.org.np (Nepal Development Research Institute).

Why not declarative: the site's "Blogs"/news listing
(https://ndri.org.np/news?page=N) shows each post with a real Gregorian
date ("23 Jul 2026,Thursday") right next to the title -- but the article
page itself only shows the Bikram Sambat (Nepali calendar) equivalent
("7 Shrawan 2083"), which Crawler's date parsing cannot resolve to a
Gregorian date, and carries no other date metadata. Same structural
mismatch as mod.go.jp: the only reliable date lives on the listing page,
not the article page, so DeclarativeAdapter's article-page-only
date_selector cannot recover it. This adapter captures the date at
discovery time and only uses the article page for body text.
"""
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from backend.adapters.base import ArticleRecord, SiteAdapter
from backend.adapters.transport import TransportError, get_html

ORIGIN = "https://ndri.org.np"
LISTING_TEMPLATE = ORIGIN + "/news?page={page}"
MAX_PAGES_SAFETY = 500
MAX_CONSECUTIVE_EMPTY = 3
# Runaway-loop backstop for keyword mode (no date cutoff to bound the walk
# otherwise) -- keeps verification/production runtime tractable.
MAX_ARTICLES_FETCHED = 300


def _parse_listing_date(raw: str) -> Optional[datetime]:
    if not raw:
        return None
    # e.g. "23 Jul 2026,Thursday" -- strip the trailing weekday.
    cleaned = raw.split(",")[0].strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    try:
        return datetime.strptime(cleaned, "%d %b %Y").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class NdriOrgNpAdapter(SiteAdapter):
    name = "bespoke:ndri.org.np"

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
        page = cursor.get("next_page", 1)
        newly_seen = list(seen_urls)
        consecutive_empty = 0
        pages_done = 0
        stop = False
        fetched = 0

        while pages_done < MAX_PAGES_SAFETY and consecutive_empty < MAX_CONSECUTIVE_EMPTY and not stop and fetched < MAX_ARTICLES_FETCHED:
            listing_url = LISTING_TEMPLATE.format(page=page)
            try:
                listing_html = get_html(listing_url)
            except TransportError as exc:
                print(f"[NdriOrgNpAdapter] listing fetch failed for {listing_url}: {exc}")
                consecutive_empty += 1
                page += 1
                pages_done += 1
                continue

            soup = BeautifulSoup(listing_html, "html.parser")
            blocks = soup.select("article.post")
            found_any = False

            for block in blocks:
                if fetched >= MAX_ARTICLES_FETCHED:
                    break
                link_tag = block.select_one("h2.ls-title a") or block.select_one("a[href*='/post/']")
                if not link_tag or not link_tag.get("href"):
                    continue
                article_url = urljoin(listing_url, link_tag["href"])
                if article_url in seen_urls:
                    continue
                found_any = True

                date_tag = block.select_one("span.date")
                pub_date = _parse_listing_date(date_tag.get_text(strip=True)) if date_tag else None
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
                    print(f"[NdriOrgNpAdapter] article fetch/analyze failed for {article_url}: {exc}")
                    continue

                title = listing_title or analysis.get("title") or "Untitled"
                article_soup = BeautifulSoup(article_html, "html.parser")
                content_node = article_soup.select_one("div.blog-information")
                body_text = (
                    content_node.get_text(separator=" ", strip=True)
                    if content_node else (analysis.get("full_content") or "")
                )

                haystack = f"{title}\n{body_text}".lower()
                matched_keywords = [k for k in search_terms if k in haystack]
                if not full_dump and search_terms and not matched_keywords:
                    continue

                yield ArticleRecord(
                    url=article_url,
                    title=title,
                    full_content=body_text,
                    description=analysis.get("description") or "",
                    author=analysis.get("author") or "Nepal Development Research Institute",
                    language=analysis.get("language"),
                    image_url=analysis.get("image_url"),
                    published_date=pub_date,
                    matched_keywords=matched_keywords,
                    raw=None,
                )

            consecutive_empty = 0 if found_any else consecutive_empty + 1
            page += 1
            pages_done += 1

        cursor["next_page"] = page
        cursor["seen_urls"] = newly_seen[-50000:]
        self._cursor = cursor

    def get_cursor(self) -> Dict[str, Any]:
        return self._cursor
