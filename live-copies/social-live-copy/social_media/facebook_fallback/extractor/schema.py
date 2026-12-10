"""Canonical record layout = schema/consolidated_facebook_metadata_schema.json (44 fields).

Attachments are PARALLEL ARRAYS aligned by index:
    attachments_type[i] / attachments_url[i] / attachments_captions[i] / media_items[i]
Internally the code works with a list of media dicts (see post_media / set_post_media).
Anything unavailable is null / [] and is never invented.
"""
from __future__ import annotations

import copy
from typing import Any

from extractor.dedupe import canonical_media_key, collapse_repeated_text, is_ui_asset, unique_list

PLATFORM = "Facebook"
REACTION_TYPES = ("like", "love", "care", "haha", "wow", "sad", "angry")
POST_TYPES = ("reel", "video", "photo", "link", "share", "status", "post")
COMMENT_STATUSES = ("not_requested", "none", "complete", "partial", "unavailable")


# ------------------------------------------------------------------ templates
def new_user() -> dict:
    return {"id": None, "name": None, "url": None, "profile_picture_url": None, "is_verified": None}


def new_media_item() -> dict:
    """Media item as used inside comments[].media (and internally for post media)."""
    return {"type": None, "url": None, "thumbnail_url": None, "alt_text": None, "video_files": None}


def new_comment() -> dict:
    return {
        "comment_id": None, "parent_comment_id": None, "is_reply": False, "depth": 0,
        "comment_url": None, "text": None, "published_at": None, "published_text": None,
        "author": new_user(), "reactions_count": None, "replies_count": None,
        "media": [], "mentions": [],
    }


def new_extraction() -> dict:
    return {"detail_page_visited": False, "logged_in": None, "comments_status": "not_requested",
            "comments_extracted_count": None, "counts_abbreviated": None, "warnings": [], "updated_at": None}


_EXTERNAL = ("url", "title", "domain")
_SHARED = ("post_id", "url", "author_name", "text")
_EVENT = ("name", "url")
_GROUP = ("id", "name", "url")
_MENTION = ("name", "url")


def new_record() -> dict:
    return {
        "id": None, "url": None, "timestamp": None, "post_text": None,
        "reactions_count": None, "reactions": {r: None for r in REACTION_TYPES},
        "comments_count": None, "shares_count": None, "post_id": None,
        "author_id": None, "author_name": None, "author_profile_url": None,
        "attachments_type": [], "attachments_url": [], "attachments_captions": [],
        "scraped_at": None, "ingested_at": None, "keywords": [],
        "is_verified": None, "followers_count": None, "following_count": None,
        "followers_list": [], "following_list": [],
        "platform": PLATFORM, "post_type": None, "source_id": None, "source_url": None, "page_name": None,
        "author_profile_picture_url": None, "hashtags": [], "mentions": [], "links_in_text": [],
        "video_views_count": None, "images_count": None, "videos_count": None,
        "media_items": [], "external_link": None, "shared_post": None, "event": None, "group": None,
        "comments": [], "matched_keyword_ids": [], "category": [],
        "extraction": new_extraction(),
    }


# ------------------------------------------------- post media <-> parallel arrays
def post_media(rec: dict) -> list[dict]:
    """Unpack the parallel arrays into a list of {type,url,caption,thumbnail_url,alt_text,video_files}."""
    arrays = [rec.get("attachments_type"), rec.get("attachments_url"),
              rec.get("attachments_captions"), rec.get("media_items")]
    n = max((len(a or []) for a in arrays), default=0)

    def at(arr, i, default=None):
        return arr[i] if arr and i < len(arr) else default

    items = []
    for i in range(n):
        mi = at(rec.get("media_items"), i, {}) or {}
        items.append({
            "type": at(rec.get("attachments_type"), i),
            "url": at(rec.get("attachments_url"), i),
            "caption": at(rec.get("attachments_captions"), i),
            "thumbnail_url": mi.get("thumbnail_url"),
            "alt_text": mi.get("alt_text"),
            "video_files": mi.get("video_files"),
        })
    return items


