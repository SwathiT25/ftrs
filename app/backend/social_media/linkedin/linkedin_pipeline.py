"""
linkedin/linkedin_pipeline.py
==============================
LinkedIn post scraper via DuckDuckGo search + HTTP page fetch.
Saves clean JSON to output/linkedin/linkedin_posts.json

Fixes applied
─────────────
1. Removed PostgreSQL dependency — saves JSON only.
2. KeyboardInterrupt / DDGS timeout handled gracefully; partially-collected
   records are always flushed to disk before the process exits.
3. MAX_POST_AGE_DAYS raised to 90; SKIP_UNKNOWN_DATES defaults to False
   so posts without a date ARE saved (LinkedIn often hides dates).
4. JSON saved with indent=2 (human-readable, line-by-line).
5. run(output_folder, logger) signature matches main.py.
6. Each keyword searched with a short inter-query delay to avoid DDG 429s.

JSON schema per record (matches linkedIn.json sample):
{
  "platform":            "linkedin",
  "url":                 "https://www.linkedin.com/posts/...",
  "content_type":        "post" | "article" | "feed_activity",
  "activity_urn":        "urn:li:activity:...",
  "keyword":             "India defence",
  "title":               "...",
  "author_or_page":      "...",
  "main_text":           "...",
  "hashtags":            "#defence #india",
  "external_links":      "https://...",
  "media_url":           "https://...",
  "published_date":      "2026-01-01",
  "date_confidence":     "exact",
  "comment_count_hint":  12,
  "reaction_count_hint": 340,
  "collected_at":        "2026-01-01T12:00:00"
}
"""

import json
import logging
import os
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

_HERE = Path(__file__).resolve().parent   # …/sm/linkedin/

# ── settings ───────────────────────────────────────────────────────────────────
MAX_RESULTS_PER_QUERY = int(os.getenv("MAX_RESULTS_PER_QUERY", "10"))
MAX_POST_AGE_DAYS     = int(os.getenv("MAX_POST_AGE_DAYS",     "90"))
SKIP_UNKNOWN_DATES    = os.getenv("SKIP_UNKNOWN_DATES", "0") == "1"  # keep unknown dates
DDG_TIMEOUT           = int(os.getenv("DDG_TIMEOUT", "20"))           # seconds per query

ALLOWED_TYPES = {"post", "article", "feed_activity"}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


# ── config ─────────────────────────────────────────────────────────────────────

def _load_keywords() -> list:
    kw_file = _HERE / "config" / "keywords.json"
    with open(kw_file, "r", encoding="utf-8") as f:
        return json.load(f).get("keywords", [])


# ── URL utils ──────────────────────────────────────────────────────────────────

def _norm_url(url: str) -> str:
    if not url:
        return ""
    p = urlparse(url)
    return urlunparse((p.scheme, p.netloc.lower(), p.path.rstrip("/"), "", "", ""))


def _is_linkedin(url: str) -> bool:
    try:
        return "linkedin.com" in urlparse(url).netloc.lower()
    except Exception:
        return False


def _classify(url: str) -> str:
    u = url.lower()
    if "/posts/" in u:   return "post"
    if "/pulse/" in u:   return "article"
    if "/feed/update/" in u: return "feed_activity"
    return "other"


def _activity_urn(url: str):
    decoded = unquote(url)
    m = re.search(r"urn:li:activity:\d+", decoded)
    if m:
        return m.group(0)
    m = re.search(r"activity-(\d+)", decoded)
    if m:
        return f"urn:li:activity:{m.group(1)}"
    return None


# ── DDG search ─────────────────────────────────────────────────────────────────

def _build_queries(keyword: str) -> list:
    today      = datetime.now(timezone.utc)
    month_year = today.strftime("%B %Y")
    year       = today.strftime("%Y")
    return [
        f'site:linkedin.com/posts "{keyword}" "{month_year}"',
        f'site:linkedin.com/pulse "{keyword}" "{month_year}"',
        f'site:linkedin.com/posts "{keyword}" "{year}"',
        f'site:linkedin.com/pulse "{keyword}" "{year}"',
    ]


