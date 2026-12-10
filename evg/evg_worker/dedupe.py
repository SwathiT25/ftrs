"""Duplicate reports: count each distinct article from each outlet once.

What counts as the same report
  * Same page again (article level): the same normalised URL, whichever run or lane delivered it. Tracking parameters, the fragment, `www.`/`m.`/`amp.`
    prefixes and a trailing slash do not make a different page. SATP records keep their record id in the URL, so they are never merged by URL.
  * Same passage again (item level): an item whose text equals an already-stored item's text is dropped when
        - it comes from the same outlet (the same story re-fetched under another address, or one SATP incident listed in two SATP tables), or
        - its article has a different headline (a shared teaser / sidebar / cookie-notice passage that unrelated pages happen to carry).
    It is KEPT when it comes from a different outlet under the same headline: that is a second source carrying the same story, which is what the
    outlet counts are for.
  * Pages that are not articles (cookie notices, access-denied pages) are dropped by headline.

The earliest arrival (ingested_at, then id) is the one kept, so re-running over the same data gives the same answer. Pure functions: no database access here.
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

_TRACK = re.compile(r"^(utm_.*|fbclid|gclid|dclid|msclkid|mc_cid|mc_eid|igshid|ref|ref_src|ref_url|cmpid|ocid|ito|taid|spm|amp|outputtype|output)$", re.I)
_HOST_PREFIX = re.compile(r"^(www\d*|m|amp|mobile)\.")
_INDEX = re.compile(r"/(index\.(html?|php|aspx?))$", re.I)
_AMP = re.compile(r"/amp/?$", re.I)
_SUFFIX_SEP = re.compile(r"\s[|–—-]\s")
_BOILERPLATE_TITLE = re.compile(
    r"^(no cookies|cookies?( policy| notice| settings| consent)?|cookie preferences|access denied|just a moment\.*|attention required!?.*|"
    r"403 forbidden|404( not found)?|page not found|enable javascript.*|are you a robot\??|please verify you are a human.*|"
    r"subscribe to continue.*|sign in|log ?in)$", re.I)


def url_key(url: str | None, lane: str | None = None) -> str | None:
    """Identity of the page. SATP: the full stored URL (it ends in `#<kind>-<record id>`, distinct incidents share one page)."""
    if not url or not url.strip():
        return None
    u = url.strip()
    if lane == "satp":
        return u
    s = urlsplit(u if "://" in u else "//" + u)
    host = _HOST_PREFIX.sub("", s.netloc.lower().split(":")[0].split("@")[-1])
    path = _AMP.sub("", _INDEX.sub("", s.path)).rstrip("/")
    q = urlencode(sorted((k, v) for k, v in parse_qsl(s.query, keep_blank_values=True) if not _TRACK.match(k)))
    return f"{host}{path}" + (f"?{q}" if q else "")


def host_key(key: str | None) -> str:
    """Outlet part of a url_key ('' when unknown)."""
    return re.split(r"[/?#]", key or "", maxsplit=1)[0].lower()


def title_key(title: str | None) -> str:
    """Headline without a trailing outlet name ('Story | KNST AM 790' -> 'story'), lower-cased, punctuation collapsed."""
    t = (title or "").strip()
    parts = _SUFFIX_SEP.split(t)
    if len(parts) > 1 and len(parts[-1]) <= 45:
        t = " - ".join(parts[:-1])
    return re.sub(r"\W+", " ", t.lower()).strip()


def is_boilerplate_title(title: str | None) -> bool:
    return bool(_BOILERPLATE_TITLE.match(re.sub(r"\s*[|–—-]\s.*$", "", (title or "").strip())))


def text_hash(text: str | None) -> str | None:
    """md5 of the passage with case, punctuation and spacing removed. Cut at 20000 characters first, as the items table stores it."""
    n = re.sub(r"\W+", " ", (text or "")[:20000].lower()).strip()
    return hashlib.md5(n.encode()).hexdigest() if n else None


# ----------------------------------------------------------------------------------------------------------- articles
def dedupe_articles(rows: list[dict], known_urls: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """rows: dicts with article_id, lane, url, title, ingested_at. known_urls: url_key -> article_id already stored as a kept article.
    Returns (kept rows, drops [{article_id, lane, url, drop_reason, ingested_at, dup_of}]). Earliest arrival wins inside the batch."""
    seen = dict(known_urls)
    kept, drops = [], []
    for r in sorted(rows, key=lambda r: (str(r.get("ingested_at")), r["article_id"])):
        why, of = None, None
        if is_boilerplate_title(r.get("title")):
            why = "not_an_article"
        else:
            k = url_key(r.get("url"), r.get("lane"))
            if k and k in seen and seen[k] != r["article_id"]:
                why, of = "duplicate_url", seen[k]
            elif k:
                seen[k] = r["article_id"]
        if why:
            drops.append({"article_id": r["article_id"], "lane": r["lane"], "url": r.get("url"), "drop_reason": why, "ingested_at": r.get("ingested_at"), "dup_of": of})
        else:
            kept.append(r)
    return kept, drops


# --------------------------------------------------------------------------------------------------------------- items
def dedupe_items(rows: list[dict], known: dict[str, list[tuple[str, str, str]]]) -> dict[str, tuple[str, str]]:
    """rows: dicts with item_uid, text_hash, host, title_key, order (sort key, e.g. ingest time). known: text_hash -> [(host, title_key, item_uid)] already stored.
    Returns {item_uid: (reason, kept item_uid)} for the items to drop. Does not modify `known`."""
    seen = {h: list(v) for h, v in known.items()}
    out: dict[str, tuple[str, str]] = {}
    for r in sorted(rows, key=lambda r: (str(r.get("order")), r["item_uid"])):
        h = r.get("text_hash")
        if not h:
            continue
        host, tk = r.get("host") or "", r.get("title_key") or ""
        prior = seen.setdefault(h, [])
        same_outlet = next((p for p in prior if p[0] and p[0] == host), None)
        if same_outlet:
            out[r["item_uid"]] = ("duplicate_text_same_outlet", same_outlet[2])
            continue
        same_story = next((p for p in prior if tk and p[1] == tk), None)
        if prior and not same_story:
            out[r["item_uid"]] = ("duplicate_text_shared_passage", prior[0][2])
            continue
        prior.append((host, tk, r["item_uid"]))          # first sight, or the same story from another outlet: a distinct source report
    return out
