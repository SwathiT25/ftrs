"""TikTok keyword scraper (headless) built on davidteather/TikTok-Api.

Features: keyword groups from keywords.json, last-24h filter, persistent
de-duplication, JSON output per run, monthly log files.
"""
import argparse
import asyncio
import json
import logging
import os
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv
try:
    from TikTokApi import TikTokApi
except ImportError:
    TikTokApi = None

BASE = Path(__file__).parent
load_dotenv(BASE / ".env")
CFG = json.loads((BASE / "config.json").read_text(encoding="utf-8-sig"))

LOG_DIR = BASE / CFG["log_dir"]
OUT_DIR = BASE / CFG["output_dir"]
SEEN_FILE = BASE / CFG["seen_ids_file"]
for d in (LOG_DIR, OUT_DIR, SEEN_FILE.parent):
    d.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- logging
class MonthlyFileHandler(logging.Handler):
    """Writes to logs/scraper_YYYY-MM.log; rolls over automatically each month."""

    def emit(self, record):
        try:
            path = LOG_DIR / f"scraper_{datetime.now():%Y-%m}.log"
            with open(path, "a", encoding="utf-8") as f:
                f.write(self.format(record) + "\n")
        except Exception:
            self.handleError(record)


fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s")
log = logging.getLogger("tiktok")
log.setLevel(logging.INFO)
for h in (MonthlyFileHandler(), logging.StreamHandler()):
    h.setFormatter(fmt)
    log.addHandler(h)


# ---------------------------------------------------------------- dedup store
def load_seen() -> set:
    if SEEN_FILE.exists():
        try:
            return set(json.loads(SEEN_FILE.read_text(encoding="utf-8")))
        except Exception:
            log.warning("seen_ids file corrupted, starting fresh")
    return set()


def save_seen(seen: set):
    SEEN_FILE.write_text(json.dumps(sorted(seen)), encoding="utf-8")


# ---------------------------------------------------------------- helpers
def load_keywords(limit=None, group=None):
    """Accepts one or more files. Each file is either
    - a dict {group: [keywords]}  or
    - a list of {"keyword": ..., "enabled": true, "group": optional} / plain strings.
    Keywords are merged and de-duplicated (case-insensitive)."""
    files = CFG["keywords_file"]
    if isinstance(files, str):
        files = [files]
    pairs = []
    for f in files:
        path = BASE / f
        if not path.exists():
            log.warning(f"keywords file not found, skipping: {f}")
            continue
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            for g, kws in data.items():
                pairs += [(g, k) for k in kws]
        else:
            for e in data:
                if isinstance(e, str):
                    pairs.append(("extra", e))
                elif isinstance(e, dict) and e.get("enabled", True) and e.get("keyword"):
                    pairs.append((e.get("group", "extra"), e["keyword"]))
    if group:
        pairs = [(g, k) for g, k in pairs if g == group]
    seen, out = set(), []
    for g, k in pairs:
        key = k.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append((g, k.strip()))
    return out[:limit] if limit else out


IST = timezone(timedelta(minutes=CFG.get("local_utc_offset_minutes", 330)))  # India time by default


def _get(d, *path):
    """Safe nested lookup: _get(item, 'author', 'uniqueId')."""
    for k in path:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def _first(*vals):
    for v in vals:
        if v not in (None, ""):
            return v
    return None


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def to_record(d: dict, group: str, keyword: str):
    """Field names follow the attribute table exactly. Fields TikTok does not send stay null."""
    author = d.get("author")
    if not isinstance(author, dict):
        author = {"uniqueId": author}
    astats = _first(d.get("authorStatsV2"), d.get("authorStats"), _get(d, "author", "stats")) or {}
    st2 = d.get("statsV2") or {}
    st = d.get("stats") or {}
    music = d.get("music") or {}

    uname = author.get("uniqueId")
    vid = str(d.get("id"))
    ts = int(d.get("createTime", 0))
    created = datetime.fromtimestamp(ts, tz=timezone.utc)
    url = f"https://www.tiktok.com/@{uname}/video/{vid}" if uname else None

    verified = author.get("verified")
    comment_status = d.get("itemCommentStatus")
    return {
        "post_id": vid,
        "keyword": keyword,
        "create_time": created.isoformat(),
        "create_time_local": created.astimezone(IST).isoformat(),
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "desc": d.get("desc", ""),
        "author_username": uname,
        "author_nickname": author.get("nickname"),
        "author_followers": _num(_first(astats.get("followerCount"))),
        "play_count": _num(_first(st2.get("playCount"), st.get("playCount"))),
        "digg_count": _num(_first(st2.get("diggCount"), st.get("diggCount"))),
        "comment_count": _num(_first(st2.get("commentCount"), st.get("commentCount"))),
        "share_count": _num(_first(st2.get("shareCount"), st.get("shareCount"))),
        "collect_count": _num(_first(st2.get("collectCount"), st.get("collectCount"))),
        "music_title": music.get("title"),
        "music_author": music.get("authorName"),
        "video_url": url,
        "region": _first(d.get("locationCreated"), d.get("region")),
        "share_url": _first(d.get("shareUrl"), url),
        "desc_language": d.get("textLanguage"),
        "author_uid": author.get("id"),
        "author_following_count": _num(_first(astats.get("followingCount"))),
        "author_verification_type": None if verified is None else ("verified" if verified else "not verified"),
        "author_signature": author.get("signature"),
        "author_region": _first(author.get("region"), author.get("country")),
        "download_count": _num(_first(st2.get("downloadCount"), st.get("downloadCount"))),
        "forward_count": _num(_first(st2.get("forwardCount"), st.get("forwardCount"))),
        "repost_count": _num(_first(st2.get("repostCount"), st.get("repostCount"))),
        "is_delete": None,
        "is_prohibited": None,
        "private_status": d.get("privateItem"),
        "allow_comment": None if comment_status is None else comment_status == 0,
        "allow_share": d.get("shareEnabled"),
        # extra fields (not in the attribute table)
        "hashtags": [t.get("hashtagName") for t in d.get("textExtra", []) or [] if t.get("hashtagName")],
        "group": group,
        "created_ts": ts,
    }