def _search_ddg(query: str, logger: logging.Logger) -> list:
    """
    Run one DDG query.
    Returns list of {url, content_type, search_title, search_body}.
    Handles rate-limits, timeouts, and KeyboardInterrupt gracefully.
    """
    rows = []
    MAX_RETRY = 2

    for attempt in range(MAX_RETRY + 1):
        try:
            from ddgs import DDGS
            with DDGS(timeout=DDG_TIMEOUT) as ddgs:
                for r in ddgs.text(query, max_results=MAX_RESULTS_PER_QUERY):
                    url   = _norm_url(r.get("href") or r.get("url", ""))
                    if not url or not _is_linkedin(url):
                        continue
                    ctype = _classify(url)
                    if ctype not in ALLOWED_TYPES:
                        continue
                    rows.append({
                        "url":          url,
                        "content_type": ctype,
                        "search_title": r.get("title", ""),
                        "search_body":  r.get("body", ""),
                    })
                    if len(rows) >= MAX_RESULTS_PER_QUERY:
                        break
            return rows

        except KeyboardInterrupt:
            # Let the caller decide what to do — just return what we have
            logger.warning("[LinkedIn] DDG interrupted — returning %d partial results", len(rows))
            return rows

        except MemoryError:
            logger.warning("[LinkedIn] MemoryError on DDG query — skipping")
            return []

        except Exception as exc:
            err = str(exc).lower()
            if "no results" in err:
                return []
            if any(t in err for t in ["429", "503", "timeout", "connection", "reset"]) \
                    and attempt < MAX_RETRY:
                wait = 5 * (attempt + 1)
                logger.warning("[LinkedIn] DDG retry %d/%d in %ds (%s)", attempt + 1, MAX_RETRY, wait, exc)
                time.sleep(wait)
                continue
            logger.warning("[LinkedIn] DDG failed: %s", exc)
            return []

    return rows


# ── page fetch + parse ─────────────────────────────────────────────────────────

def _fetch(url: str) -> dict:
    try:
        res = requests.get(url, headers=HEADERS, timeout=20, allow_redirects=True)
        return {"status": res.status_code, "html": res.text or ""}
    except Exception:
        return {"status": None, "html": ""}


def _norm_text(text) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", str(text).replace("\n", " ")).strip()


def _clean(text: str) -> str:
    if not text:
        return ""
    for phrase in [
        "To view or add a comment, sign in",
        "More Relevant Posts", "LinkedIn ©",
        "Never miss a beat on the app",
    ]:
        idx = text.find(phrase)
        if idx != -1:
            text = text[:idx]
    for pat in [
        r"Agree & Join LinkedIn.*?Skip to main content",
        r"By clicking Continue.*?Cookie Policy",
        r"Sign in to view more content.*?Join now",
        r"Sign in Join now", r"Join now Sign in",
        r"Report this post", r"Report this article",
        r"Like Comment Share Copy LinkedIn Facebook X",
    ]:
        text = re.sub(pat, " ", text, flags=re.IGNORECASE | re.DOTALL)
    return _norm_text(text)


def _json_ld(soup) -> dict:
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            raw  = tag.get_text(strip=True)
            data = json.loads(raw)
            items = data if isinstance(data, list) else [data]
            for item in items:
                if isinstance(item, dict) and item.get("@type") in (
                    "Article", "SocialMediaPosting", "VideoObject"
                ):
                    return item
        except Exception:
            pass
    return {}


