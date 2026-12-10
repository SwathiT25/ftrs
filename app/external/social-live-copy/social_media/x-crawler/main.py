# """x-crawler entry point.

# Usage:
#     python main.py                      # keywords + usernames + urls from config/keywords.json
#     python main.py --mode keywords      # only keyword search
#     python main.py --mode usernames     # only profiles listed under "usernames"
#     python main.py --mode urls          # only profile/post links listed under "urls"
#     python main.py --no-headless        # visible browser (needed for first manual login)
#     python main.py --refresh            # re-scrape things already stored (updates counts/media)

# Anything already stored in the DB is skipped by default.
# """
# import argparse
# import asyncio
# import json
# import logging
# import os
# import sys
# from datetime import datetime
# from pathlib import Path

# from dotenv import load_dotenv

# from crawler.browser_client import BrowserClient
# from crawler.keyword_crawler import KeywordCrawler
# from crawler.post_crawler import PostCrawler
# from crawler.profile_crawler import ProfileCrawler
# from crawler.url_parser import classify
# from processing.deduplicator import Deduplicator
# from processing.normalizer import normalize_all
# from storage.database import Database
# from storage.json_exporter import JsonExporter


# def setup_logging(log_dir: str):
#     Path(log_dir).mkdir(parents=True, exist_ok=True)
#     log_file = Path(log_dir) / f"crawl_{datetime.now():%Y%m%d_%H%M%S}.log"
#     logging.basicConfig(
#         level=logging.INFO,
#         format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
#         handlers=[logging.StreamHandler(sys.stdout),
#                   logging.FileHandler(log_file, encoding="utf-8")],
#     )


# def load_config(path: str) -> dict:
#     with open(path, encoding="utf-8") as f:
#         cfg = json.load(f)
#     cfg.setdefault("keywords", [])
#     cfg.setdefault("usernames", [])
#     cfg.setdefault("urls", [])  # profile and/or post links, mixed
#     cfg.setdefault("search_tab", "live")
#     cfg.setdefault("max_posts_per_keyword", 50)
#     cfg.setdefault("max_posts_per_profile", 100)
#     return cfg


# def split_targets(cfg: dict, mode: str, log):
#     """Turn config entries into (keywords, profile usernames, post targets)."""
#     keywords = cfg["keywords"] if mode in ("all", "keywords") else []

#     profiles, posts = {}, {}
#     entries = []
#     if mode in ("all", "usernames"):
#         entries += cfg["usernames"]          # handles; full profile links also accepted
#     if mode in ("all", "urls"):
#         entries += cfg["urls"]
#     for e in entries:
#         c = classify(e)
#         if not c:
#             log.warning("Ignoring unrecognised entry: %r", e)
#         elif c["kind"] == "profile":
#             profiles.setdefault(c["username"].lower(), c["username"])
#         else:
#             posts.setdefault(c["id"], c)
#     return keywords, list(profiles.values()), list(posts.values())


# async def run(args):
#     load_dotenv()
#     setup_logging(os.getenv("LOG_DIR", "logs"))
#     log = logging.getLogger("main")

#     cfg = load_config(args.config)
#     headless = (os.getenv("HEADLESS", "true").lower() == "true") and not args.no_headless

#     keywords, usernames, posts = split_targets(cfg, args.mode, log)
#     if not (keywords or usernames or posts):
#         log.error("Nothing to crawl. Add 'keywords', 'usernames' and/or 'urls' to %s", args.config)
#         return

#     db = Database(os.getenv("DB_PATH", "output/x_crawler.db"))
#     exporter = JsonExporter(os.getenv("OUTPUT_DIR", "output"))

#     skip_seen = not args.refresh
#     known_ids = db.get_existing_ids() if skip_seen else set()
#     known_profiles = db.get_existing_profiles() if skip_seen else set()

