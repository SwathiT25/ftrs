"""Mine Facebook's own JSON (GraphQL responses + server-rendered page data) for EXACT metadata.

The visible page only shows rounded numbers ("1.2K"), relative times ("23h") and hides the reaction split
behind a dialog. The same page, however, carries the full data as JSON. This module reads it:

    reactions_count + like/love/care/haha/wow/sad/angry split, comments_count, shares_count,
    video views, exact creation time (epoch), video SD/HD file URLs, author id/name/picture/verified,
    per-comment exact time + commenter id/picture, page followers.

It is deliberately key-name driven (not path driven) so it survives layout changes. Everything it
cannot find stays None - nothing is invented.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone

REACTION_IDS = {
    "1635855486666999": "like", "1678524932434102": "love", "613557422527858": "care",
    "115940658764963": "haha", "478547315650144": "wow", "908563459236466": "sad", "444813342392137": "angry",
}
REACTION_NAMES = {"like": "like", "love": "love", "care": "care", "super": "care", "haha": "haha",
                  "wow": "wow", "sad": "sad", "angry": "angry"}

_SCRIPT_RE = re.compile(r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', re.S)
_INTERESTING = ("top_reactions", "creation_time", "playable_url", "legacy_fbid", "reaction_count",
                "browser_native", "follower_count", "followers_count", "video_view_count")


# ------------------------------------------------------------------ loading
def parse_blob(text: str) -> list:
    """One response body -> list of JSON values (handles 'for (;;);' prefix and newline-delimited streams)."""
    text = (text or "").strip()
    if text.startswith("for (;;);"):
        text = text[9:]
    try:
        return [json.loads(text)]
    except ValueError:
        pass
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("{", "[")):
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def objects_from(response_texts: list[str] | None = None, html: str | None = None) -> list:
    """All JSON objects worth mining from captured GraphQL bodies and the page's own <script> data."""
    objs: list = []
    for t in response_texts or []:
        if any(k in t for k in _INTERESTING):
            objs.extend(parse_blob(t))
    if html:
        for m in _SCRIPT_RE.finditer(html):
            body = m.group(1)
            if any(k in body for k in _INTERESTING):
                objs.extend(parse_blob(body))
    return objs