async def fetch_keyword(api, kw: str, count: int):
    """Try keyword video search; fall back to hashtag feed."""
    videos = []
    try:
        async for v in api.search.search_type(kw, "item", count=count):
            videos.append(v.as_dict)
    except Exception as e:
        log.warning(f"search failed for '{kw}': {type(e).__name__}: {e}")
    if not videos and CFG["use_hashtag_fallback"]:
        tag = re.sub(r"[^a-z0-9]", "", kw.lower())
        if tag:
            try:
                async for v in api.hashtag(name=tag).videos(count=count):
                    videos.append(v.as_dict)
                log.info(f"hashtag fallback #{tag}: {len(videos)} videos")
            except Exception as e:
                log.warning(f"hashtag fallback failed for '#{tag}': {type(e).__name__}: {e}")
    return videos


# ---------------------------------------------------------------- main
async def main(args):
    pairs = load_keywords(args.limit_keywords, args.group)
    hours = args.hours or CFG["hours_back"]
    cutoff = int((datetime.now(timezone.utc) - timedelta(hours=hours)).timestamp())
    seen = load_seen()
    new_records, run_ids = [], set()
    stats = {"keywords": len(pairs), "fetched": 0, "too_old": 0, "duplicates": 0, "new": 0, "errors": 0}

    ms_token = os.environ.get("MS_TOKEN") or None
    proxy = os.environ.get("PROXY") or None
    log.info(f"=== run start | {len(pairs)} keywords | last {hours}h | headless={CFG['headless']} ===")
    if not ms_token:
        log.warning("MS_TOKEN not set - results may be empty/blocked. See README.")

    session_kwargs = dict(
        ms_tokens=[ms_token] if ms_token else None,
        num_sessions=CFG["num_sessions"],
        sleep_after=CFG["sleep_after_session"],
        browser=CFG["browser"],
        headless=CFG["headless"],
        timeout=CFG.get("session_timeout_ms", 120000),
        suppress_resource_load_types=CFG.get("suppress_resources", ["image", "media", "font"]),
    )
    if proxy:
        session_kwargs["proxies"] = [proxy]

    async with TikTokApi() as api:
        for attempt in range(1, 4):
            try:
                await api.create_sessions(**session_kwargs)
                break
            except TypeError as e:
                log.warning(f"option not supported by this TikTokApi version, retrying without it: {e}")
                session_kwargs.pop("timeout", None)
                session_kwargs.pop("suppress_resource_load_types", None)
            except Exception as e:
                log.error(f"session attempt {attempt}/3 failed: {e}")
                if attempt == 3:
                    raise
                await asyncio.sleep(10)
        for i, (group, kw) in enumerate(pairs, 1):
            log.info(f"[{i}/{len(pairs)}] ({group}) '{kw}'")
            videos = []
            for attempt in range(CFG["max_retries"] + 1):
                try:
                    videos = await fetch_keyword(api, kw, CFG["videos_per_keyword"])
                    break
                except Exception as e:
                    stats["errors"] += 1
                    log.error(f"attempt {attempt+1} failed: {e}")
                    await asyncio.sleep(5 * (attempt + 1))
            stats["fetched"] += len(videos)
            for d in videos:
                try:
                    rec = to_record(d, group, kw)
                except Exception as e:
                    log.error(f"parse error: {e}")
                    continue
                if rec["created_ts"] < cutoff:
                    stats["too_old"] += 1
                elif rec["post_id"] in seen or rec["post_id"] in run_ids:
                    stats["duplicates"] += 1
                else:
                    run_ids.add(rec["post_id"])
                    new_records.append(rec)
                    stats["new"] += 1
            await asyncio.sleep(random.uniform(*CFG["delay_between_keywords"]))

    seen |= run_ids
    save_seen(seen)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    out = OUT_DIR / f"tiktok_{ts}.json"
    payload = {
        "run_at_utc": datetime.now(timezone.utc).isoformat(),
        "window_hours": hours,
        "summary": stats,
        "videos": sorted(new_records, key=lambda r: r["created_ts"], reverse=True),
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info(f"=== run done | {stats} | saved {out.name} ===")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--limit-keywords", type=int, help="only first N keywords (testing)")
    p.add_argument("--group", help="only this group name from keywords.json")
    p.add_argument("--hours", type=int, help="override time window (default 24)")
    asyncio.run(main(p.parse_args()))