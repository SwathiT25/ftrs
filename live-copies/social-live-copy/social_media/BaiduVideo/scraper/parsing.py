"""Turn raw page data (captured JSON blobs + DOM card text) into video items.

No Playwright import here, so this is unit-testable.

Item = {"title","url","author","duration","views","time_raw","time","snippet","source"}
  time = utils.date_parser.ParsedDate | None   (naive UTC)

Why this differs from the first version of the monitor
-------------------------------------------------------
* A Haokan card's text is:   duration / TITLE / "发布时间：3小时前播放量：105次播放" / "视频作者：xxx".
  The old code looked for "any short line that contains a time word", so a
  headline such as "联合早报今天报道" ("... reports today") was read as the publish
  time and the metadata line became the title.  Result: 6-month-old videos
  passed the 24h filter.  Now the publish time comes ONLY from the
  "发布时间：" line (or a line that is *entirely* a time expression), via the
  anchored parser in utils/date_parser.py.
* The same video arrives twice (captured JSON + DOM); the two are merged so the
  JSON's time and the DOM's author/views end up on one item.
"""
import re
from urllib.parse import parse_qs, urlparse

from utils.common import to_number
from utils.date_parser import parse_published

_DUR = re.compile(r"^\d{1,2}:\d{2}(:\d{2})?$")
_TAG = re.compile(r"<[^>]+>")
_META_TIME = re.compile(r"^发布时间\s*[:：]\s*(.*?)\s*(?:播放量\s*[:：].*)?$")
_META_VIEWS = re.compile(r"播放量\s*[:：]?\s*([\d.,]+\s*[万亿]?)")
_AUTHOR = re.compile(r"^视频作者\s*[:：]\s*(.*)$")
_SEPARATORS = re.compile(r"\s*[·|｜•]\s*")

VID_KEYS = ("vid", "video_id", "videoId")
URL_KEYS = ("url", "link", "play_url", "playUrl", "video_url", "vurl", "share_url")
TIME_KEYS = ("publish_time", "publishTime", "pub_time", "pubTime", "ptime", "create_time",
             "createTime", "ctime", "time", "date", "publish_time_str", "pubdate")
AUTHOR_KEYS = ("author", "author_name", "authorName", "nickname", "uname", "app_name", "source", "name")
DUR_KEYS = ("duration", "duration_str", "play_time", "video_duration")
VIEW_KEYS = ("playcnt", "play_cnt", "playCount", "view_count", "viewCount", "read_num")


def clean(s):
    return re.sub(r"\s+", " ", _TAG.sub("", s or "")).strip()


def canon_url(url):
    """Haokan links carry tracking params; the vid is the identity."""
    try:
        p = urlparse(url)
        q = parse_qs(p.query)
        if "haokan.baidu.com" in p.netloc and q.get("vid"):
            return f"https://haokan.baidu.com/v?vid={q['vid'][0]}"
    except Exception:
        pass
    return (url or "").split("#")[0]


def parse_time(raw, reference=None):
    """Anchored parse of one time string (or epoch).  None if it is not *just* a time."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, str) and raw.strip().isdigit() and len(raw.strip()) >= 10:
        raw = int(raw.strip())
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw < 1e9:
        return None          # a duration in seconds, not an epoch
    return parse_published(raw, reference=reference)


def find_time_in_lines(lines, reference=None):
    """Baidu-tab cards: first short line that is ENTIRELY a time expression
    (optionally "source · time").  Headlines that merely contain 今天 never match."""
    for ln in lines:
        if len(ln) > 40:
            continue
        for cand in [ln, *[s for s in _SEPARATORS.split(ln) if s]]:
            m = _META_TIME.match(cand)
            cand = m.group(1) if m else cand
            parsed = parse_time(cand, reference)
            if parsed:
                return cand, parsed
    return "", None


def _first(d, keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def walk_json(obj, out, reference=None, depth=0):
    """Collect video-looking dicts from a captured JSON response."""
    if depth > 12:
        return
    if isinstance(obj, dict):
        title = obj.get("title")
        if isinstance(title, str) and len(clean(title)) >= 2:
            vid = _first(obj, VID_KEYS)
            url = _first(obj, URL_KEYS)
            link = None
            if vid and re.fullmatch(r"[\w-]{6,}", str(vid)):
                link = f"https://haokan.baidu.com/v?vid={vid}"
            elif isinstance(url, str) and url.startswith("http"):
                link = url
            if link:
                raw, parsed = "", None
                for k in TIME_KEYS:
                    if k in obj and obj[k] not in (None, ""):
                        parsed = parse_time(obj[k], reference)
                        if parsed:
                            raw = str(obj[k])
                            break
                author = _first(obj, AUTHOR_KEYS)
                dur = _first(obj, DUR_KEYS)
                views = _first(obj, VIEW_KEYS)
                out.append({"title": clean(title), "url": link,
                            "author": clean(author) if isinstance(author, str) else "",
                            "duration": str(dur) if dur and _DUR.match(str(dur)) else "",
                            "views": to_number(views), "time_raw": raw, "time": parsed,
                            "snippet": ""})
        for v in obj.values():
            walk_json(v, out, reference, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            walk_json(v, out, reference, depth + 1)


def items_from_dom(rows, reference=None):
    """rows = [{"href","title","text"}] from the page's JS extractor."""
    items = []
    for r in rows:
        lines = [l.strip() for l in (r.get("text") or "").split("\n") if l.strip()]
        dur = next((l for l in lines if _DUR.match(l)), "")
        time_raw, parsed, author, views = "", None, "", None
        rest = []
        for l in lines:
            m = _META_TIME.match(l)
            if m:                                   # "发布时间：3小时前播放量：105次播放"
                time_raw, parsed = m.group(1), parse_time(m.group(1), reference)
                vm = _META_VIEWS.search(l)
                if vm:
                    views = to_number(vm.group(1))
                continue
            m = _AUTHOR.match(l)
            if m:
                author = m.group(1).strip()
                continue
            if _DUR.match(l):
                continue
            rest.append(l)

        title = clean(r.get("title") or "")
        if title.startswith("发布时间"):
            title = ""
        if not parsed:                              # Baidu tab: a line that is purely a time
            time_raw, parsed = find_time_in_lines(rest, reference)
            if time_raw:
                rest = [l for l in rest if l != time_raw and time_raw not in _SEPARATORS.split(l)]
        if not title:
            cands = [l for l in rest if len(l) <= 200]
            title = max(cands, key=len) if cands else ""
        if len(title) < 2:
            continue
        if not author:
            author = next((l for l in rest if l != title and 1 < len(l) <= 30), "")
        items.append({"title": title, "url": r["href"], "author": author, "duration": dur,
                      "views": views, "time_raw": time_raw, "time": parsed,
                      "snippet": " | ".join(lines)[:300]})
    return items


def merge_items(items):
    """Same video from JSON + DOM -> one item; first non-empty value wins per
    field (pass JSON items first: their title/time are the most reliable)."""
    merged = {}
    for it in items:
        it["url"] = canon_url(it["url"])
        prev = merged.get(it["url"])
        if prev is None:
            merged[it["url"]] = dict(it)
            continue
        for k, v in it.items():
            if prev.get(k) in (None, "", [], {}) and v not in (None, "", [], {}):
                prev[k] = v
    return list(merged.values())
