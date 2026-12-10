"""
backend/adapters/sites/ifa_gov_np.py

Bespoke adapter for ifa.gov.np (Nepal Institute of Foreign Affairs).

Why bespoke instead of declarative: the site's article detail pages carry
NO machine-readable date anywhere (no JSON-LD, no <meta>/<time> tags -- the
only date value is loose text like "Published: May 15, 2026" or the
title-bar span "May 15, 2026"). The declarative adapter's date_selector path
runs raw text through Crawler._parse_iso_date(), which only understands
ISO-8601-ish strings -- it cannot parse "May 15, 2026". The *listing* table
at /en/news/ does carry a clean per-row date ("03 Aug 2026" in its own
<td>), so this adapter reads the date from the listing row instead of the
article page, which declarative's per-article-page-only extraction has no
way to express.

The site is genuinely low-volume: /en/news/ is a single, unpaginated page
with a handful of items total (confirmed live: 6 at time of writing) -- this
is expected for a small government institute, not an adapter bug.
"""
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from backend.adapters.base import ArticleRecord, SiteAdapter
from backend.adapters.transport import TransportError, get_html

LISTING_URL = "https://ifa.gov.np/en/news/"
_MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
_DATE_RE = re.compile(r"\b(\d{1,2}\s+(?:" + _MONTHS + r")\s+\d{4})\b")


def _parse_listing_date(text: str) -> Optional[datetime]:
    """Parses the listing table's 'DD Mon YYYY' date cell, e.g. '03 Aug 2026'."""
    if not text:
        return None
    m = _DATE_RE.search(text)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1), "%d %b %Y")
        return dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


class IfaGovNpAdapter(SiteAdapter):
    name = "bespoke:ifa.gov.np"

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
        cursor = dict(cursor or {})
        self._cursor = cursor
        done_urls = set(cursor.get("done_urls", []))
        search_terms = [k.strip().lower() for k in (keywords or []) if k and k.strip()]

        try:
            listing_html = get_html(LISTING_URL)
        except TransportError as exc:
            print(f"[IfaGovNpAdapter] listing fetch failed: {exc}")
            self._cursor = cursor
            return

        soup = BeautifulSoup(listing_html, "html.parser")
        rows = soup.select("table tr")
        newly_done = list(done_urls)

        for row in rows:
            link = row.select_one('a[href^="/en/news/"]')
            if not link or not link.get("href"):
                continue
            href = link["href"]
            url = urljoin(LISTING_URL, href)
            if url in done_urls:
                continue

            date_cell = row.select_one("td")
            pub_date = _parse_listing_date(date_cell.get_text(strip=True)) if date_cell else None

            if isinstance(pub_date, datetime):
                if since and pub_date < since:
                    newly_done.append(url)
                    if full_dump:
                        break
                    continue
                if until and pub_date > until:
                    newly_done.append(url)
                    continue

            try:
                article_html = get_html(url)
            except TransportError as exc:
                print(f"[IfaGovNpAdapter] article fetch failed for {url}: {exc}")
                newly_done.append(url)
                continue

            article_soup = BeautifulSoup(article_html, "html.parser")
            title_node = article_soup.select_one("h1")
            title = title_node.get_text(strip=True) if title_node else (link.get_text(strip=True) or "Untitled")

            content_node = article_soup.select_one(".ck-content")
            if content_node:
                body_text = content_node.get_text(separator=" ", strip=True)
            else:
                article_node = article_soup.select_one("article")
                body_text = article_node.get_text(separator=" ", strip=True) if article_node else ""

            desc_node = article_soup.select_one('meta[name="description"]')
            description = desc_node.get("content", "") if desc_node else ""

            newly_done.append(url)
            haystack = f"{title}\n{body_text}".lower()
            matched_keywords = [k for k in search_terms if k in haystack]
            if not full_dump and search_terms and not matched_keywords:
                continue

            yield ArticleRecord(
                url=url,
                title=title,
                full_content=body_text,
                description=description,
                author="Institute of Foreign Affairs",
                language="en",
                image_url=None,
                published_date=pub_date if isinstance(pub_date, datetime) else None,
                matched_keywords=matched_keywords,
                raw=None,
            )

        cursor["done_urls"] = newly_done[-5000:]
        self._cursor = cursor

    def get_cursor(self) -> Dict[str, Any]:
        return self._cursor