def walk(obj):
    """Yield every dict inside obj (iterative: Facebook payloads are deeply nested)."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)


# ------------------------------------------------------------------ helpers
def _num(v) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    if isinstance(v, str):
        s = v.strip().replace(",", "")
        return int(s) if s.isdigit() else None
    if isinstance(v, dict):
        for k in ("count", "total_count", "value"):
            if k in v:
                return _num(v[k])
    return None


def _plausible_epoch(n) -> bool:
    return isinstance(n, int) and 1_100_000_000 < n < time.time() + 86_400


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _first_key(d: dict, *keys):
    """First value found under any of keys anywhere inside d (breadth-ish)."""
    for sub in walk(d):
        for k in keys:
            if k in sub and sub[k] not in (None, "", [], {}):
                return sub[k]
    return None


def _direct_token_match(d: dict, token: str | None) -> bool:
    """True when a story/feedback object directly identifies the requested post."""
    if not token or not isinstance(d, dict):
        return False
    token = str(token)
    for key in ("id", "legacy_fbid", "post_id", "story_fbid", "photo_id", "video_id", "fbid"):
        value = d.get(key)
        if value is not None and str(value) == token:
            return True
    for key in ("permalink_url", "url", "wwwURL"):
        value = d.get(key)
        if isinstance(value, str) and token in value:
            return True
    return False


# ---------------------------------------------------------------- reactions
def reaction_breakdown(top_reactions) -> dict:
    """{like: n, love: n, ...} from a Facebook top_reactions node."""
    out: dict[str, int] = {}
    edges = top_reactions.get("edges") if isinstance(top_reactions, dict) else top_reactions
    for e in edges or []:
        if not isinstance(e, dict):
            continue
        node = e.get("node") or {}
        name = REACTION_IDS.get(str(node.get("id"))) or REACTION_NAMES.get(str(node.get("localized_name", "")).strip().lower())
        count = _num(e.get("reaction_count"))
        if count is None:
            count = _num(e.get("i18n_reaction_count"))
        if name and count is not None:
            out[name] = out.get(name, 0) + count
    return out


def _is_post_feedback(d: dict) -> bool:
    # Some Facebook layouts omit top_reactions while still returning exact
    # comment/share summaries. Comment feedback does not carry these fields.
    return any(k in d for k in ("share_count", "i18n_share_count", "comment_rendering_instance",
                                "comments_count_summary_renderer", "total_comment_count", "comment_count"))


# ------------------------------------------------------------------ the miner
def mine_post(objs: list, post_token: str | None = None) -> dict:
    """Exact metadata of the MAIN post on a post page."""
    res: dict = {"reactions_count": None, "reactions_breakdown": {}, "comments_count": None, "shares_count": None,
                 "video_views": None, "creation_time": None, "video_files": {"sd": None, "hd": None},
                 "author": None, "text": None, "comments": {}}

    feedback = None
    feedback_candidates: list[dict] = []
    story_candidates: list[dict] = []
    for o in objs:
        for d in walk(o):
            if _is_post_feedback(d):
                feedback_candidates.append(d)
            if "creation_time" in d and _plausible_epoch(d.get("creation_time")) and "legacy_fbid" not in d:
                story_candidates.append(d)
            if res["video_files"]["sd"] is None or res["video_files"]["hd"] is None:
                sd = d.get("playable_url") or d.get("browser_native_sd_url")
                hd = d.get("playable_url_quality_hd") or d.get("browser_native_hd_url")
                if isinstance(sd, str) and res["video_files"]["sd"] is None:
                    res["video_files"]["sd"] = sd
                if isinstance(hd, str) and res["video_files"]["hd"] is None:
                    res["video_files"]["hd"] = hd
            if "legacy_fbid" in d and "created_time" in d and _plausible_epoch(d.get("created_time")):
                cid = str(d["legacy_fbid"])
                if cid not in res["comments"]:
                    author = d.get("author") if isinstance(d.get("author"), dict) else {}
                    pic = (author.get("profile_picture_depth_0") or author.get("profile_picture") or {})
                    body = d.get("body") or d.get("preferred_body") or {}
                    res["comments"][cid] = {
                        "created": _iso(d["created_time"]),
                        "text": body.get("text") if isinstance(body, dict) else None,
                        "author_id": str(author["id"]) if author.get("id") else None,
                        "author_name": author.get("name"),
                        "author_url": author.get("url"),
                        "author_picture": pic.get("uri") if isinstance(pic, dict) else None,
                        "author_verified": author.get("is_verified"),
                        "reactions": _num((d.get("feedback") or {}).get("reactors")) if isinstance(d.get("feedback"), dict) else None,
                    }

    if feedback_candidates:
        # A post page can contain feedback summaries for the main post, a
        # shared story, and related/recommended items. Prefer the summary that
        # actually contains this post's permalink/id; otherwise retain the
        # first candidate as the compatibility fallback.
        if post_token:
            # Prefer an object that directly identifies this post. Matching a
            # token anywhere in a large parent object can select a container
            # holding several related stories and mix their metadata.
            feedback = next((candidate for candidate in feedback_candidates
                             if _direct_token_match(candidate, post_token)), None)
            if feedback is None:
                feedback = next(
                    (candidate for candidate in feedback_candidates
                     if post_token in json.dumps(candidate, default=str)),
                    feedback_candidates[0],
                )
        else:
            feedback = feedback_candidates[0]

    if feedback is not None:
        rc = feedback.get("reaction_count")
        res["reactions_count"] = _num(rc) if rc is not None else _num(feedback.get("i18n_reaction_count"))
        res["reactions_breakdown"] = reaction_breakdown(feedback.get("top_reactions"))
        res["shares_count"] = _num(feedback.get("share_count")) if feedback.get("share_count") is not None \
            else _num(feedback.get("i18n_share_count"))
        cc = _first_key(feedback, "total_comment_count")
        if cc is None:
            cc = feedback.get("comment_count") if feedback.get("comment_count") is not None else feedback.get("comments")
        res["comments_count"] = _num(cc)
        res["video_views"] = _num(_first_key(feedback, "video_view_count", "play_count"))

    if story_candidates:
        chosen = story_candidates[0]
        if post_token:
            direct = next((c for c in story_candidates if _direct_token_match(c, post_token)), None)
            if direct is not None:
                chosen = direct
            else:
                for c in story_candidates:
                    if post_token in json.dumps(c, default=str):
                        chosen = c
                        break
        res["creation_time"] = _iso(chosen["creation_time"])
        message = chosen.get("message")
        if isinstance(message, dict):
            message = message.get("text")
        if isinstance(message, str) and message.strip():
            res["text"] = message.strip()
        actors = chosen.get("actors")
        if not actors:
            actors = _first_key(chosen, "actors")
        if isinstance(actors, list) and actors and isinstance(actors[0], dict):
            a = actors[0]
            pic = a.get("profile_picture") or a.get("profile_picture_depth_0") or {}
            res["author"] = {"id": str(a["id"]) if a.get("id") else None, "name": a.get("name"),
                             "url": a.get("url"), "picture": pic.get("uri") if isinstance(pic, dict) else None,
                             "verified": a.get("is_verified")}
    if res["video_views"] is None:
        for o in objs:
            v = _first_key(o, "video_view_count")
            if v is not None:
                res["video_views"] = _num(v)
                break
    return res


def mine_profile_stats(objs: list) -> dict:
    """followers / following of the page being viewed (None if the page data does not contain them)."""
    out = {"followers_count": None, "following_count": None}
    for o in objs:
        for d in walk(o):
            if out["followers_count"] is None:
                for k in ("follower_count", "followers_count"):
                    if k in d and _num(d[k]) is not None:
                        out["followers_count"] = _num(d[k])
            if out["following_count"] is None and "following_count" in d and _num(d["following_count"]) is not None:
                out["following_count"] = _num(d["following_count"])
    return out


def search_raw_posts(objs: list) -> list[dict]:
    """Extract search-result posts from Facebook's own feed JSON.

    The visible search DOM frequently combines several shared posts into one
    wrapper and omits the permalink. The same response contains one story
    object per result with its full message, permalink, creation time and
    media metadata. Merge those fragments by URL before handing them to the
    normal parser.
    """
    records: dict[str, dict] = {}

    def url_of(d: dict) -> str | None:
        for key in ("permalink_url", "url", "wwwURL"):
            value = d.get(key)
            if isinstance(value, str) and "facebook.com" in value and "/search/" not in value:
                if any(x in value for x in ("/posts/", "/permalink", "/reel/", "/reels/", "/videos/", "/photo/", "fbid=")):
                    return value.replace("\\/", "/")
        return None

    def ensure(url: str) -> dict:
        clean = re.sub(r"[?#].*$", "", url).rstrip("/").lower()
        m = re.search(r"/(?:posts|permalink)/([a-z0-9_.-]+)$", clean)
        key = f"post:{m.group(1)}" if m else clean
        return records.setdefault(key, {"text": "", "postLink": url, "tsText": None, "utime": None,
                                        "datetime": None, "hasTsAnchor": False,
                                        "author": {"name": None, "href": None, "avatar": None, "verified": False},
                                        "images": [], "videos": [], "messageLinks": [], "ariaLabels": [],
                                        "fullText": ""})

    def add_media(rec: dict, container) -> None:
        seen_img = {x.get("src") for x in rec["images"]}
        seen_vid = {(x.get("src"), x.get("poster")) for x in rec["videos"]}
        for d in walk(container):
            typ = str(d.get("__typename") or d.get("__isMedia") or "").lower()
            poster = d.get("first_frame_thumbnail") or d.get("thumbnail_url")
            if "video" in typ:
                item = {"src": d.get("playable_url") or d.get("browser_native_sd_url"), "poster": poster}
                key = (item["src"], item["poster"])
                if key not in seen_vid and (item["src"] or item["poster"]):
                    rec["videos"].append(item); seen_vid.add(key)
            elif "image" in typ or "photo" in typ:
                src = d.get("uri") or d.get("url") or d.get("src")
                if isinstance(src, str) and src.startswith("http") and src not in seen_img:
                    rec["images"].append({"src": src, "alt": "", "w": 0}); seen_img.add(src)
        for d in walk(container):
            for key in ("playable_url", "browser_native_sd_url"):
                src = d.get(key)
                if isinstance(src, str) and src.startswith("http") and src not in {x.get("src") for x in rec["videos"]}:
                    rec["videos"].append({"src": src, "poster": None})

    for obj in objs:
        for d in walk(obj):
            url = url_of(d)
            if not url:
                continue
            msg = d.get("message")
            text = msg.get("text") if isinstance(msg, dict) else None
            rec = ensure(url)
            if isinstance(text, str) and len(text.strip()) > len(rec["text"]):
                rec["text"] = text.strip(); rec["fullText"] = text.strip()
            epoch = d.get("creation_time")
            if _plausible_epoch(epoch):
                rec["datetime"] = _iso(epoch)
            actors = d.get("actors")
            if isinstance(actors, list) and actors and isinstance(actors[0], dict):
                a = actors[0]
                rec["author"] = {"name": a.get("name"), "href": a.get("url"), "avatar": None,
                                  "verified": bool(a.get("is_verified"))}
            if "attachments" in d:
                add_media(rec, d.get("attachments"))
    return [r for r in records.values() if r.get("text") or r.get("postLink")]


def summarize_found(m: dict) -> str:
    bits = []
    if m.get("reactions_count") is not None:
        bits.append(f"reactions={m['reactions_count']} split={m['reactions_breakdown'] or '-'}")
    for k in ("comments_count", "shares_count", "video_views", "creation_time"):
        if m.get(k) is not None:
            bits.append(f"{k}={m[k]}")
    if m.get("comments"):
        bits.append(f"comments_in_json={len(m['comments'])}")
    return ", ".join(bits) or "nothing"