#     # post links we already have don't even need a page load
#     if skip_seen and posts:
#         todo = [p for p in posts if p["id"] not in known_ids]
#         if len(todo) < len(posts):
#             log.info("Skipping %d post URL(s) already scraped", len(posts) - len(todo))
#         posts = todo

#     if not (keywords or usernames or posts):
#         log.info("Everything requested is already scraped. Use --refresh to re-scrape.")
#         db.close()
#         return

#     raw_tweets, profiles = [], []
#     async with BrowserClient(
#         headless=headless,
#         state_path=os.getenv("STATE_PATH", "config/storage_state.json"),
#         auth_token=os.getenv("X_AUTH_TOKEN") or None,
#         ct0=os.getenv("X_CT0") or None,
#     ) as client:
#         if keywords:
#             kc = KeywordCrawler(client, cfg["search_tab"], cfg["max_posts_per_keyword"],
#                                 known_ids=known_ids)
#             raw_tweets += await kc.crawl(keywords)
#         if usernames:
#             pc = ProfileCrawler(client, cfg["max_posts_per_profile"],
#                                 known_ids=known_ids, known_profiles=known_profiles)
#             t, p = await pc.crawl(usernames)
#             raw_tweets += t
#             profiles += p
#         if posts:
#             raw_tweets += await PostCrawler(client).crawl(posts)

#     log.info("Raw tweets collected: %d", len(raw_tweets))

#     tweets = normalize_all(raw_tweets)
#     dedup = Deduplicator(known_ids)
#     tweets = dedup.run(tweets, skip_existing=skip_seen)

#     if tweets:
#         db.save_tweets(tweets)
#     if profiles:
#         db.save_profiles(profiles)
#     exporter.export(tweets, profiles)
#     db.close()
#     n_media = sum(len(t.get("media_urls", [])) for t in tweets)
#     log.info("Done. %d tweets (%d media URLs), %d profiles.", len(tweets), n_media, len(profiles))


# def main():
#     ap = argparse.ArgumentParser(description="X crawler")
#     ap.add_argument("--config", default="config/keywords.json")
#     ap.add_argument("--mode", choices=["all", "keywords", "usernames", "urls"], default="all")
#     ap.add_argument("--no-headless", action="store_true", help="show the browser window")
#     ap.add_argument("--refresh", action="store_true",
#                     help="re-scrape tweets/profiles already stored in the DB")
#     ap.add_argument("--only-new", action="store_true", help=argparse.SUPPRESS)  # old flag; now default
#     asyncio.run(run(ap.parse_args()))


# if __name__ == "__main__":
#     main()

# ++++++++++++++++++++++++++++ For Scrapping Replies and Media Also +++++++++++++++++++++++=

# """x-crawler entry point.

# Usage:
#     python main.py                      # keywords + usernames + urls from config/keywords.json
#     python main.py --mode keywords      # only keyword search
#     python main.py --mode usernames     # only profiles listed under "usernames"
#     python main.py --mode urls          # only profile/post links listed under "urls"
#     python main.py --no-headless        # visible browser (needed for first manual login)
#     python main.py --refresh            # re-scrape things already stored (updates counts/media)

# Anything already stored in the DB is skipped by default.
# """
# import argparse
# import asyncio
# import json
# import logging
# import os
# import sys
# from datetime import datetime
# from pathlib import Path

# from dotenv import load_dotenv

# from crawler.browser_client import BrowserClient
# from crawler.keyword_crawler import KeywordCrawler
# from crawler.post_crawler import PostCrawler
# from crawler.profile_crawler import ProfileCrawler
# from crawler.url_parser import classify
# from processing.deduplicator import Deduplicator
# from processing.normalizer import normalize_all
# from storage.database import Database
# from storage.json_exporter import JsonExporter
# from storage.media_downloader import MediaDownloader


