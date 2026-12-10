"""Merge data collected on a post's own page (full text, reaction split, video files, comments)."""
from __future__ import annotations

from extractor import parser
from extractor.comments import enrich_from_json, normalize_comments
from extractor.dedupe import canonical_media_key, collapse_repeated_text
from extractor.timeparse import set_timestamp
from extractor.schema import (
    REACTION_TYPES, conform, new_record, post_media, recount_media, set_post_media,
)


def _keep_highest_count(old: int | None, new: int | None) -> int | None:
    """Keep the highest known Facebook counter across feed/detail views."""
    if old is None:
        return new
    if new is None:
        return old
    return max(old, new)


def _now_dt(now: str):
    from datetime import datetime, timezone
    return datetime.strptime(now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def comments_status(comments: list[dict], displayed: int | None, truncated: bool,
                    login_wall: bool, logged_in: bool | None) -> str:
    if not comments:
        if login_wall or logged_in is False:
            return "unavailable"
        return "none" if not displayed else "unavailable"
    if truncated:
        return "partial"
    if displayed and len(comments) < displayed * 0.95:
        return "partial"
    return "complete"


def apply_detail(record: dict, detail: dict, cfg: dict, now: str) -> dict:
    ext = record["extraction"]
    for w in detail.get("warnings") or []:
        if w not in ext["warnings"]:
            ext["warnings"].append(w)
    if detail.get("login_wall"):
        # Facebook served its login page: keep every field untouched and retry this post on the next run
        ext.update(detail_page_visited=False, logged_in=False, comments_status="unavailable", updated_at=now)
        return conform(record)
    ext["detail_page_visited"] = True
    ext["logged_in"] = detail.get("logged_in")
    ext["updated_at"] = now
    # Clear the transient import error left by older runs. A successful detail
    # pass has now replaced that failed attempt.
    ext["warnings"] = [w for w in ext["warnings"] if not w.startswith("detail failed: NameError: name 'parser' is not defined")]

    items = post_media(record)
    more_images = 0
    raw = detail.get("raw")
    if raw:
        p = parser.parse_article(raw, {"name": record["page_name"], "url": record["source_url"]}, _now_dt(now))
        if len(p["text"]) > len(record["post_text"] or ""):
            record["post_text"] = p["text"]
            record["hashtags"], record["mentions"], record["links_in_text"] = (
                p["hashtags"], p["mentions"], p["links_in_text"])
        for key, val in (("reactions_count", p["reactions"]), ("comments_count", p["comments"]),
                         ("shares_count", p["shares"]), ("video_views_count", p["video_views"])):
            if val is not None:
                record[key] = _keep_highest_count(record.get(key), val)
        if p["abbreviated"]:
            ext["counts_abbreviated"] = True
        set_timestamp(record, p["published_at"], p["published_exact"], p["published_raw"])
        for key in ("external_link", "shared_post", "event"):
            if record[key] is None and p[key]:
                record[key] = p[key]
        a = p["author"]
        for field, val in (("author_id", a["id"]), ("author_name", a["name"]), ("author_profile_url", a["url"]),
                           ("author_profile_picture_url", a["picture"]), ("is_verified", a["verified"])):
            if val is not None and (record[field] is None or field == "author_profile_picture_url"):
                record[field] = val
        more_images = p["more_images"]
        items += parser.media_items_from_raw(raw, record["url"], record["post_type"])

    # ---- Facebook's own page data: exact numbers, reaction split, exact time, ids (best source)
    emb = detail.get("embedded") or {}
    if emb:
        # Facebook's embedded story object is the authoritative message on a
        # detail page.  The visible DOM can wrap the story together with
        # neighbouring feed items, which would otherwise append unrelated
        # captions to this record.
        if isinstance(emb.get("text"), str) and emb["text"].strip():
            record["post_text"] = emb["text"].strip()
            record["hashtags"] = parser.extract_hashtags(record["post_text"])
        if emb.get("creation_time"):
            set_timestamp(record, emb["creation_time"], True, "page data")
        exact_counts = False
        for key, val in (("reactions_count", emb.get("reactions_count")), ("comments_count", emb.get("comments_count")),
                         ("shares_count", emb.get("shares_count")), ("video_views_count", emb.get("video_views"))):
            if val is not None:
                record[key] = _keep_highest_count(record.get(key), val)
                exact_counts = True
        if exact_counts:
            ext["counts_abbreviated"] = False
        split = emb.get("reactions_breakdown") or {}
        for r in REACTION_TYPES:
            if r in split:
                record["reactions"][r] = split[r]
        if split and record["reactions_count"] is not None and sum(split.values()) == record["reactions_count"]:
            for r in REACTION_TYPES:                       # complete split: reactions not listed are really 0
                if record["reactions"][r] is None:
                    record["reactions"][r] = 0
        a = emb.get("author") or {}
        for field, val in (("author_id", a.get("id")), ("author_name", a.get("name")), ("author_profile_url", a.get("url")),
                           ("author_profile_picture_url", a.get("picture")), ("is_verified", a.get("verified"))):
            if val is not None and record[field] is None:
                record[field] = val

    # reaction split (like / love / care / haha / wow / sad / angry)
    total, breakdown = parser.parse_reaction_tabs(detail.get("reaction_tabs"))
    for r in REACTION_TYPES:
        if breakdown[r] is not None:
            record["reactions"][r] = breakdown[r]
    if total is not None and record["reactions_count"] is None:
        record["reactions_count"] = total

    # Keep the total consistent with explicitly exposed reaction types. Some
    # feed layouts put a comment count in the bare-number position, producing
    # impossible values such as total=154 while Like+Love=3505.
    known_reactions = [n for n in record["reactions"].values() if n is not None]
    if known_reactions and (record["reactions_count"] is None or
                            sum(known_reactions) > record["reactions_count"]):
        record["reactions_count"] = sum(known_reactions)

    # video files + thumbnail
    files = parser.pick_video_files(detail.get("video_urls") or [])
    emb_vf = (emb.get("video_files") or {}) if emb else {}
    files = {"sd": emb_vf.get("sd") or files["sd"], "hd": emb_vf.get("hd") or files["hd"]}
    if not any(m["type"] == "video" for m in items) and (files["sd"] or files["hd"]):
        items.append({"type": "video", "url": record["url"], "caption": None, "thumbnail_url": None,
                      "alt_text": None, "video_files": {"sd": None, "hd": None}})
    poster = detail.get("video_poster")
    if parser._is_http(poster):                 # the poster frame is not a separate image
        items = [m for m in items if not (m["type"] == "image" and
                                          canonical_media_key(m["url"]) == canonical_media_key(poster))]
    for m in items:
        if m["type"] == "video":
            vf = m.get("video_files") or {}
            m["video_files"] = {"sd": files["sd"] or vf.get("sd"), "hd": files["hd"] or vf.get("hd")}
            if not m.get("thumbnail_url") and parser._is_http(poster):
                m["thumbnail_url"] = poster
            break

    previous_images = record["images_count"] or 0
    set_post_media(record, items)               # de-duplicates by real file
    recount_media(record, more_images)
    record["images_count"] = max(record["images_count"] or 0, previous_images if more_images else 0) or None
    record["post_type"] = parser.derive_post_type(
        record["url"], post_media(record), bool(record["shared_post"]), bool(record["external_link"]))

    # comments (with commenter details and comment media)
    if cfg.get("collect_comments", True):
        comments = normalize_comments(detail.get("comments_raw") or [],
                                      anonymize=cfg.get("anonymize_commenters", False),
                                      max_comments=cfg.get("max_comments_per_post"),
                                      include_emoji=cfg.get("download_emojis", False), now=_now_dt(now))
        enrich_from_json(comments, emb.get("comments") if emb else None, cfg.get("anonymize_commenters", False))
        record["comments"] = comments
        ext["comments_extracted_count"] = len(comments)
        ext["comments_status"] = comments_status(
            comments, record["comments_count"], bool(detail.get("comments_truncated")),
            bool(detail.get("login_wall")), detail.get("logged_in"))
    record["post_text"] = collapse_repeated_text(record["post_text"])
    return conform(record)
