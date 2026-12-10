#!/usr/bin/env python3
"""Facebook monitor - two independent pipelines.

    uv run python main.py login-check                 test the saved Facebook login
    uv run python main.py profiles                    PIPELINE 1: every post of every URL in sources.json
    uv run python main.py search                      PIPELINE 2: keyword search, posts of the last 36 h
    uv run python main.py all                         both, one after the other

Outputs (never mixed):
    output/profile_posts_by_url/*.json  output/profile_log.json  downloads/profile_posts/
    output/keyword_posts_by_keyword/*.json  output/keyword_log.json  downloads/keyword_posts/
"""
from __future__ import annotations

# ======================================================================================
#  EASY SWITCHES  -  set True / False
# ======================================================================================
DOWNLOAD_MEDIA = False            # master switch: download images / videos at all
DOWNLOAD_POST_MEDIA = False      #   ... of the posts themselves
DOWNLOAD_COMMENT_MEDIA = False   #   ... of comments (images, videos, GIFs, stickers)
DOWNLOAD_EMOJIS = False          #   ... emoji pictures used in comments (one shared copy each)
# ======================================================================================

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

from extractor.classifier import KeywordClassifier
from extractor.pipelines import Pipeline, needs_detail  # noqa: F401  (needs_detail re-exported for tests)

ROOT = Path(__file__).resolve().parent
log = logging.getLogger("fbmonitor")

DEFAULT_CONFIG = {
    "headless": False, "match_plural": True, "output_dir": "output", "download_dir": "downloads",
    "collect_details": True, "redetail_after_hours": 24, "require_login": True,
    "delay_between_sources_sec": [6, 12], "delay_between_posts_sec": [3, 6],
}


def load_config(path: Path) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if path.exists():
        cfg.update(json.loads(path.read_text(encoding="utf-8")))
    for key in ("user_data_dir", "storage_state_path"):      # always relative to the project folder
        if cfg.get(key) and not Path(cfg[key]).is_absolute():
            cfg[key] = str(ROOT / cfg[key])
    cfg.update(download_media=DOWNLOAD_MEDIA, download_post_media=DOWNLOAD_POST_MEDIA,
               download_comment_media=DOWNLOAD_COMMENT_MEDIA, download_emojis=DOWNLOAD_EMOJIS)
    return cfg


def load_sources(path: Path, only: list[int] | None = None) -> list[dict]:
    """Accepts {"PROFILES": [...]} or {"sources": [...]}; skips disabled / non-Facebook / duplicate URLs."""
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("PROFILES") or data.get("sources") or []
    sources, seen = [], set()
    for n, item in enumerate(items, 1):
        if not item.get("enabled", True):
            continue
        url = (item.get("url") or "").strip()
        if not url.startswith(("https://www.facebook.com/", "https://facebook.com/", "https://m.facebook.com/")):
            if url:
                log.warning("Skipping non-Facebook URL: %s", url)
            continue
        key = url.rstrip("/").lower()
        if key in seen:
            continue
        seen.add(key)
        sources.append({"id": item.get("id", n), "url": url,
                        "name": (item.get("name") or url.rstrip("/").split("/")[-1]).strip()})
    return [s for s in sources if s["id"] in set(only)] if only else sources


def select_keywords(entries: list[dict], wanted: list[str] | None, limit: int | None) -> list[dict]:
    entries = [e for e in entries if e.get("enabled", True) and str(e.get("keyword", "")).strip()]
    if wanted:
        # A requested ID or keyword must select exactly that entry. Substring
        # matching could unexpectedly select several keywords from one CLI
        # argument and make a run such as ``--keywords 1`` ambiguous.
        ids = {str(x).strip() for x in wanted if str(x).strip().isdigit()}
        names = {str(x).strip().casefold() for x in wanted if not str(x).strip().isdigit()}
        entries = [e for e in entries
                   if str(e.get("id")) in ids or str(e.get("keyword", "")).strip().casefold() in names]
    return entries[:limit] if limit else entries