def _parse_page(html: str, item: dict, collected_dt: datetime) -> dict | None:
    soup = BeautifulSoup(html or "", "html.parser")

    page_title = soup.title.get_text(" ", strip=True) if soup.title else ""
    if any(w in page_title.lower() for w in ["sign up", "login", "join"]):
        return None

    def get_meta(name=None, prop=None) -> str:
        tag = soup.find("meta", attrs={"name": name} if name else {"property": prop})
        return tag.get("content", "").strip() if tag and tag.get("content") else ""

    ld          = _json_ld(soup)
    og_title    = get_meta(prop="og:title")
    og_desc     = get_meta(prop="og:description")
    meta_desc   = get_meta(name="description")
    media_url   = get_meta(prop="og:image")

    # visible text
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    visible = _clean(soup.get_text(" ", strip=True))

    # title
    title_raw  = ld.get("headline") or ld.get("name") or og_title or page_title
    clean_title = title_raw.replace(" | LinkedIn", "").split("|")[0].strip()

    # author
    author = None
    m = re.search(r"\|\s*(.*?)\s+posted", title_raw, flags=re.IGNORECASE)
    if m:
        author = m.group(1).strip()
    jld_auth = ld.get("author") or ld.get("creator")
    if isinstance(jld_auth, dict):
        author = _norm_text(jld_auth.get("name")) or author
    if not author:
        path = urlparse(item["url"]).path.strip("/").split("/")
        if len(path) >= 2 and path[0] == "posts":
            slug = re.sub(r"_.*$", "", path[1]).replace("-", " ").strip()
            author = slug.title() if slug else None

    # main text (pick longest meaningful candidate)
    candidates = [ld.get("articleBody"), og_desc, meta_desc, visible]
    main_text  = ""
    for c in candidates:
        c = _clean(_norm_text(c))
        if c and len(c) > 80:
            main_text = c
            break
    if not main_text:
        for c in candidates:
            c = _clean(_norm_text(c))
            if c:
                main_text = c
                break

    # published date
    published_date  = None
    date_confidence = None
    raw_date = ld.get("datePublished")
    if raw_date:
        try:
            published_date  = datetime.fromisoformat(
                raw_date.replace("Z", "+00:00")
            ).date().isoformat()
            date_confidence = "exact"
        except Exception:
            pass

    # engagement
    comment_count  = None
    reaction_count = None
    if isinstance(ld.get("commentCount"), int):
        comment_count = ld["commentCount"]
    stats = ld.get("interactionStatistic")
    if isinstance(stats, dict):
        stats = [stats]
    if isinstance(stats, list):
        for stat in stats:
            if isinstance(stat, dict) and "LikeAction" in str(stat.get("interactionType", "")):
                cnt = stat.get("userInteractionCount")
                if isinstance(cnt, int):
                    reaction_count = cnt
    if comment_count is None and reaction_count is None:
        top = (visible or "")[:1500]
        m = re.search(r"\b(\d[\d,]*)\s+comments?\b", top, re.IGNORECASE)
        if m:
            comment_count = int(m.group(1).replace(",", ""))
        m = re.search(r"\b(\d[\d,]*)\s+reactions?\b", top, re.IGNORECASE)
        if m:
            reaction_count = int(m.group(1).replace(",", ""))

    # hashtags & links
    tags  = sorted(set(re.findall(r"#[A-Za-z0-9_]+", main_text or "")), key=str.lower)
    hashtags = " ".join(tags) or None

    links = list(dict.fromkeys(
        lnk.rstrip(".,;")
        for lnk in re.findall(r"https?://[^\s)]+", main_text or "")
    ))
    external_links = ", ".join(links) or None

    return {
        "platform":            "linkedin",
        "url":                 item["url"],
        "content_type":        item["content_type"],
        "activity_urn":        _activity_urn(item["url"]),
        "keyword":             item["keyword"],
        "title":               clean_title or None,
        "author_or_page":      author,
        "main_text":           main_text or None,
        "hashtags":            hashtags,
        "external_links":      external_links,
        "media_url":           media_url or None,
        "published_date":      published_date,
        "date_confidence":     date_confidence,
        "comment_count_hint":  comment_count,
        "reaction_count_hint": reaction_count,
        "collected_at":        collected_dt.isoformat(),
    }


def _is_recent(record: dict, collected_dt: datetime) -> tuple:
    """Returns (keep: bool, reason: str)."""
    if not record.get("published_date"):
        if SKIP_UNKNOWN_DATES:
            return False, "unknown_date_skipped"
        return True, "unknown_date_kept"
    try:
        post_date = datetime.strptime(record["published_date"], "%Y-%m-%d").date()
        days_old  = (collected_dt.date() - post_date).days
        if days_old < 0:
            return False, f"future_date"
        if days_old > MAX_POST_AGE_DAYS:
            return False, f"too_old_{days_old}d"
        return True, f"ok_{days_old}d"
    except Exception:
        return False, "bad_date"