# def setup_logging(log_dir: str):
#     Path(log_dir).mkdir(parents=True, exist_ok=True)
#     log_file = Path(log_dir) / f"crawl_{datetime.now():%Y%m%d_%H%M%S}.log"
#     logging.basicConfig(
#         level=logging.INFO,
#         format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
#         handlers=[logging.StreamHandler(sys.stdout),
#                   logging.FileHandler(log_file, encoding="utf-8")],
#     )


# def load_config(path: str) -> dict:
#     with open(path, encoding="utf-8") as f:
#         cfg = json.load(f)
#     cfg.setdefault("keywords", [])
#     cfg.setdefault("usernames", [])
#     cfg.setdefault("urls", [])  # profile and/or post links, mixed
#     cfg.setdefault("search_tab", "live")
#     cfg.setdefault("max_posts_per_keyword", 50)
#     cfg.setdefault("max_posts_per_profile", 100)
#     return cfg


# def split_targets(cfg: dict, mode: str, log):
#     """Turn config entries into (keywords, profile usernames, post targets)."""
#     keywords = cfg["keywords"] if mode in ("all", "keywords") else []

#     profiles, posts = {}, {}
#     entries = []
#     if mode in ("all", "usernames"):
#         entries += cfg["usernames"]          # handles; full profile links also accepted
#     if mode in ("all", "urls"):
#         entries += cfg["urls"]
#     for e in entries:
#         c = classify(e)
#         if not c:
#             log.warning("Ignoring unrecognised entry: %r", e)
#         elif c["kind"] == "profile":
#             profiles.setdefault(c["username"].lower(), c["username"])
#         else:
#             posts.setdefault(c["id"], c)
#     return keywords, list(profiles.values()), list(posts.values())


# async def run(args):
#     load_dotenv()
#     setup_logging(os.getenv("LOG_DIR", "logs"))
#     log = logging.getLogger("main")

#     cfg = load_config(args.config)
#     headless = (os.getenv("HEADLESS", "true").lower() == "true") and not args.no_headless

#     keywords, usernames, posts = split_targets(cfg, args.mode, log)
#     if args.post:
#         c = classify(args.post)
#         if not c or c["kind"] != "post":
#             log.error("--post needs a link to one post, e.g. https://x.com/user/status/123")
#             return
#         keywords, usernames, posts = [], [], [c]
#     if not (keywords or usernames or posts):
#         log.error("Nothing to crawl. Add 'keywords', 'usernames' and/or 'urls' to %s", args.config)
#         return

#     db = Database()  # PostgreSQL, settings from PG_* in .env
#     exporter = JsonExporter(os.getenv("OUTPUT_DIR", "output"))

#     skip_seen = not args.refresh
#     known_ids = db.get_existing_ids() if skip_seen else set()
#     known_profiles = db.get_existing_profiles() if skip_seen else set()

#     # post links we already have don't even need a page load
#     if skip_seen and posts:
#         todo = [p for p in posts if p["id"] not in known_ids]
#         if len(todo) < len(posts):
#             log.info("Skipping %d post URL(s) already scraped", len(posts) - len(todo))
#         posts = todo

#     if not (keywords or usernames or posts):
#         log.info("Everything requested is already scraped. Use --refresh to re-scrape.")
#         db.close()
#         return

#     raw_tweets, profiles = [], []
#     async with BrowserClient(
#         headless=headless,
#         state_path=os.getenv("STATE_PATH", "config/storage_state.json"),
#         auth_token=os.getenv("X_AUTH_TOKEN") or None,
#         ct0=os.getenv("X_CT0") or None,
#     ) as client:
#         if keywords:
#             kc = KeywordCrawler(client, cfg["search_tab"], cfg["max_posts_per_keyword"],
#                                 known_ids=known_ids)
#             raw_tweets += await kc.crawl(keywords)
#         if usernames:
#             pc = ProfileCrawler(client, cfg["max_posts_per_profile"],
#                                 known_ids=known_ids, known_profiles=known_profiles)
#             t, p = await pc.crawl(usernames)
#             raw_tweets += t
#             profiles += p
#         if posts:
#             raw_tweets += await PostCrawler(
#                 client, with_replies=args.replies, max_replies=args.max_replies,
#                 known_ids=known_ids).crawl(posts)

