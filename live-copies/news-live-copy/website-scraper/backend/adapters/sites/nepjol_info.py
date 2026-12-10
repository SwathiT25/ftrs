"""
backend/adapters/sites/nepjol_info.py

Bespoke adapter for nepjol.info (Nepal Journals Online, an Open Journal
Systems 3.4 multi-journal platform hosting 60,000+ articles across many
independently-run journals).

Why not declarative or OAI-PMH:
  - Declarative's spec is a single static listing_url_template with no way
    to inject the per-run keyword into the URL, so it cannot express
    "search this platform for <keyword>" -- and walking the platform's
    full unfiltered archive (60k+ articles across hundreds of journals)
    is neither desired nor remotely bounded.
  - The documented OAI-PMH endpoint (/index.php/index/oai) DOES respond
    (ruling out the "false positive 200" risk flagged for this site), but
    every single record it returns comes back as `<header status="deleted">`
    with no <metadata> block at all -- confirmed live: a ListRecords call
    returned 62,006 total records, 100% deleted stubs, even for very
    recent datestamps. Whatever is misconfigured server-side, OAI-PMH
    yields identifiers and dates but zero titles/abstracts, so it cannot
    back a real ArticleRecord.

Instead this adapter drives the platform's own cross-journal search
(/index.php/index/search/search?query=<term>&searchPage=<n>), the same
"let the site's own search API do discovery" approach the WordPress and
Quintype adapters use -- just via HTML forms instead of a JSON endpoint,
since OJS's search has no JSON mode. In full_dump mode (no keywords) there
is no reasonable single archive-wide query, so this adapter is a no-op
(yields nothing) rather than guessing.
"""
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup

from backend.adapters.base import ArticleRecord, SiteAdapter
from backend.adapters.transport import TransportError, get_html

ORIGIN = "https://nepjol.info"
SEARCH_TEMPLATE = ORIGIN + "/index.php/index/search/search?query={query}&searchPage={page}"
MAX_PAGES_SAFETY = 200
MAX_CONSECUTIVE_EMPTY = 3


def _parse_citation_date(soup: BeautifulSoup) -> Optional[datetime]:
    for name in ("DC.Date.issued", "citation_date", "DC.Date.created"):
        tag = soup.find("meta", attrs={"name": name})
        if not tag or not tag.get("content"):
            continue
        raw = tag["content"].strip()
        for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(raw[:10].replace("/", "-"), "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


class NepjolInfoAdapter(SiteAdapter):
    name = "bespoke:nepjol.info"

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
        search_terms = [k.strip() for k in (keywords or []) if k and k.strip()]

        if full_dump or not search_terms:
            # No platform-wide "everything" mode -- see module docstring.
            self._cursor = cursor
            return

        crawler = Crawler()

        for term in search_terms:
            cursor_key = term
            term_cursor = dict(cursor.get(cursor_key) or {})
            if term_cursor.get("done"):
                continue
            seen_urls = set(term_cursor.get("seen_urls", []))
            newly_seen = list(seen_urls)
            page = term_cursor.get("next_page", 1)
            consecutive_empty = 0
            pages_done = 0

            while pages_done < MAX_PAGES_SAFETY and consecutive_empty < MAX_CONSECUTIVE_EMPTY:
                search_url = SEARCH_TEMPLATE.format(query=quote_plus(term), page=page)
                try:
                    listing_html = get_html(search_url)
                except TransportError as exc:
                    print(f"[NepjolInfoAdapter] search fetch failed for {search_url}: {exc}")
                    consecutive_empty += 1
                    page += 1
                    pages_done += 1
                    continue

                soup = BeautifulSoup(listing_html, "html.parser")
                links = soup.select('a[href*="/article/view/"]')
                article_urls = []
                for tag in links:
                    href = tag.get("href")
                    if href:
                        article_urls.append(urljoin(search_url, href))
                article_urls = list(dict.fromkeys(article_urls))
                new_urls = [u for u in article_urls if u not in seen_urls]

                if not new_urls:
                    consecutive_empty += 1
                    page += 1
                    pages_done += 1
                    continue
                consecutive_empty = 0

                for article_url in new_urls:
                    seen_urls.add(article_url)
                    newly_seen.append(article_url)
                    try:
                        article_html = get_html(article_url)
                    except TransportError as exc:
                        print(f"[NepjolInfoAdapter] article fetch failed for {article_url}: {exc}")
                        continue

                    article_soup = BeautifulSoup(article_html, "html.parser")
                    title_tag = article_soup.find("meta", attrs={"name": "citation_title"})
                    title = (title_tag["content"].strip() if title_tag and title_tag.get("content") else None)
                    if not title:
                        analysis = crawler.analyze_page(html_content=article_html, url=article_url, keyword="")
                        title = analysis.get("title") or "Untitled"
                        body_text = analysis.get("full_content") or ""
                        description = analysis.get("description") or ""
                        author = analysis.get("author") or "Unknown"
                        language = analysis.get("language")
                    else:
                        abstract_node = article_soup.select_one("section.item.abstract")
                        body_text = abstract_node.get_text(separator=" ", strip=True) if abstract_node else ""
                        desc_tag = article_soup.find("meta", attrs={"name": "citation_abstract"})
                        description = desc_tag["content"].strip() if desc_tag and desc_tag.get("content") else ""
                        journal_tag = article_soup.find("meta", attrs={"name": "citation_journal_title"})
                        author = journal_tag["content"].strip() if journal_tag and journal_tag.get("content") else "Unknown"
                        lang_tag = article_soup.find("meta", attrs={"name": "citation_language"})
                        language = lang_tag["content"].strip() if lang_tag and lang_tag.get("content") else None

                    pub_date = _parse_citation_date(article_soup)
                    if isinstance(pub_date, datetime):
                        if since and pub_date < since:
                            continue
                        if until and pub_date > until:
                            continue

                    yield ArticleRecord(
                        url=article_url,
                        title=title,
                        full_content=body_text,
                        description=description,
                        author=author,
                        language=language,
                        image_url=None,
                        published_date=pub_date,
                        matched_keywords=[term],
                        raw=None,
                    )

                page += 1
                pages_done += 1

            term_cursor["next_page"] = page
            term_cursor["seen_urls"] = newly_seen[-20000:]
            term_cursor["done"] = True
            cursor[cursor_key] = term_cursor
            self._cursor = cursor

        self._cursor = cursor

    def get_cursor(self) -> Dict[str, Any]:
        return self._cursor
