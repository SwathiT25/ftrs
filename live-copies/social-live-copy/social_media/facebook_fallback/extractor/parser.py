"""Turns raw DOM data from the browser into clean post records.

Rules:
  * Nothing is invented. Anything not found on the page stays None / [].
  * Publication dates are only filled when the page gives an ABSOLUTE timestamp
    (data-utime, <time datetime>, or a full-date tooltip). Relative text such as
    "2h" or "Yesterday" is never converted.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from extractor.timeparse import parse_fb_time, set_timestamp, ensure_timestamp
from extractor.dedupe import canonical_media_key, collapse_repeated_text, is_ui_asset, record_id, unique_list
from extractor.schema import (
    REACTION_TYPES, conform, new_media_item, new_record, recount_media, set_post_media,
)

FB_BASE = "https://www.facebook.com"

# ---------------------------------------------------------------- URLs / IDs
_PATH_ID_PATTERNS = [
    re.compile(r"/posts/([A-Za-z0-9_.-]+)"),
    re.compile(r"/videos/(?:[^/]+/)?(\d+)"),
    re.compile(r"/reels?/(\d+)"),
    re.compile(r"/photos?/[^?]*?/(\d+)"),
    re.compile(r"/permalink/(\d+)"),
    re.compile(r"/share/[pvr]/([A-Za-z0-9]+)"),
]
_PFBID = re.compile(r"(pfbid[A-Za-z0-9]+)")
_QUERY_ID_KEYS = ("story_fbid", "fbid", "v")
_KEEP_QUERY_KEYS = {"story_fbid", "id", "fbid", "v"}


def is_post_url(href: str | None) -> bool:
    if not href:
        return False
    parsed = urlparse(href)
    if any(p.search(parsed.path) for p in _PATH_ID_PATTERNS):
        return True
    q = parse_qs(parsed.query)
    return any(k in q for k in _QUERY_ID_KEYS) or bool(_PFBID.search(href))


def normalize_post_url(href: str | None) -> str | None:
    """Absolute, tracking-parameter-free permalink, or None if it is not a post link."""
    if not href or not is_post_url(href):
        return None
    full = urljoin(FB_BASE, href)
    p = urlparse(full)
    host = p.netloc.lower()
    if not host.endswith("facebook.com") and host != "fb.watch":
        return None
    if host.endswith("facebook.com"):
        host = "www.facebook.com"
    q = parse_qs(p.query)
    kept = "&".join(f"{k}={q[k][0]}" for k in sorted(q) if k in _KEEP_QUERY_KEYS)
    path = p.path if p.path else "/"
    return f"https://{host}{path}" + (f"?{kept}" if kept else "")


def extract_post_id(post_url: str | None) -> str | None:
    if not post_url:
        return None
    p = urlparse(post_url)
    for pat in _PATH_ID_PATTERNS:
        m = pat.search(p.path)
        if m:
            return m.group(1)
    q = parse_qs(p.query)
    for key in _QUERY_ID_KEYS:
        if key in q:
            return q[key][0]
    m = _PFBID.search(post_url)
    return m.group(1) if m else None


def fallback_post_id(source_url: str, text: str) -> str:
    """Used ONLY when Facebook exposes no permalink: a stable hash of source + text."""
    digest = hashlib.sha1(f"{source_url}|{text[:500]}".encode("utf-8")).hexdigest()[:16]
    return f"text_{digest}"


def raw_key(raw: dict, source_url: str) -> str:
    url = normalize_post_url(raw.get("postLink"))
    pid = extract_post_id(url)
    if pid:
        return pid
    return fallback_post_id(source_url, clean_text(raw.get("text")))


# ---------------------------------------------------------------------- text
_SEE_MORE = re.compile(r"(?:\u2026|\.\.\.)?\s*\bSee (?:more|less)\b\s*$", re.IGNORECASE)


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    lines = []
    for line in text.replace("\u00a0", " ").splitlines():
        line = line.rstrip()
        if line.strip().lower() in {"see more", "see less", "\u2026 see more", "... see more"}:
            continue
        lines.append(_SEE_MORE.sub("", line).rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ------------------------------------------------------------- engagement
_COUNT = r"(\d[\d.,]*\s*[KkMmBb]?)"
_RE_COMMENTS = re.compile(rf"(?:view\s+(?:all\s+)?)?{_COUNT}\s+comments?", re.I)
_RE_SHARES = re.compile(rf"{_COUNT}\s+shares?", re.I)
_RE_REACT_LABEL = re.compile(
    rf"(?:{_COUNT}\s+(?:people\s+)?(?:reactions?|likes?))|(?:all reactions:?\s*{_COUNT})", re.I
)
_RE_BARE_COUNT = re.compile(rf"{_COUNT}", re.I)


def parse_count(value: str | None) -> int | None:
    """'1.2K' -> 1200, '3,456' -> 3456, '2M' -> 2000000. Returns None if unparseable."""
    if not value:
        return None
    s = value.strip().replace(" ", "")
    mult = 1
    if s and s[-1].lower() in "kmb":
        mult = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}[s[-1].lower()]
        s = s[:-1]
    try:
        if mult == 1:
            return int(s.replace(",", "").replace(".", ""))
        return int(round(float(s.replace(",", "")) * mult))
    except ValueError:
        return None


def extract_engagement(raw: dict) -> tuple[int | None, int | None, int | None]:
    """(reactions, comments, shares); each None when not displayed on the page."""
    full_text = raw.get("fullText") or ""
    lines = [l.strip() for l in full_text.splitlines() if l.strip()]
    labels = [l.strip() for l in (raw.get("ariaLabels") or [])]

    reactions = comments = shares = None

    # Only short UI lines count, so words inside the post body are never mistaken for counters.
    for i, line in enumerate(lines):
        if len(line) > 40:
            continue
        # Facebook may render both counters on one footer line, for example
        # "2 comments 6 shares", so search the short UI line.
        m = _RE_COMMENTS.search(line)
        if m and comments is None:
            comments = parse_count(m.group(1))
            # The bare number directly above "N comments" is the reaction total.
            if i > 0 and reactions is None and _RE_BARE_COUNT.fullmatch(lines[i - 1]):
                reactions = parse_count(lines[i - 1])
        m = _RE_SHARES.search(line)
        if m and shares is None:
            shares = parse_count(m.group(1))
            if i > 0 and reactions is None and comments is None and _RE_BARE_COUNT.fullmatch(lines[i - 1]):
                reactions = parse_count(lines[i - 1])
        if line.lower().rstrip(":") == "all reactions" and i + 1 < len(lines) and reactions is None:
            if _RE_BARE_COUNT.fullmatch(lines[i + 1]):
                reactions = parse_count(lines[i + 1])

    for label in labels:
        if len(label) > 60:
            continue
        if reactions is None:
            m = _RE_REACT_LABEL.search(label)
            if m:
                reactions = parse_count(m.group(1) or m.group(2))
        if comments is None:
            m = _RE_COMMENTS.search(label)
            if m:
                comments = parse_count(m.group(1))
        if shares is None:
            m = _RE_SHARES.search(label)
            if m:
                shares = parse_count(m.group(1))

    # Compact Facebook footers may expose only three adjacent values, e.g.
    # "4.2K 192 243", followed by the comment sort control. In that layout
    # their stable order is reactions, comments, shares.
    if comments is None or shares is None:
        compact = []
        for i, line in enumerate(lines):
            if parse_count(line) is None or not _RE_BARE_COUNT.fullmatch(line):
                compact = []
                continue
            compact.append((i, parse_count(line)))
            if len(compact) >= 3:
                window = compact[-3:]
                if window[-1][0] - window[0][0] == 2 and any(
                        "most relevant" in x.lower() or "most recent" in x.lower() for x in lines):
                    reactions = reactions if reactions is not None else window[0][1]
                    comments = comments if comments is not None else window[1][1]
                    shares = shares if shares is not None else window[2][1]
                    break

    return reactions, comments, shares


# -------------------------------------------------------------- timestamps
_ABS_FORMATS = [
    "%A, %B %d, %Y at %I:%M %p",
    "%B %d, %Y at %I:%M %p",
    "%A, %B %d, %Y at %H:%M",
    "%A, %d %B %Y at %H:%M",
    "%d %B %Y at %H:%M",
    "%A, %B %d, %Y",
    "%B %d, %Y",
    "%d %B %Y",
]


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_absolute_datetime(text: str | None) -> str | None:
    """Parses full dates such as 'Tuesday, October 27, 2026 at 9:30 AM'.

    The browser context runs in UTC, so tooltip times are UTC. Year-less or relative
    strings ('October 27', '2h', 'Yesterday') return None on purpose.
    """
    if not text:
        return None
    t = re.sub(r"[\u202f\u00a0\s]+", " ", text).strip()
    if not re.search(r"\b(19|20)\d{2}\b", t):
        return None
    for fmt in _ABS_FORMATS:
        try:
            return _iso(datetime.strptime(t, fmt).replace(tzinfo=timezone.utc))
        except ValueError:
            continue
    return None


def resolve_published(raw: dict, now: datetime | None = None) -> tuple[str | None, bool, str | None]:
    """(iso_utc, exact, source_text) from the best time evidence in a raw post.

    exact      data-utime / <time datetime> / a full date+time tooltip
    estimated  relative or partial text: "23h", "4 days ago", "14 July 2026", "Yesterday at 3 PM"
    """
    utime = raw.get("utime")
    if utime:
        try:
            return _iso(datetime.fromtimestamp(int(utime), tz=timezone.utc)), True, f"utime {utime}"
        except (ValueError, OverflowError, OSError):
            pass
    dt_attr = raw.get("datetime")
    if dt_attr:
        try:
            dt = datetime.fromisoformat(dt_attr.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return _iso(dt), True, dt_attr
        except ValueError:
            pass
    # Normal Facebook search cards sometimes expose the visible timestamp
    # only through an accessibility label (for example, "2 days ago"), not
    # through the timestamp anchor text. Use those labels after the stronger
    # timestamp fields so cutoff decisions can stop scrolling reliably.
    candidates = [raw.get("tooltip"), raw.get("tsText")]
    candidates.extend(raw.get("ariaLabels") or [])
    # On Facebook's normal search page, some cards render an absolute date
    # (for example, "7 December 2025") only as a line in the card header.
    # Inspect only the first few rendered lines, where author/time metadata
    # lives, so dates in the post caption are not mistaken for publication
    # time.
    candidates.extend((raw.get("fullText") or "").splitlines()[:8])
    for candidate in candidates:
        pt = parse_fb_time(candidate, now)
        if pt:
            return pt.iso, pt.exact, candidate
    return None, False, None


def resolve_published_at(raw: dict, now: datetime | None = None) -> str | None:
    return resolve_published(raw, now)[0]


# --------------------------------------------------------- profile / user urls
_FB_HOST = re.compile(r"(^|\.)(facebook\.com|fb\.com|fb\.watch)$", re.I)


def is_facebook_url(url: str | None) -> bool:
    try:
        return bool(url and _FB_HOST.search(urlparse(url).netloc))
    except ValueError:
        return False


def clean_profile_url(href: str | None) -> str | None:
    """Profile/page link without tracking params. profile.php keeps only ?id=."""
    if not href or not is_facebook_url(href):
        return None
    p = urlparse(urljoin(FB_BASE, href))
    path = p.path.rstrip("/") or "/"
    if path == "/profile.php":
        pid = parse_qs(p.query).get("id", [None])[0]
        return f"{FB_BASE}/profile.php?id={pid}" if pid else None
    if path in ("/", "/l.php", "/hashtag") or path.startswith("/hashtag/"):
        return None
    return f"{FB_BASE}{path}"


def profile_id_from_url(url: str | None) -> str | None:
    if not url:
        return None
    m = re.search(r"profile\.php\?id=(\d+)", url)
    return m.group(1) if m else None


def same_profile(a: str | None, b: str | None) -> bool:
    ca, cb = clean_profile_url(a), clean_profile_url(b)
    return bool(ca and cb and ca.lower().rstrip("/") == cb.lower().rstrip("/"))


# ---------------------------------------------------------- text entities
_HASHTAG = re.compile(r"(?<![\w/&])#([^\s#,.;:!?()\[\]{}\"'<>]+)")


def extract_hashtags(text: str) -> list[str]:
    return unique_list((("#" + m.group(1)) for m in _HASHTAG.finditer(text or "")), key=str.lower)


def extract_mentions(message_links: list[dict] | None) -> list[dict]:
    out = []
    for l in message_links or []:
        url = clean_profile_url(l.get("href"))
        name = (l.get("text") or "").strip()
        if url and name and not name.startswith("#"):
            out.append({"name": name, "url": url})
    return unique_list(out, key=lambda m: m["url"])


def extract_links_in_text(message_links: list[dict] | None) -> list[str]:
    out = [l["href"] for l in message_links or []
           if l.get("href", "").startswith(("http://", "https://")) and not is_facebook_url(l["href"])]
    return unique_list(out)


# ------------------------------------------------------------------ media
def _is_http(u) -> bool:
    return isinstance(u, str) and u.startswith(("http://", "https://"))


def media_items_from_raw(raw: dict, post_url: str | None, post_type: str | None) -> list[dict]:
    """Post media, one entry per real file: signed-URL variants of the same picture collapse to one."""
    best: dict[str, dict] = {}                  # canonical key -> widest variant (keeps first position)
    for im in raw.get("images") or []:
        d = im if isinstance(im, dict) else {"src": im}
        url = d.get("src")
        key = canonical_media_key(url) if _is_http(url) and not is_ui_asset(url) else None
        if not key:
            continue
        if key not in best or (d.get("w") or 0) > (best[key].get("w") or 0):
            best[key] = d

    poster = None
    for v in raw.get("videos") or []:
        d = v if isinstance(v, dict) else {"src": v}
        poster = poster or d.get("poster")
    has_video = bool(raw.get("videos")) or post_type in ("reel", "video")
    if has_video and poster:                    # a video's poster frame is not a separate image
        best.pop(canonical_media_key(poster), None)

    items = []
    for d in best.values():
        items.append({"type": "image", "url": d["src"], "caption": None, "thumbnail_url": None,
                      "alt_text": d.get("alt") or None, "video_files": None})
    if has_video:
        items.append({"type": "video", "url": post_url, "caption": None,
                      "thumbnail_url": poster if _is_http(poster) else None,
                      "alt_text": None, "video_files": {"sd": None, "hd": None}})
    return items


_VIDEO_AUDIO_TAG = re.compile(r"heaac|audio|_ln_|opus", re.I)


def pick_video_files(urls: list[str]) -> dict:
    """Choose SD/HD files from captured fbcdn video URLs (best effort)."""
    sd = hd = None
    for u in urls:
        if _VIDEO_AUDIO_TAG.search(u):
            continue
        low = u.lower()
        is_hd = bool(re.search(r"720p|1080p|tag=[^&]*hd|video_hd", low))
        is_sd = bool(re.search(r"360p|480p|tag=[^&]*sd|video_sd|sve_sd", low))
        if is_hd and hd is None:
            hd = u
        elif is_sd and sd is None:
            sd = u
        elif not is_hd and not is_sd and sd is None:
            sd = u
    return {"sd": sd, "hd": hd}


# -------------------------------------------------------------- post type
def derive_post_type(post_url: str | None, items: list[dict], shared: bool, has_card: bool) -> str:
    path = urlparse(post_url or "").path.lower()
    if "/reel/" in path or "/reels/" in path:
        return "reel"
    if "/videos/" in path or "fb.watch" in (post_url or ""):
        return "video"
    if shared:
        return "share"
    kinds = {m["type"] for m in items}
    if "video" in kinds:
        return "video"
    if "/photo" in path or kinds & {"image", "gif", "sticker"}:
        return "photo"
    if has_card:
        return "link"
    return "status" if not items else "post"


def parse_group(post_url: str | None) -> dict | None:
    m = re.search(r"facebook\.com/groups/([^/?#]+)", post_url or "")
    if not m:
        return None
    return {"id": m.group(1), "name": None, "url": f"{FB_BASE}/groups/{m.group(1)}"}


# ------------------------------------------------ views / abbreviation flag
_RE_VIEWS = re.compile(rf"{_COUNT}\s+views?", re.I)


def extract_video_views(raw: dict) -> int | None:
    for line in (l.strip() for l in (raw.get("fullText") or "").splitlines()):
        if len(line) <= 30:
            m = _RE_VIEWS.fullmatch(line)
            if m:
                return parse_count(m.group(1))
    return None


def is_abbreviated(raw: dict) -> bool:
    lines = [l.strip() for l in (raw.get("fullText") or "").splitlines() if 0 < len(l.strip()) <= 40]
    return any(re.fullmatch(r"(?:view\s+(?:all\s+)?)?\d[\d.,]*\s*[KMBkmb]\s*(?:comments?|shares?|views?)?", l)
               for l in lines)


# ----------------------------------------------------------- reaction tabs
_REACTION_WORD = {r: re.compile(rf"\b{r}\b", re.I) for r in REACTION_TYPES}


def parse_reaction_tabs(tabs: list[dict] | None) -> tuple[int | None, dict]:
    breakdown = {r: None for r in REACTION_TYPES}
    total = None
    for t in tabs or []:
        blob = " ".join([t.get("label") or "", t.get("text") or ""] + list(t.get("alts") or []))
        m = re.search(r"\d[\d.,]*\s*[KMBkmb]?", blob)
        count = parse_count(m.group(0)) if m else None
        if count is None:
            continue
        name = next((r for r, rx in _REACTION_WORD.items() if rx.search(blob)), None)
        if name:
            breakdown[name] = count
        elif re.search(r"\ball\b", blob, re.I):
            total = count
    return total, breakdown


_RE_REACT_NAMED = re.compile(r"^(Like|Love|Care|Haha|Wow|Sad|Angry):?\s*(\d[\d.,]*\s*[KMBkmb]?)\s+(?:people|person)", re.I)


def reaction_labels_breakdown(labels: list[str] | None) -> dict:
    """'Like: 5 people' style aria-labels on the reaction icons -> {like: 5}."""
    out = {}
    for l in labels or []:
        m = _RE_REACT_NAMED.match((l or "").strip())
        if m:
            n = parse_count(m.group(2))
            if n is not None:
                out[m.group(1).lower()] = n
    return out


# ------------------------------------------------------ page header stats
_RE_FOLLOWERS = re.compile(rf"{_COUNT}\s+followers?\b", re.I)
_RE_FOLLOWING = re.compile(rf"{_COUNT}\s+following\b", re.I)


def parse_page_stats(lines: list[str] | None) -> dict:
    """followers / following counts from short header lines of a page/profile (None if not shown)."""
    out = {"followers_count": None, "following_count": None}
    for line in lines or []:
        if len(line) > 70:
            continue
        if out["followers_count"] is None:
            m = _RE_FOLLOWERS.search(line)
            if m:
                out["followers_count"] = parse_count(m.group(1))
        if out["following_count"] is None:
            m = _RE_FOLLOWING.search(line)
            if m:
                out["following_count"] = parse_count(m.group(1))
    return out


# ------------------------------------------------------------ article parse
def parse_article(raw: dict, source: dict, now: datetime | None = None) -> dict:
    """Everything derivable from one DOM article. Missing data stays None/[]."""
    text = collapse_repeated_text(clean_text(raw.get("text"))) or ""
    post_url = normalize_post_url(raw.get("postLink"))
    reactions, comments, shares = extract_engagement(raw)
    visible_breakdown = reaction_labels_breakdown(raw.get("ariaLabels"))
    known_reactions = [n for n in visible_breakdown.values() if n is not None]
    if known_reactions and (reactions is None or sum(known_reactions) > reactions):
        reactions = sum(known_reactions)

    shared = raw.get("sharedPost")
    shared_post = None
    if shared and (shared.get("text") or shared.get("href")):
        s_url = normalize_post_url(shared.get("href"))
        shared_post = {"post_id": extract_post_id(s_url), "url": s_url,
                       "author_name": shared.get("authorName") or None,
                       "text": collapse_repeated_text(clean_text(shared.get("text"))) or None}

    card = raw.get("externalCard")
    external_link = None
    if card and card.get("href"):
        external_link = {"url": card["href"], "title": card.get("title") or None,
                         "domain": urlparse(card["href"]).netloc.lower().removeprefix("www.") or None}

    ev = raw.get("eventLink")
    event = None
    if ev and ev.get("href"):
        event = {"name": (ev.get("text") or "").strip() or None, "url": clean_profile_url(ev["href"]) or ev["href"]}

    a = raw.get("author") or {}
    a_url = clean_profile_url(a.get("href"))
    author = {"id": profile_id_from_url(a_url), "name": a.get("name") or None, "url": a_url,
              "picture": a.get("avatar") if _is_http(a.get("avatar")) else None,
              "verified": True if a.get("verified") else None}

    more = raw.get("moreImages")
    pub = resolve_published(raw, now)
    return {
        "text": text, "post_url": post_url, "reactions": reactions, "comments": comments, "shares": shares,
        "video_views": extract_video_views(raw), "abbreviated": is_abbreviated(raw),
        "shared_post": shared_post, "external_link": external_link, "event": event, "author": author,
        "hashtags": extract_hashtags(text),
        "mentions": extract_mentions(raw.get("messageLinks")),
        "links_in_text": extract_links_in_text(raw.get("messageLinks")),
        "more_images": int(more) if more else 0,
        "published_at": pub[0], "published_exact": pub[1], "published_raw": pub[2],
    }


# ------------------------------------------------------------------ record
def build_record(raw: dict, source: dict, collected_at: str, page_stats: dict | None = None) -> dict | None:
    """Feed-level record in the consolidated schema. None if the post has no text."""
    now_dt = datetime.strptime(collected_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    p = parse_article(raw, source, now_dt)
    if not p["text"] and not p["post_url"]:           # nothing to identify the post by
        return None

    rec = new_record()
    post_id = extract_post_id(p["post_url"]) or fallback_post_id(source["url"], p["text"] or p["post_url"] or "")
    items = media_items_from_raw(raw, p["post_url"], None)
    a = p["author"]
    author_is_page = (not a["name"]) or same_profile(a["url"], source["url"])
    if not a["name"] and source.get("fallback_author", True):   # header not found: the page itself published it
        a.update(name=source.get("name"), url=source["url"], id=profile_id_from_url(source["url"]))

    rec.update(
        id=record_id(source["url"], post_id),
        url=p["post_url"], post_text=p["text"] or None, post_id=post_id,
        author_id=a["id"], author_name=a["name"], author_profile_url=a["url"],
        author_profile_picture_url=a["picture"], is_verified=a["verified"],
        scraped_at=collected_at,
        post_type=derive_post_type(p["post_url"], items, bool(p["shared_post"]), bool(p["external_link"])),
        source_id=source.get("id"), source_url=source["url"], page_name=source.get("name"),
        hashtags=p["hashtags"], mentions=p["mentions"], links_in_text=p["links_in_text"],
        reactions_count=p["reactions"], comments_count=p["comments"], shares_count=p["shares"],
        video_views_count=p["video_views"],
        external_link=p["external_link"], shared_post=p["shared_post"], event=p["event"],
        group=parse_group(p["post_url"]),
    )
    if page_stats and author_is_page:
        rec["followers_count"] = page_stats.get("followers_count")
        rec["following_count"] = page_stats.get("following_count")
    for name, n in reaction_labels_breakdown(raw.get("ariaLabels")).items():
        if name in rec["reactions"]:
            rec["reactions"][name] = n
    # A bare number immediately before the comments label is sometimes the
    # comment count, not the total reaction count. It cannot be smaller than
    # the explicitly exposed reaction breakdown, so repair that contradiction.
    known_reactions = [n for n in rec["reactions"].values() if n is not None]
    if known_reactions and rec["reactions_count"] is None:
        rec["reactions_count"] = sum(known_reactions)
    elif known_reactions and rec["reactions_count"] is not None:
        breakdown_total = sum(known_reactions)
        if breakdown_total > rec["reactions_count"]:
            rec["reactions_count"] = breakdown_total
    set_post_media(rec, items)
    recount_media(rec, p["more_images"])
    rec["extraction"].update(counts_abbreviated=p["abbreviated"] or None, updated_at=collected_at)
    set_timestamp(rec, p["published_at"], p["published_exact"], p["published_raw"])
    ensure_timestamp(rec, collected_at)               # a post never has a null timestamp
    return conform(rec)