#     log.info("Raw tweets collected: %d", len(raw_tweets))

#     tweets = normalize_all(raw_tweets)
#     dedup = Deduplicator(known_ids)
#     tweets = dedup.run(tweets, skip_existing=skip_seen)
#     if args.download_media and tweets:
#         MediaDownloader(args.download_dir).download(tweets)

#     if tweets:
#         db.save_tweets(tweets)
#     if profiles:
#         db.save_profiles(profiles)
#     exporter.export(tweets, profiles)
#     db.close()
#     n_media = sum(len(t.get("media_urls", [])) for t in tweets)
#     log.info("Done. %d tweets (%d media URLs), %d profiles.", len(tweets), n_media, len(profiles))


# def main():
#     ap = argparse.ArgumentParser(description="X crawler")
#     ap.add_argument("--config", default="config/keywords.json")
#     ap.add_argument("--mode", choices=["all", "keywords", "usernames", "urls"], default="all")
#     ap.add_argument("--no-headless", action="store_true", help="show the browser window")
#     ap.add_argument("--refresh", action="store_true",
#                     help="re-scrape tweets/profiles already stored in the DB")
#     ap.add_argument("--post", help="scrape only this single post URL")
#     ap.add_argument("--replies", action="store_true", help="also scrape replies of the post")
#     ap.add_argument("--max-replies", type=int, default=200)
#     ap.add_argument("--download-media", action="store_true", help="download photos/videos")
#     ap.add_argument("--download-dir", default="downloads")
#     ap.add_argument("--only-new", action="store_true", help=argparse.SUPPRESS)  # old flag; now default
#     asyncio.run(run(ap.parse_args()))


# if __name__ == "__main__":
#     main()

# ================================ For Scrapping Replies and Media for keywords and id aslo =================================

"""x-crawler entry point.

Usage:
    python main.py                      # keywords + usernames + urls from config/keywords.json
    python main.py --mode keywords      # only keyword search
    python main.py --mode usernames     # only profiles listed under "usernames"
    python main.py --mode urls          # only profile/post links listed under "urls"
    python main.py --no-headless        # visible browser (needed for first manual login)
    python main.py --refresh            # re-scrape things already stored (updates counts/media)

Anything already stored in the DB is skipped by default.
"""
import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from crawler.browser_client import EXIT_RATE_LIMITED, BrowserClient, XRateLimited
from crawler.keyword_crawler import KeywordCrawler
from crawler.post_crawler import PostCrawler
from crawler.profile_crawler import ProfileCrawler
from crawler.url_parser import classify
from processing.deduplicator import Deduplicator
from processing.normalizer import normalize_all
from storage.database import Database
from storage.json_exporter import JsonExporter
from storage.media_downloader import MediaDownloader

_SM_ROOT = str(Path(__file__).resolve().parents[1])
if _SM_ROOT not in sys.path:
    sys.path.insert(0, _SM_ROOT)
try:
    from central_logging.run_scope import central_run, report_run
except Exception:
    def central_run(*_a, **_k):
        return lambda fn: fn
    def report_run(**_k):
        pass


def setup_logging(log_dir: str):
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    log_file = Path(log_dir) / f"crawl_{datetime.now():%Y%m%d_%H%M%S}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(log_file, encoding="utf-8")],
    )


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
        cfg.setdefault("keywords", [])
        cfg["keywords"] = [k for k in cfg["keywords"] if isinstance(k, str) and k.strip()]
        cfg.setdefault("usernames", [])
        cfg.setdefault("urls", [])  # profile and/or post links, mixed
        cfg.setdefault("search_tab", "live")
        cfg.setdefault("max_posts_per_keyword", 50)
        cfg.setdefault("max_posts_per_profile", 100)
        cfg.setdefault("scrape_replies", False)       # also collect replies (+their media)
        cfg.setdefault("max_replies_per_post", 100)
        cfg.setdefault("reply_min_count", 5)          # keyword/profile posts need >= this many replies
        cfg.setdefault("reply_max_posts", 20)         # at most this many such posts per run
        cfg.setdefault("download_media", False)
        cfg.setdefault("download_dir", "downloads")
    return cfg