# ── load / save JSON ───────────────────────────────────────────────────────────

def _load_existing(output_file: Path) -> list:
    if output_file.exists():
        try:
            with open(output_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception:
            return []
    return []


def _flush(new_records: list, output_file: Path, logger: logging.Logger) -> None:
    """Merge new_records with existing file and save with indent=2."""
    existing     = _load_existing(output_file)
    existing_urls = {r.get("url") for r in existing if isinstance(r, dict)}
    unique_new   = [r for r in new_records if r.get("url") not in existing_urls]
    final        = existing + unique_new

    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(final, f, indent=2, ensure_ascii=False)

    logger.info(
        "[LinkedIn] Saved %d new records (total %d) → %s",
        len(unique_new), len(final), output_file,
    )


# ── public entry point ─────────────────────────────────────────────────────────

def run(output_folder: str, logger: logging.Logger = None) -> None:
    """
    Called by main.py.
    Saves:  output/linkedin/linkedin_posts.json  (indent=2, human-readable)
    """
    if logger is None:
        logger = logging.getLogger("linkedin")

    output_path = Path(output_folder)
    output_path.mkdir(parents=True, exist_ok=True)
    output_file = output_path / "linkedin_posts.json"

    try:
        keywords = _load_keywords()
    except Exception as exc:
        logger.error("[LinkedIn] Cannot load keywords.json: %s", exc)
        raise

    logger.info("[LinkedIn] Pipeline started — %d keywords.", len(keywords))
    collected_dt  = datetime.now(timezone.utc)
    new_records:  list = []
    seen_in_run:  set  = set()

    try:
        for keyword in keywords:
            logger.info("[LinkedIn] Keyword: %s", keyword)

            for query in _build_queries(keyword):
                try:
                    results = _search_ddg(query, logger)
                except KeyboardInterrupt:
                    logger.warning("[LinkedIn] KeyboardInterrupt during search — flushing collected records.")
                    _flush(new_records, output_file, logger)
                    return

                for item in results:
                    item["keyword"] = keyword
                    item["url"]     = _norm_url(item["url"])
                    urn    = _activity_urn(item["url"])
                    dedupe = urn or item["url"]

                    if not dedupe or dedupe in seen_in_run:
                        continue
                    seen_in_run.add(dedupe)

                    logger.info("[LinkedIn] Fetching: %s", item["url"])
                    try:
                        page   = _fetch(item["url"])
                        record = _parse_page(page["html"], item, collected_dt)
                    except KeyboardInterrupt:
                        logger.warning("[LinkedIn] KeyboardInterrupt during fetch — flushing.")
                        _flush(new_records, output_file, logger)
                        return
                    except Exception as exc:
                        logger.warning("[LinkedIn] Parse error %s: %s", item["url"], exc)
                        continue

                    if not record:
                        logger.info("[LinkedIn] Skipped (login page): %s", item["url"])
                        continue

                    keep, reason = _is_recent(record, collected_dt)
                    if not keep:
                        logger.info(
                            "[LinkedIn] Skipped (%s): %s  published=%s",
                            reason, item["url"], record.get("published_date"),
                        )
                        continue

                    new_records.append(record)
                    logger.info(
                        "[LinkedIn] Collected: %s  [%s]",
                        item["url"], record.get("published_date", "no-date"),
                    )

                    # short delay between fetches
                    time.sleep(random.uniform(1.5, 3.0))

                # short delay between queries
                time.sleep(random.uniform(0.5, 1.5))

    except KeyboardInterrupt:
        logger.warning("[LinkedIn] Interrupted at keyword loop — flushing %d records.", len(new_records))

    finally:
        # ALWAYS flush whatever was collected
        _flush(new_records, output_file, logger)
        logger.info("[LinkedIn] Pipeline complete. New records: %d", len(new_records))


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    _root = Path(__file__).resolve().parents[2]
    run(str(_root / "output" / "linkedin"))