def dedupe_media_items(items: list[dict]) -> tuple[list[dict], int]:
    """One entry per real file (query strings ignored). Returns (unique_items, removed_count)."""
    out: list[dict] = []
    index: dict[tuple, int] = {}
    removed = 0
    for it in items:
        if is_ui_asset(it.get("url")):                 # login banner / icons are not media
            removed += 1
            continue
        ck = canonical_media_key(it.get("url"))
        key = (it.get("type"), ck) if ck else None
        if key is not None and key in index:
            removed += 1
            kept = out[index[key]]
            for f in ("thumbnail_url", "alt_text", "caption"):
                if kept.get(f) is None and it.get(f):
                    kept[f] = it[f]
            if it.get("video_files"):
                vf = kept.get("video_files") or {"sd": None, "hd": None}
                kept["video_files"] = {k: vf.get(k) or it["video_files"].get(k) for k in ("sd", "hd")}
            continue
        if key is not None:
            index[key] = len(out)
        out.append(dict(it))
    return out, removed


def set_post_media(rec: dict, items: list[dict]) -> int:
    """Write items back into the parallel arrays (de-duplicated). Returns duplicates removed."""
    unique, removed = dedupe_media_items(items)
    rec["attachments_type"] = [i.get("type") for i in unique]
    rec["attachments_url"] = [i.get("url") for i in unique]
    rec["attachments_captions"] = [i.get("caption") for i in unique]
    rec["media_items"] = [{"thumbnail_url": i.get("thumbnail_url"), "alt_text": i.get("alt_text"),
                           "video_files": i.get("video_files")} for i in unique]
    return removed


def recount_media(rec: dict, hidden_images: int = 0) -> None:
    items = post_media(rec)
    imgs = sum(1 for m in items if m["type"] in ("image", "gif", "sticker"))
    vids = sum(1 for m in items if m["type"] == "video")
    rec["images_count"] = (imgs + hidden_images) or None
    rec["videos_count"] = vids or None


# ----------------------------------------------------------------- conform/clean

_IMG_TYPES = ("image", "gif", "sticker")


def _dedupe_post_media_and_count(rec: dict, items: list[dict]) -> None:
    """Write media once per real file and fix images_count if duplicates were counted."""
    unique, removed = dedupe_media_items(items)
    set_post_media(rec, unique)
    if removed and rec.get("images_count"):
        dup_imgs = sum(m["type"] in _IMG_TYPES for m in items) - sum(m["type"] in _IMG_TYPES for m in unique)
        unique_imgs = sum(m["type"] in _IMG_TYPES for m in unique)
        rec["images_count"] = max(unique_imgs, rec["images_count"] - dup_imgs) or None


def _fill(template: Any, value: Any) -> Any:
    if isinstance(template, dict):
        if not isinstance(value, dict):
            return copy.deepcopy(template)
        return {k: _fill(t, value.get(k, copy.deepcopy(t))) for k, t in template.items()}
    return value


def _pick(d: Any, keys: tuple) -> dict | None:
    return {k: d.get(k) for k in keys} if isinstance(d, dict) else None


def conform(rec: dict) -> dict:
    """Return the record with exactly the schema's fields, in canonical order, arrays aligned."""
    out = _fill(new_record(), rec)
    out["platform"] = PLATFORM
    for key, keys in (("external_link", _EXTERNAL), ("shared_post", _SHARED), ("event", _EVENT), ("group", _GROUP)):
        out[key] = _pick(rec.get(key), keys)
    out["mentions"] = [_pick(m, _MENTION) for m in (rec.get("mentions") or []) if isinstance(m, dict)]
    comments = []
    for c in rec.get("comments") or []:
        if isinstance(c, dict):
            cc = _fill(new_comment(), c)
            cc["media"] = [_fill(new_media_item(), m) for m in (c.get("media") or []) if isinstance(m, dict)]
            cc["mentions"] = [_pick(m, _MENTION) for m in (c.get("mentions") or []) if isinstance(m, dict)]
            comments.append(cc)
    out["comments"] = comments
    _dedupe_post_media_and_count(out, post_media(rec))     # aligns the four parallel arrays, one entry per file
    return out