def pick_reply_targets(tweets: list, known_ids: set, min_count: int, limit: int) -> list:
    """Choose which keyword/profile posts deserve a reply crawl: new ones with the most replies."""
    seen, cands = set(), []
    for t in tweets:
        if t["id"] in seen:
            continue
        if not any(s.get("type") in ("keyword", "profile") for s in t["sources"]):
            continue
        if t["replies_count"] < min_count:
            continue
        seen.add(t["id"])
        cands.append(t)
    cands.sort(key=lambda t: t["replies_count"], reverse=True)
    return [{"id": t["id"], "url": t["url"]} for t in cands[:limit]]


def _slice_batch(items: list, key: str, limit: int, state_path: Path):
    if limit <= 0 or len(items) <= limit:
        return items, 0, len(items)
    offset = 0
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        offset = int(data.get(key, 0)) % len(items)
    except Exception:
        offset = 0
    return [items[(offset + i) % len(items)] for i in range(limit)], offset, len(items)


def _advance_batch(state_path: Path, updates: dict) -> None:
    if not updates:
        return
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            cur = json.loads(state_path.read_text(encoding="utf-8"))
            if not isinstance(cur, dict):
                cur = {}
        except Exception:
            cur = {}
        cur.update(updates)
        state_path.write_text(json.dumps(cur, indent=2), encoding="utf-8")
    except Exception:
        pass


def split_targets(cfg: dict, mode: str, log):
    """Turn config entries into (keywords, profile usernames, post targets)."""
    keywords = cfg["keywords"] if mode in ("all", "keywords") else []

    profiles, posts = {}, {}
    entries = []
    if mode in ("all", "usernames"):
        entries += cfg["usernames"]          # handles; full profile links also accepted
    if mode in ("all", "urls"):
        entries += cfg["urls"]
    for e in entries:
        c = classify(e)
        if not c:
            log.warning("Ignoring unrecognised entry: %r", e)
        elif c["kind"] == "profile":
            profiles.setdefault(c["username"].lower(), c["username"])
        else:
            posts.setdefault(c["id"], c)
    return keywords, list(profiles.values()), list(posts.values())

