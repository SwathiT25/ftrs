"""Pure helpers: scraped item -> post dict (the shape utils/baidu_video_db_insert.build_row
expects), recency filter, de-duplication.  No I/O."""
import hashlib
import re
from datetime import timedelta
from urllib.parse import urlparse

from utils.common import first, to_number, utcnow

PLATFORM = "Baidu Video"
SOURCE_LABEL = {"haokan": "好看视频", "baidu_video": "百度视频"}   # DB column `source` = site, not author
FMT = "%Y-%m-%d %H:%M:%S"


def title_key(title):
    norm = re.sub(r"[\W_]+", "", (title or "").lower())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def evaluate_item(item, kw, *, hours, keep_unknown, now=None):
    """Returns (action, post).  action: keep | stale | undated | no_url.  post is None unless keep."""
    now = now or utcnow()
    url = item.get("url")
    if not url:
        return "no_url", None

    parsed = item.get("time")
    if parsed is not None:
        if parsed.latest < now - timedelta(hours=hours):
            return "stale", None
    elif not keep_unknown:
        return "undated", None

    post = {
        "url": url,
        "title": item.get("title"),
        "author": item.get("author") or None,
        "duration": item.get("duration") or None,
        "viewCount": to_number(item.get("views")),
        "publishedDate": item.get("time_raw") or None,
        "posted_time": parsed.dt.strftime(FMT) if parsed else None,
        "posted_time_precision": parsed.precision if parsed else None,
        "source": SOURCE_LABEL.get(item.get("source"), item.get("source")),
        "domain": urlparse(url).netloc or None,
        "searchTimestamp": now.strftime(FMT) + "+00:00",
        "collected_time": now.strftime(FMT),
        "keyword_used": kw["keyword"],
        "category": kw["group"],
        "keywords_matched": [kw["keyword"]],
        "categories_matched": [kw["group"]],
        "Platform": PLATFORM,
        # not DB columns -> they land in raw_data
        "lang": kw.get("lang"),
        "snippet": item.get("snippet") or None,
        "found_via": item.get("source"),
    }
    return "keep", post


def merge_by_url(records):
    """Same video found by several keywords -> one record carrying every keyword/category."""
    merged = {}
    for r in records:
        url = first(r, "url", "videoUrl", "link")
        prev = merged.get(url)
        if prev is None:
            merged[url] = r
            continue
        for key in ("keywords_matched", "categories_matched"):
            for v in r.get(key, []):
                if v not in prev.setdefault(key, []):
                    prev[key].append(v)
        for k, v in r.items():
            if prev.get(k) in (None, "") and v not in (None, ""):
                prev[k] = v
    return list(merged.values())


def drop_same_title(records):
    """Reposts: same normalised title under different URLs -> keep the first.
    Returns (kept, dropped_count)."""
    seen, kept = set(), []
    for r in records:
        norm = re.sub(r"[\W_]+", "", (r.get("title") or "").lower())
        if len(norm) < 8:                 # too generic to call two videos the same
            kept.append(r)
            continue
        k = title_key(r.get("title"))
        if k in seen:
            continue
        seen.add(k)
        kept.append(r)
    return kept, len(records) - len(kept)