def parse_args() -> argparse.Namespace:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=str(ROOT / "config.json"))
    common.add_argument("--sources", default=str(ROOT / "sources.json"))
    common.add_argument("--keywords-file", default=str(ROOT / "keywords.json"))
    common.add_argument("--headed", action="store_true", help="force a visible browser window")
    common.add_argument("--no-download", action="store_true", help="skip downloading images/videos this run")
    common.add_argument("--verbose", "-v", action="store_true")

    prof = argparse.ArgumentParser(add_help=False)
    prof.add_argument("--only", type=int, nargs="+", metavar="ID", help="profile ids from sources.json")
    prof.add_argument("--max-posts", type=int, help="posts per profile (0 = all available)")

    srch = argparse.ArgumentParser(add_help=False)
    srch.add_argument("--keywords", nargs="+", metavar="WORD_OR_ID", help="only these keywords (text or id)")
    srch.add_argument("--limit", type=int, help="only the first N keywords")
    srch.add_argument("--max-results", type=int, help="maximum posts per keyword (0 = all available)")
    srch.add_argument("--hours", type=float, help="time window in hours (default 24)")

    ap = argparse.ArgumentParser(description="Facebook monitor: profile pipeline + keyword-search pipeline.")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("login-check", parents=[common], help="test whether the saved login works")
    sub.add_parser("profiles", parents=[common, prof], help="pipeline 1: all posts of the URLs in sources.json")
    sub.add_parser("search", parents=[common, srch], help="pipeline 2: keyword search, last 36 hours")
    sub.add_parser("all", parents=[common, prof, srch], help="run both pipelines")
    return ap.parse_args()


def setup_logging(log_dir: Path, verbose: bool) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    for handler in (logging.StreamHandler(), logging.FileHandler(path, encoding="utf-8")):
        handler.setFormatter(fmt)
        root.addHandler(handler)
    return path


def main() -> int:
    args = parse_args()
    cfg = load_config(Path(args.config))
    if args.no_download:
        cfg["download_media"] = False
    out_dir = ROOT / cfg.get("output_dir", "output")
    log_file = setup_logging(out_dir / "logs", args.verbose)

    run_profiles = args.command in ("profiles", "all")
    run_search = args.command in ("search", "all")
    sources = load_sources(Path(args.sources), getattr(args, "only", None)) if args.command != "login-check" else []
    classifier = KeywordClassifier.from_file(args.keywords_file, cfg.get("match_plural", True)) \
        if args.command != "login-check" else None
    log.info("Command: %s | downloads: media=%s posts=%s comments=%s emojis=%s | log file: %s", args.command,
             cfg["download_media"], DOWNLOAD_POST_MEDIA, DOWNLOAD_COMMENT_MEDIA, DOWNLOAD_EMOJIS, log_file)

    from extractor.browser import FacebookBrowser          # imported late so --help works without Playwright

    with FacebookBrowser(cfg, headed=True if args.headed else None) as browser:
        logged_in = browser.check_login(out_dir / "debug")
        if args.command == "login-check":
            log.info("LOGIN CHECK: %s", "OK - logged in" if logged_in else "NOT logged in. Run:  uv run python save_session.py")
            return 0 if logged_in else 2
        if logged_in:
            log.info("Facebook login: OK")
        else:
            log.error("Facebook login: NOT logged in. Post pages, comments and keyword search need a login. "
                      "Fix: uv run python save_session.py  (then re-run).")
            if cfg.get("require_login", True):
                cfg["collect_details"] = False
                for name in ("profile", "keyword"):
                    cfg.setdefault(name, {})["collect_details"] = False
            if run_search:
                log.error("Keyword search skipped (it cannot work without a login).")
                run_search = False

        do_download = cfg["download_media"]
        if run_profiles:
            if not sources:
                log.error("No valid Facebook sources in %s", args.sources)
            else:
                Pipeline("profile", cfg, out_dir, ROOT, browser, classifier, do_download).run_profiles(
                    sources, getattr(args, "max_posts", None))
        if run_search:
            entries = select_keywords(KeywordClassifier.parse_keywords_file(args.keywords_file),
                                      getattr(args, "keywords", None), getattr(args, "limit", None))
            if not entries:
                log.error("No keywords selected.")
            else:
                log.info("Keyword search: %d keyword(s)", len(entries))
                if getattr(args, "max_results", None) is not None:
                    cfg.setdefault("keyword", {})["max_results_per_keyword"] = args.max_results
                Pipeline("keyword", cfg, out_dir, ROOT, browser, classifier, do_download).run_search(
                    entries, [], getattr(args, "hours", None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