async def run(args):
    load_dotenv()
    if not logging.getLogger().handlers:
        setup_logging(os.getenv("LOG_DIR", "logs"))
    log = logging.getLogger("main")

    cfg = load_config(args.config)
    headless = (os.getenv("HEADLESS", "true").lower() == "true") and not args.no_headless
    # Under xvfb-run (DISPLAY is set), headed Chromium avoids X/Cloudflare HTTP 403 headless blocks.
    if headless and os.getenv("DISPLAY") and os.getenv("X_FORCE_HEADLESS", "").lower() != "true":
        headless = False

    # want_replies = args.replies or cfg["scrape_replies"]
    want_replies = (args.replies or cfg["scrape_replies"]) and not args.no_replies
    max_replies = args.max_replies or cfg["max_replies_per_post"]
    # want_download = args.download_media or cfg["download_media"]
    want_download = (args.download_media or cfg["download_media"]) and not args.no_download
    download_dir = args.download_dir or cfg["download_dir"]

    keywords, usernames, posts = split_targets(cfg, args.mode, log)
    if args.no_keywords:
        keywords = []
    if args.no_usernames:
        usernames = []
    if args.no_urls:
        posts = []
    batch_state_path = Path(__file__).resolve().parent / "storage" / "batch_state.json"
    batch_updates = {}
    if not args.post and not args.no_batch:
        kw_lim = int(os.getenv("X_CRAWLER_KEYWORDS_PER_RUN") or cfg.get("keywords_per_run", 15))
        u_lim = int(os.getenv("X_CRAWLER_USERNAMES_PER_RUN") or cfg.get("usernames_per_run", 25))
        url_lim = int(os.getenv("X_CRAWLER_URLS_PER_RUN") or cfg.get("urls_per_run", 15))
        if keywords and kw_lim > 0 and len(keywords) > kw_lim:
            keywords, kw_off, kw_tot = _slice_batch(keywords, "kw_offset", kw_lim, batch_state_path)
            batch_updates["kw_offset"] = (kw_off + len(keywords)) % kw_tot
            log.info("[BATCH] x-crawler keywords=%d/%d (offset=%d)", len(keywords), kw_tot, kw_off)
        if usernames and u_lim > 0 and len(usernames) > u_lim:
            usernames, u_off, u_tot = _slice_batch(usernames, "user_offset", u_lim, batch_state_path)
            batch_updates["user_offset"] = (u_off + len(usernames)) % u_tot
            log.info("[BATCH] x-crawler usernames=%d/%d (offset=%d)", len(usernames), u_tot, u_off)
        if posts and url_lim > 0 and len(posts) > url_lim:
            posts, p_off, p_tot = _slice_batch(posts, "post_offset", url_lim, batch_state_path)
            batch_updates["post_offset"] = (p_off + len(posts)) % p_tot
            log.info("[BATCH] x-crawler posts=%d/%d (offset=%d)", len(posts), p_tot, p_off)
    if args.post:
        c = classify(args.post)
        if not c or c["kind"] != "post":
            log.error("--post needs a link to one post, e.g. https://x.com/user/status/123")
            return
        keywords, usernames, posts = [], [], [c]
    if not (keywords or usernames or posts):
        log.error("Nothing to crawl. Add 'keywords', 'usernames' and/or 'urls' to %s", args.config)
        return

    db = Database()  # PostgreSQL, settings from PG_* in .env
    exporter = JsonExporter(os.getenv("OUTPUT_DIR", "output"))

    # Existing IDs are still useful for keyword search optimization, but configured
    # profiles and post URLs are always revisited in monitoring mode.
    known_ids = db.get_existing_ids()
    known_profiles = db.get_existing_profiles()

    # raw_tweets, profiles = [], []
    # async with BrowserClient(
    #     headless=headless,
    #     state_path=os.getenv("STATE_PATH", "config/storage_state.json"),
    #     auth_token=os.getenv("X_AUTH_TOKEN") or None,
    #     ct0=os.getenv("X_CT0") or None,
    # ) as client:
    #     if keywords:
    #         kc = KeywordCrawler(client, cfg["search_tab"], cfg["max_posts_per_keyword"],
    #                             known_ids=known_ids)
    #         raw_tweets += await kc.crawl(keywords)
    #     if usernames:
    #         pc = ProfileCrawler(client, cfg["max_posts_per_profile"],
    #                             known_ids=known_ids, known_profiles=known_profiles)
    #         t, p = await pc.crawl(usernames)
    #         raw_tweets += t
    #         profiles += p
    #     if posts:
    #         raw_tweets += await PostCrawler(
    #             client, with_replies=want_replies, max_replies=max_replies,
    #             known_ids=known_ids).crawl(posts)
    #     if want_replies and (keywords or usernames):
    #         # posts found via keywords / accounts: replies only for the busiest new ones
    #         targets = pick_reply_targets(normalize_all(raw_tweets), known_ids,
    #                                      cfg["reply_min_count"], cfg["reply_max_posts"])
    #         if targets:
    #             log.info("Scraping replies for %d keyword/profile posts", len(targets))
    #             rr = await PostCrawler(client, with_replies=True, max_replies=max_replies,
    #                                    known_ids=known_ids).crawl(targets)
    #             raw_tweets += [r for r in rr if r.get("source_type") == "reply"]

    # log.info("Raw tweets collected: %d", len(raw_tweets))

    # tweets = normalize_all(raw_tweets)
    # dedup = Deduplicator(known_ids)
    # tweets = dedup.run(tweets, skip_existing=skip_seen)
    # if want_download and tweets:
    #     MediaDownloader(download_dir).download(tweets)

    # if tweets:
    #     db.save_tweets(tweets)
    # if profiles:
    #     db.save_profiles(profiles)
    # exporter.export(tweets, profiles)
    # db.close()
    # n_media = sum(len(t.get("media_urls", [])) for t in tweets)
    # log.info("Done. %d tweets (%d media URLs), %d profiles.", len(tweets), n_media, len(profiles))
        
    collector = None
    n_collected = n_inserted = n_dupes = 0
    try:
        raw_tweets, profiles = [], []
        async with BrowserClient(
            headless=headless,
            state_path=os.getenv("STATE_PATH", "config/storage_state.json"),
            auth_token=os.getenv("X_AUTH_TOKEN") or None,
            ct0=os.getenv("X_CT0") or None,
            allow_manual_login=bool(args.no_headless),
        ) as client:
            if keywords:
                kc = KeywordCrawler(client, cfg["search_tab"], cfg["max_posts_per_keyword"],
                                    known_ids=known_ids)
                raw_tweets += await kc.crawl(keywords)
            if usernames and not client.limit_reason:
                pc = ProfileCrawler(client, cfg["max_posts_per_profile"],
                                    known_ids=set(), known_profiles=known_profiles)
                t, p = await pc.crawl(usernames)
                raw_tweets += t
                profiles += p
            if posts and not client.limit_reason:
                post_crawler = PostCrawler(
                    client, with_replies=want_replies, max_replies=max_replies,
                    known_ids=set())
                raw_tweets += await post_crawler.crawl(posts)
                # Compare previously stored replies only after the focal post was found
                # and its reply scan completed. Missing replies are checked individually.
                if want_replies:
                    for target in posts:
                        scan = post_crawler.scan_results.get(target["id"], {})
                        if not scan.get("success"):
                            continue
                        observed = scan.get("observed_ids", set())
                        for old_reply in db.get_replies_for_parent(target["id"]):
                            rid = str(old_reply["tweet_id"])
                            if rid in observed:
                                continue
                            reply_url = old_reply.get("post_url") or f"https://x.com/i/status/{rid}"
                            verification = await post_crawler.verify_availability(rid, reply_url)
                            if verification == "deleted":
                                db.mark_tweet_deleted(rid)
                                log.warning("Confirmed deleted tweet/reply %s", rid)
                            elif verification == "available":
                                db.mark_tweet_available(rid)
                            else:
                                db.mark_tweet_unavailable(rid)
                                log.info("Tweet/reply %s unavailable/uncertain; will retry", rid)
            if want_replies and (keywords or usernames) and not client.limit_reason:
                targets = pick_reply_targets(normalize_all(raw_tweets), known_ids,
                                             cfg["reply_min_count"], cfg["reply_max_posts"])
                if targets:
                    log.info("Scraping replies for %d keyword/profile posts", len(targets))
                    reply_crawler = PostCrawler(client, with_replies=True, max_replies=max_replies,
                                                known_ids=set())
                    rr = await reply_crawler.crawl(targets)
                    raw_tweets += [r for r in rr if r.get("source_type") == "reply"]
                    for target in targets:
                        scan = reply_crawler.scan_results.get(target["id"], {})
                        if not scan.get("success"):
                            continue
                        observed = scan.get("observed_ids", set())
                        for old_reply in db.get_replies_for_parent(target["id"]):
                            rid = str(old_reply["tweet_id"])
                            if rid in observed:
                                continue
                            reply_url = old_reply.get("post_url") or f"https://x.com/i/status/{rid}"
                            verification = await reply_crawler.verify_availability(rid, reply_url)
                            if verification == "deleted":
                                db.mark_tweet_deleted(rid)
                                log.warning("Confirmed deleted tweet/reply %s", rid)
                            elif verification == "available":
                                db.mark_tweet_available(rid)
                            else:
                                db.mark_tweet_unavailable(rid)

        log.info("Raw tweets collected: %d", len(raw_tweets))

        tweets = normalize_all(raw_tweets)
        n_collected = len(tweets)
        dedup = Deduplicator()
        # Upsert both new and previously known IDs so metrics and last_seen_at refresh.
        tweets = dedup.run(tweets, skip_existing=False)
        n_dupes = n_collected - len(tweets)
        if want_download and tweets:
            MediaDownloader(download_dir).download(tweets)

        exporter.export(tweets, profiles)      # JSON backup FIRST, so a DB failure loses nothing

        if tweets:
            n_inserted = db.save_tweets(tweets)["inserted"]
        if profiles:
            db.save_profiles(profiles)
        _advance_batch(batch_state_path, batch_updates)

        status = "success"
        n_media = sum(len(t.get("media_urls", [])) for t in tweets)
        log.info("Done. %d tweets (%d media URLs), %d profiles.", len(tweets), n_media, len(profiles))
        report_run(status="success", targets_loaded=len(keywords) + len(usernames) + len(posts), items_processed=n_collected, items_saved=len(tweets), duplicates=n_dupes)
        if client.limit_reason:
            # Everything collected before the limit is saved above. Exit with the dedicated
            # code so the scheduler pauses and later resumes the target cycle.
            log.warning("Stopped early: %s -- exiting with code %d (rate limited).",
                        client.limit_reason, EXIT_RATE_LIMITED)
            sys.exit(EXIT_RATE_LIMITED)
    except XRateLimited as e:
        log.warning("Stopped: %s -- exiting with code %d (rate limited).", e, EXIT_RATE_LIMITED)
        sys.exit(EXIT_RATE_LIMITED)
    except Exception as e:
        log.exception("Run failed")
        raise
    finally:
        db.close()