def clean_record(rec: dict) -> dict:
    """Remove every kind of duplicate inside one record (text, media, lists, comments)."""
    rec["post_text"] = collapse_repeated_text(rec.get("post_text"))
    for f in ("hashtags", "links_in_text", "keywords", "category"):
        rec[f] = unique_list(rec.get(f), key=lambda x: str(x).lower() if f == "hashtags" else x)
    rec["matched_keyword_ids"] = unique_list(rec.get("matched_keyword_ids"))
    rec["mentions"] = unique_list(rec.get("mentions"), key=lambda m: m.get("url") or m.get("name"))

    _dedupe_post_media_and_count(rec, post_media(rec))

    seen: set = set()
    comments = []
    for c in rec.get("comments") or []:
        sig = c.get("comment_id") or (c["author"].get("name"), c.get("text"), c.get("published_text"))
        if sig in seen:
            continue
        seen.add(sig)
        c["text"] = collapse_repeated_text(c.get("text"))
        c["media"], _ = dedupe_media_items(c.get("media") or [])
        c["mentions"] = unique_list(c.get("mentions"), key=lambda m: m.get("url") or m.get("name"))
        comments.append(c)
    rec["comments"] = comments
    return rec


# ---------------------------------------------------------------- old formats
def _from_v2_nested(rec: dict) -> dict:
    new = new_record()
    a = rec.get("author") or {}
    eng = rec.get("engagement") or {}
    att = rec.get("attachments") or {}
    media = (rec.get("media") or {}).get("items") or []
    new.update(
        id=None, url=rec.get("post_url"), timestamp=rec.get("published_at"), post_text=rec.get("post_text"),
        reactions_count=eng.get("reactions_count"),
        reactions={r: (eng.get("reactions_breakdown") or {}).get(r) for r in REACTION_TYPES},
        comments_count=eng.get("comments_count"), shares_count=eng.get("shares_count"),
        post_id=rec.get("post_id"),
        author_id=a.get("id"), author_name=a.get("name"), author_profile_url=a.get("url"),
        author_profile_picture_url=a.get("profile_picture_url"), is_verified=a.get("is_verified"),
        scraped_at=rec.get("collected_at"), ingested_at=rec.get("collected_at"),
        keywords=rec.get("matched_keywords") or [], matched_keyword_ids=rec.get("matched_keyword_ids") or [],
        category=rec.get("category") or [],
        post_type=rec.get("post_type"), source_id=rec.get("source_id"), source_url=rec.get("source_url"),
        page_name=rec.get("page_name"), hashtags=rec.get("hashtags") or [], mentions=rec.get("mentions") or [],
        links_in_text=rec.get("links_in_text") or [], video_views_count=eng.get("video_views_count"),
        images_count=(rec.get("media") or {}).get("images_count"),
        videos_count=(rec.get("media") or {}).get("videos_count"),
        external_link=att.get("external_link"), shared_post=att.get("shared_post"), event=att.get("event"),
        group=rec.get("group"), comments=rec.get("comments") or [],
        extraction=rec.get("extraction") or new_extraction(),
    )
    _dedupe_post_media_and_count(new, [{"type": m.get("type"), "url": m.get("url"), "caption": None,
                          "thumbnail_url": m.get("thumbnail_url"), "alt_text": m.get("alt_text"),
                          "video_files": m.get("video_files")} for m in media])
    return new


def _from_v1_flat(rec: dict) -> dict:
    new = new_record()
    new.update(url=rec.get("post_url"), timestamp=rec.get("published_at"), post_text=rec.get("post_text"),
               post_id=rec.get("post_id"), source_url=rec.get("source_url"), page_name=rec.get("page_name"),
               scraped_at=rec.get("collected_at"), ingested_at=rec.get("collected_at"),
               keywords=rec.get("matched_keywords") or [], category=rec.get("category") or [],
               reactions_count=rec.get("reactions"), shares_count=rec.get("shares"),
               author_name=rec.get("page_name"), author_profile_url=rec.get("source_url"))
    if isinstance(rec.get("comments"), list):
        new["comments"] = rec["comments"]
    else:
        new["comments_count"] = rec.get("comments")
    set_post_media(new, [{"type": "image", "url": u} for u in rec.get("media_urls") or []])
    recount_media(new)
    new["extraction"]["updated_at"] = rec.get("collected_at")
    return new


def upgrade_record(rec: dict) -> dict:
    """Accept v1 flat, v2 nested or current records; always return a clean, current one."""
    if rec.get("schema_version") == "2.0":
        rec = _from_v2_nested(rec)
    elif not ("keywords" in rec or "attachments_url" in rec or "scraped_at" in rec):
        rec = _from_v1_flat(rec)
    return clean_record(conform(rec))