def main():
    ap = argparse.ArgumentParser(description="X crawler")
    ap.add_argument("--config", default="config/keywords.json")
    ap.add_argument("--mode", choices=["all", "keywords", "usernames", "urls"], default="all")
    ap.add_argument("--no-headless", action="store_true", help="show the browser window")
    ap.add_argument("--refresh", action="store_true",
                    help="re-scrape tweets/profiles already stored in the DB")
    ap.add_argument("--post", help="scrape only this single post URL")
    ap.add_argument("--replies", action="store_true", help="also scrape replies of the post")
    ap.add_argument("--max-replies", type=int, default=None,
                    help="override max_replies_per_post")
    ap.add_argument("--download-media", action="store_true", help="download photos/videos")
    ap.add_argument("--download-dir", default=None, help="override download_dir")
    ap.add_argument("--only-new", action="store_true", help=argparse.SUPPRESS)  # old flag; now default
    ap.add_argument("--no-keywords", action="store_true", help="skip keyword search")
    ap.add_argument("--no-usernames", action="store_true", help="skip profile crawling")
    ap.add_argument("--no-urls", action="store_true", help="skip post-URL crawling")
    ap.add_argument("--no-replies", action="store_true", help="posts only, no replies")
    ap.add_argument("--no-download", action="store_true",
                help="don't download media files (just keep the URLs)")
    ap.add_argument("--no-batch", action="store_true",
                help="process all configured targets instead of rotating batch slice")
    args = ap.parse_args()
    load_dotenv()
    setup_logging(os.getenv("LOG_DIR", "logs"))

    @central_run("twitter", "x_crawler", target_type="TARGET")
    def _run_central():
        return asyncio.run(run(args))

    _run_central()


if __name__ == "__main__":
    main()