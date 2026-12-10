"""The two independent pipelines.

PROFILE pipeline  (outputs: output/profile_posts_by_url/*.json, output/profile_log.json, downloads/profile_posts/)
    sources.json  ->  open each profile URL  ->  scrape EVERY available post (not only keyword matches)
    ->  open each post: full metadata + all comments  ->  download media  ->  JSON

KEYWORD pipeline  (outputs: output/keyword_posts_by_keyword/*.json, output/keyword_log.json, downloads/keyword_posts/)
    keywords.json  ->  Facebook post search per keyword (newest first)  ->  only posts published in the last
    36 hours returned by Facebook
    ->  open each post: full metadata + all comments  ->  download media  ->  JSON

Both write the same consolidated schema.
"""
from __future__ import annotations

import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from extractor.detail import apply_detail
from extractor.downloader import MediaDownloader
from extractor.metrics import KeywordStats, format_report, summarize
from extractor.parser import build_record, clean_profile_url
from extractor.storage import PostStore, RunLog, atomic_write_json, read_json, utc_now
from extractor.timeparse import parse_utc_cutoff, ts_rank

log = logging.getLogger("fbmonitor.pipeline")
clock = time.perf_counter

SEARCH_SOURCE_URL = "https://www.facebook.com/search/posts/"     # constant, so one post found by 2 keywords merges
_NESTED = ("profile", "keyword")


def pipeline_cfg(cfg: dict, name: str) -> dict:
    """Shared settings + the overrides in cfg['profile'] / cfg['keyword']."""
    merged = {k: v for k, v in cfg.items() if k not in _NESTED}
    merged.update(cfg.get(name) or {})
    return merged


def needs_detail(existing: dict | None, cfg: dict) -> bool:
    """Open the post page unless it was already detailed (while logged in) recently."""
    if not cfg.get("collect_details", True):
        return False
    if existing is None:
        return True
    # A detail-page root can accidentally contain the surrounding feed. Such
    # records are usually very large and multi-line; force a re-detail so the
    # URL-matched article selector can repair them on the next run.
    text = existing.get("post_text") or ""
    if len(text) > 8000 and text.count("\n") > 20:
        return True
    ext = existing.get("extraction") or {}
    if not ext.get("detail_page_visited"):
        return True
    if ext.get("logged_in") is not True:            # earlier pass ran without a valid login: try again
        return True
    if cfg.get("redetail_missing_engagement", False):
        if any(existing.get(key) is None for key in ("reactions_count", "comments_count", "shares_count")):
            return True
        ext_comments = ext.get("comments_status")
        if existing.get("comments_count", 0) and ext_comments != "complete":
            return True
    try:
        last = datetime.strptime(ext.get("updated_at") or "", "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    return (datetime.now(timezone.utc) - last).total_seconds() > cfg.get("redetail_after_hours", 24) * 3600


def profile_of_url(url: str | None) -> str | None:
    """https://www.facebook.com/ASPI.org/posts/pfbid.. -> https://www.facebook.com/aspi.org (lower-case, no slash)."""
    if not url:
        return None
    p = urlparse(url)
    if "facebook.com" not in p.netloc.lower():
        return None
    if p.path.startswith("/profile.php") or p.path.startswith("/permalink.php"):
        pid = [kv.split("=")[1] for kv in p.query.split("&") if kv.startswith("id=")]
        return f"https://www.facebook.com/profile.php?id={pid[0]}" if pid else None
    first = p.path.strip("/").split("/")[0]
    return f"https://www.facebook.com/{first}".lower() if first else None


def listed_profiles(sources: list[dict]) -> set[str]:
    return {u for u in (profile_of_url(s["url"]) for s in sources) if u}


class Pipeline:
    def __init__(self, name: str, cfg: dict, out_dir: Path, root: Path, browser, classifier, do_download: bool):
        self.name = name
        self.cfg = pipeline_cfg(cfg, name)
        self.out_dir = out_dir
        self.browser = browser
        self.classifier = classifier
        self.cat_by_kw = {r.keyword: r.category for r in classifier.rules}
        self.profile_split_only = name == "profile"
        self.keyword_split_only = name == "keyword"
        self.run_log = RunLog(out_dir / f"{name}_log.json")
        initial_records = None
        if self.profile_split_only:
            split_dir = out_dir / "profile_posts_by_url"
            split_records = []
            for split_path in sorted(split_dir.glob("*.json")):
                split_records.extend(r for r in read_json(split_path, []) if isinstance(r, dict))
            # One-time compatibility: preserve existing profile data if split files
            # have not been generated yet. New profile runs still write only split files.
            initial_records = split_records or [
                r for r in read_json(out_dir / "profile_posts.json", []) if isinstance(r, dict)
            ]
        elif self.keyword_split_only:
            split_dir = out_dir / "keyword_posts_by_keyword"
            initial_records = []
            for split_path in sorted(split_dir.glob("*.json")):
                initial_records.extend(r for r in read_json(split_path, []) if isinstance(r, dict))
        self.store = PostStore(
            out_dir / f"{name}_posts.json",
            # A profile record without a canonical post URL cannot be safely
            # de-duplicated, opened for detail extraction, or downloaded.
            # Profile scans now enrich DOM records from Facebook's embedded
            # story JSON before building records, so enforce the same URL
            # invariant already used by keyword search.
            require_permalink=(name in {"keyword", "profile"}),
            initial_records=initial_records,
        )
        if self.store.merged_on_load:
            log.info("[%s] merged %d duplicate record(s) found in the existing output file.", name, self.store.merged_on_load)
        self.kw_stats = KeywordStats()
        self.downloader = (MediaDownloader(browser.fetch, root / self.cfg.get("download_dir", "downloads") / f"{name}_posts",
                                           self.cfg) if do_download else None)
        self.wall_streak = 0
        self.totals = {"scanned": 0, "matched": 0, "added": 0, "updated": 0, "detailed": 0, "comments": 0,
                       "files_downloaded": 0, "files_failed": 0}
        self.rows: list[dict] = []
        self.keyword_entries: list[dict] = []
        self.started_at = utc_now()
        self.t0 = clock()
        self.batch_cutoff_utc: str | None = None

    def _last_logged_stop(self, *, item_id=None, item_url: str | None = None,
                          item_name: str | None = None) -> datetime | None:
        """Return one profile/keyword item's previous completed stop time."""
        for run in reversed(self.run_log.entries):
            rows = run.get("sources") or []
            for row in reversed(rows):
                matched = False
                if item_id is not None and row.get("id") == item_id:
                    value = row.get("finished_at")
                    matched = True
                elif item_url and row.get("url") == item_url:
                    value = row.get("finished_at")
                    matched = True
                elif item_name and row.get("name") == item_name:
                    value = row.get("finished_at")
                    matched = True
                else:
                    continue
                # Older logs stored only the run-level finish time. It is
                # safe to use that legacy value when the run contained just
                # this one selected item; multi-item legacy runs cannot be
                # mapped reliably and therefore fall back to the seed rule.
                if matched and not value and len(rows) == 1:
                    value = run.get("finished_at")
                if value:
                    return parse_utc_cutoff(value)
        return None

    @staticmethod
    def _browser_connection_closed(exc: Exception) -> bool:
        text = f"{type(exc).__name__}: {exc}".lower()
        return "targetclosed" in text or "connection closed" in text or "browser has been closed" in text

    def _restart_browser(self) -> bool:
        restart = getattr(self.browser, "restart", None)
        if not callable(restart):
            return False
        try:
            restart()
            return True
        except Exception as exc:
            log.error("Could not restart the Facebook browser: %s", exc)
            return False

    # ------------------------------------------------------------- one post
    def _new_row(self, rid, name, url) -> dict:
        return {"id": rid, "url": url, "name": name, "duration_sec": 0.0, "scan_sec": 0.0, "detail_sec": 0.0,
                "download_sec": 0.0, "delay_sec": 0.0, "scanned": 0, "matched": 0, "added": 0, "updated": 0,
                "detailed": 0, "comments": 0, "media_downloaded": 0, "media_failed": 0, "error": None, "warnings": []}

    def _visit_detail(self, record: dict, info: dict) -> float:
        t = clock()
        for attempt in range(2):
            try:
                log.info("  detail: %s", record["url"])
                detail = self.browser.collect_post_detail(record["url"], self.out_dir / "debug")
                apply_detail(record, detail, self.cfg, utc_now())
                # For keyword runs, Facebook's search result is the source of
                # truth. Do not re-filter or replace its keyword after detail
                # extraction, because the detail page may expose incomplete
                # text (or the match may be in content Facebook indexed but
                # did not expose in post_text).
                if self.name != "keyword":
                    record.update(self.classifier.classify(record["post_text"]) if record["post_text"] else {})
                self.wall_streak = self.wall_streak + 1 if detail.get("login_wall") else 0
                if self.wall_streak >= 2:
                    log.error("Facebook keeps showing the login page -> session rejected. Skipping post pages for the "
                              "rest of this run. Fix: uv run python save_session.py")
                    self.cfg["collect_details"] = False
                else:
                    info["detailed"] += 1
                    info["comments"] += len(record["comments"])
                break
            except Exception as exc:
                if attempt == 0 and self._browser_connection_closed(exc) and self._restart_browser():
                    log.warning("  detail connection closed; retrying post after browser restart")
                    continue
                log.warning("  detail failed: %s", exc)
                record["extraction"]["warnings"].append(f"detail failed: {type(exc).__name__}: {exc}")
                break
        spent = clock() - t
        lo, hi = self.cfg.get("delay_between_posts_sec", [3, 6])
        pause = random.uniform(lo, hi)
        time.sleep(pause)
        info["delay_sec"] += pause
        return spent

    def handle(self, record: dict, info: dict, scan_share: float, *, cutoff: datetime | None = None,
               search_entry: dict | None = None, exclude_profiles: set[str] | None = None) -> bool:
        """Accept a Facebook search result, then open, store, and download it."""
        info["scanned"] += 0                                   # (callers count scanned)
        if self.name == "keyword" and not record.get("url"):
            info["missing_permalink"] = info.get("missing_permalink", 0) + 1
            return False
        if search_entry is not None:
            # Facebook has already selected this record for the searched
            # keyword. Keep that association even when extracted post_text is
            # empty, truncated, translated, or otherwise different from the
            # text used by Facebook's own search index.
            keyword = str(search_entry.get("keyword") or "").strip()
            result = {"keywords": [keyword] if keyword else [],
                      "matched_keyword_ids": ([search_entry.get("id")] if keyword and search_entry.get("id") is not None else []),
                      "category": [search_entry.get("category")] if keyword and search_entry.get("category") else []}
        else:
            result = self.classifier.classify(record["post_text"])
        record.update(result)
        if exclude_profiles:
            own = {profile_of_url(record["url"]), profile_of_url(record["author_profile_url"]),
                   (clean_profile_url(record["author_profile_url"]) or "").lower().rstrip("/") or None}
            if own & exclude_profiles:
                info["from_listed_profile"] = info.get("from_listed_profile", 0) + 1
                return False
        if result["keywords"]:
            info["matched"] += 1

        detail_sec = download_sec = 0.0
        if needs_detail(self.store.find(record), self.cfg):
            if record["url"]:
                detail_sec = self._visit_detail(record, info)
            else:
                record["extraction"]["warnings"].append("No permalink found; post page not opened.")

        if cutoff and ts_rank(record["timestamp"], record["extraction"]["warnings"]) == 2:
            when = datetime.strptime(record["timestamp"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            if when < cutoff:                                   # exact time shows it is older than the window
                info["too_old"] = info.get("too_old", 0) + 1
                return False

        outcome = self.store.add(record)
        if outcome in ("added", "updated"):
            info[outcome] += 1
        if not self.profile_split_only and not self.keyword_split_only:
            self.store.save()

        if self.downloader:
            t = clock()
            stats = self.downloader.download_for_record(self.store.find(record))
            download_sec = clock() - t
            info["media_downloaded"] += stats["downloaded"]
            info["media_failed"] += stats["failed"]
            if stats["downloaded"] or stats["failed"]:
                log.info("  media: +%d saved, %d existing, %d failed", stats["downloaded"], stats["existing"], stats["failed"])

        info["detail_sec"] += detail_sec
        info["download_sec"] += download_sec
        if record["keywords"]:
            self.kw_stats.add_post(record["keywords"], record["matched_keyword_ids"], self.cat_by_kw,
                                   scan_share + detail_sec + download_sec)
        return True

    def _close_row(self, info: dict, t_start: float) -> None:
        info["duration_sec"] = clock() - t_start
        info["finished_at"] = utc_now()
        for f in ("duration_sec", "scan_sec", "detail_sec", "download_sec", "delay_sec"):
            info[f] = round(info[f], 2)
        for k, v in (("scanned", "scanned"), ("matched", "matched"), ("added", "added"), ("updated", "updated"),
                     ("detailed", "detailed"), ("comments", "comments"), ("files_downloaded", "media_downloaded"),
                     ("files_failed", "media_failed")):
            self.totals[k] += info[v]
        self.rows.append(info)
        if not self.profile_split_only and not self.keyword_split_only:
            self.store.save()

    def _write_profile_url_file(self, source: dict, info: dict | None = None) -> None:
        """Write one deduplicated JSON array for this profile URL."""
        if self.name != "profile":
            return
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", source.get("name") or "profile").strip("._-") or "profile"
        path = self.out_dir / "profile_posts_by_url" / f"{source.get('id', 'profile')}_{slug}.json"
        rows = [r for r in self.store.records() if r.get("source_url") == source.get("url")]
        cutoff = parse_utc_cutoff((info or {}).get("cutoff_utc"))
        if cutoff:
            rows = [
                r for r in rows
                if not r.get("timestamp")
                or datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")) >= cutoff
            ]
        warnings = (info or {}).get("warnings") or []
        failed = (info or {}).get("error") or any("timeout" in str(w).lower() for w in warnings)
        if not rows and path.exists() and failed:
            log.warning("  keeping existing profile file after failed scrape: %s", path)
            return
        atomic_write_json(path, rows)

    def _write_keyword_file(self, entry: dict, info: dict | None = None) -> None:
        """Write the deduplicated records associated with one keyword."""
        if self.name != "keyword":
            return
        keyword = str(entry.get("keyword") or "").strip()
        if not keyword:
            return
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", keyword).strip("._-") or "keyword"
        path = self.out_dir / "keyword_posts_by_keyword" / f"{entry.get('id', 'keyword')}_{slug}.json"
        entry_id = entry.get("id")
        rows = [
            r for r in self.store.records()
            if keyword in (r.get("keywords") or [])
            or (entry_id is not None and entry_id in (r.get("matched_keyword_ids") or []))
        ]
        warnings = (info or {}).get("warnings") or []
        failed = (info or {}).get("error") or any("timeout" in str(w).lower() for w in warnings)
        if not rows and path.exists() and failed:
            log.warning("  keeping existing keyword file after failed scrape: %s", path)
            return
        atomic_write_json(path, rows)

    def finish(self) -> None:
        if not self.profile_split_only and not self.keyword_split_only:
            self.store.save()
        if self.keyword_split_only:
            # A post can match multiple keywords. Rewrite every split file
            # from the final merged store so earlier keyword files receive
            # associations discovered by later keyword searches.
            for entry in self.keyword_entries:
                self._write_keyword_file(entry)
        keywords = self.kw_stats.as_list()
        summary = summarize(self.rows, keywords, len(self.classifier), clock() - self.t0)
        self.run_log.append({"pipeline": self.name, "started_at": self.started_at, "finished_at": utc_now(),
                             "batch_cutoff_utc": self.batch_cutoff_utc,
                             "batch_cutoff_ist": (parse_utc_cutoff(self.batch_cutoff_utc).astimezone(
                                 timezone(timedelta(hours=5, minutes=30))).isoformat()
                                 if self.batch_cutoff_utc else None),
                             "sources": self.rows, "keywords": keywords,
                             "totals": {**self.totals, "records_in_file": len(self.store)}, "summary": summary})
        for line in format_report(self.rows, keywords, summary):
            log.info(line)
        problems = self.store.validate()
        output_path = ("profile_posts_by_url/*.json" if self.profile_split_only else
                       "keyword_posts_by_keyword/*.json" if self.keyword_split_only else self.store.path)
        log.info("[%s] %s | %d records in %s", self.name,
                 "schema check OK" if not problems else f"{len(problems)} schema problem(s), e.g. {problems[0]}",
                 len(self.store), output_path)

    # ---------------------------------------------------------- PROFILES
    def run_profiles(self, sources: list[dict], max_posts: int | None = None) -> None:
        cfg = self.cfg
        cap = cfg.get("max_posts_per_source", 0) if max_posts is None else max_posts
        # Resolve the first selected URL's own checkpoint once. All URLs in a
        # multi-URL batch intentionally use that first URL boundary.
        configured_cutoff = parse_utc_cutoff(cfg.get("min_published_at"))
        first = sources[0] if sources else {}
        run_cutoff = (self._last_logged_stop(item_id=first.get("id"), item_url=first.get("url"),
                                              item_name=first.get("name")) or configured_cutoff)
        run_cutoff = run_cutoff.isoformat() if run_cutoff else None
        self.batch_cutoff_utc = run_cutoff
        try:
            for i, source in enumerate(sources):
                log.info("[profiles %d/%d] %s  (%s)", i + 1, len(sources), source["url"], "all posts" if not cap else f"max {cap} posts")
                t_start = clock()
                info = self._new_row(source["id"], source["name"], source["url"])
                try:
                    t = clock()
                    now = datetime.now(timezone.utc)
                    try:
                        raws, meta = self.browser.collect_posts(source, cap, self.out_dir / "debug",
                                                                max_scrolls=cfg.get("max_scrolls"),
                                                                max_age_days=cfg.get("max_age_days"),
                                                                min_published_at=run_cutoff,
                                                                cutoff_utc=run_cutoff,
                                                                stale_streak_stop=cfg.get("stale_streak_stop"),
                                                                idle_stop_after=cfg.get("stop_after_idle_scrolls"), now=now)
                    except Exception as exc:
                        if not self._browser_connection_closed(exc) or not self._restart_browser():
                            raise
                        log.warning("  profile connection closed; retrying source after browser restart")
                        raws, meta = self.browser.collect_posts(source, cap, self.out_dir / "debug",
                                                                max_scrolls=cfg.get("max_scrolls"),
                                                                max_age_days=cfg.get("max_age_days"),
                                                                min_published_at=run_cutoff,
                                                                cutoff_utc=run_cutoff,
                                                                stale_streak_stop=cfg.get("stale_streak_stop"),
                                                                idle_stop_after=cfg.get("stop_after_idle_scrolls"), now=now)
                    info["scan_sec"] = clock() - t
                    # The collector records the exact effective boundary. Use
                    # the first URL's boundary for every later URL in this
                    # batch, even if a collector/default computes one itself.
                    if run_cutoff is None:
                        run_cutoff = meta.get("cutoff_utc")
                        self.batch_cutoff_utc = run_cutoff
                        if run_cutoff:
                            log.info("  batch cutoff established: %s UTC / %s IST", run_cutoff,
                                     meta.get("cutoff_ist"))
                    info.update(warnings=meta["warnings"], page_title=meta["page_title"], login_wall=meta["login_wall"],
                                cutoff_utc=meta.get("cutoff_utc", run_cutoff),
                                cutoff_ist=meta.get("cutoff_ist"))
                    scan_share = info["scan_sec"] / max(len(raws), 1)
                    collected_at = utc_now()
                    log.info("  %d posts found on the page", len(raws))
                    for raw in raws:
                        record = build_record(raw, source, collected_at, meta.get("page_stats"))
                        if record is None:
                            continue
                        info["scanned"] += 1
                        self.handle(record, info, scan_share)
                except Exception as exc:
                    log.exception("Profile failed: %s", source["url"])
                    info["error"] = f"{type(exc).__name__}: {exc}"
                self._close_row(info, t_start)
                self._write_profile_url_file(source, info)
                log.info("  done in %.1fs | posts=%d with-keywords=%d added=%d updated=%d detailed=%d comments=%d files=%d%s",
                         info["duration_sec"], info["scanned"], info["matched"], info["added"], info["updated"],
                         info["detailed"], info["comments"], info["media_downloaded"],
                         f" WARN: {info['warnings'][0]}" if info["warnings"] else "")
                if i < len(sources) - 1:
                    lo, hi = cfg.get("delay_between_sources_sec", [6, 12])
                    time.sleep(random.uniform(lo, hi))
                    recycle_every = int(cfg.get("recycle_browser_every_sources", 3) or 0)
                    if recycle_every and (i + 1) % recycle_every == 0:
                        self._restart_browser()
        except KeyboardInterrupt:
            log.warning("Interrupted - saving what was collected so far.")
        finally:
            self.finish()

    # ----------------------------------------------------------- KEYWORDS
    def run_search(self, keyword_entries: list[dict], sources: list[dict], hours: float | None = None) -> None:
        cfg = self.cfg
        self.keyword_entries = keyword_entries
        window = hours or cfg.get("window_hours", 24)
        # Resolve the first selected keyword's own checkpoint once. All
        # keywords in a multi-keyword batch intentionally use that boundary.
        run_now = datetime.now(timezone.utc)
        first = keyword_entries[0] if keyword_entries else {}
        previous = self._last_logged_stop(item_id=first.get("id"), item_name=first.get("keyword"))
        run_cutoff = previous.isoformat() if previous else None
        self.batch_cutoff_utc = run_cutoff
        source = {"id": None, "url": SEARCH_SOURCE_URL, "name": None, "fallback_author": False}
        try:
            for i, entry in enumerate(keyword_entries):
                kw = entry["keyword"]
                log.info("[keywords %d/%d] %s  (posts from the last %sh)", i + 1, len(keyword_entries), kw, window)
                t_start = clock()
                info = self._new_row(entry.get("id"), kw, self.browser.search_url(kw))
                try:
                    t = clock()
                    now = run_now
                    try:
                        raws, meta = self.browser.collect_search(
                            kw, window, cfg.get("max_results_per_keyword", 15),
                            self.out_dir / "debug", now=now,
                            max_scrolls=cfg.get("max_scrolls"), cutoff_utc=run_cutoff)
                    except Exception as exc:
                        # A long all-keyword run can outlive the Playwright
                        # driver connection. Continuing with the dead browser
                        # makes every remaining keyword report scanned=0.
                        # Recreate the connection and retry this keyword once,
                        # just as profile collection already does.
                        if not self._browser_connection_closed(exc) or not self._restart_browser():
                            raise
                        log.warning("  keyword connection closed; retrying %s after browser restart", kw)
                        raws, meta = self.browser.collect_search(
                            kw, window, cfg.get("max_results_per_keyword", 15),
                            self.out_dir / "debug", now=now,
                            max_scrolls=cfg.get("max_scrolls"), cutoff_utc=run_cutoff)
                    if run_cutoff is None:
                        run_cutoff = meta.get("cutoff_utc")
                        self.batch_cutoff_utc = run_cutoff
                        log.info("  batch cutoff established: %s UTC / %s IST", run_cutoff,
                                 meta.get("cutoff_ist"))
                    elif meta.get("cutoff_utc") != run_cutoff:
                        log.warning("  collector returned cutoff %s; enforcing batch cutoff %s",
                                    meta.get("cutoff_utc"), run_cutoff)
                    info["scan_sec"] = clock() - t
                    info["warnings"] = meta["warnings"]
                    info["cutoff_utc"] = run_cutoff
                    info["cutoff_ist"] = meta.get("cutoff_ist")
                    if meta["login_wall"]:
                        log.error("Search needs a logged-in session. Fix: uv run python save_session.py")
                        info["error"] = "login required"
                        self._close_row(info, t_start)
                        break
                    scan_share = info["scan_sec"] / max(len(raws), 1)
                    collected_at = utc_now()
                    log.info("  results examined: %d | in window: %d | older: %d | unresolved: %d",
                             meta["seen"], len(raws), meta["stale"], meta.get("unresolved", 0))
                    for raw in raws:
                        record = build_record(raw, source, collected_at, None)
                        if record is None:
                            continue
                        record["page_name"] = record["author_name"]
                        if ((cfg.get("keyword", {}) or {}).get("require_keyword_text_match", False)
                                and record.get("post_text")
                                and not self.classifier.matches_keyword(kw, record["post_text"])):
                            info["irrelevant"] = info.get("irrelevant", 0) + 1
                            continue
                        info["scanned"] += 1
                        self.handle(record, info, scan_share,
                                    cutoff=parse_utc_cutoff(run_cutoff) if run_cutoff else now - timedelta(hours=window),
                                    search_entry=entry)
                except Exception as exc:
                    log.exception("Keyword failed: %s", kw)
                    info["error"] = f"{type(exc).__name__}: {exc}"
                self._close_row(info, t_start)
                self._write_keyword_file(entry, info)
                log.info("  done in %.1fs | examined=%d kept=%d irrelevant=%d (too old: %d) "
                         "comments=%d files=%d", info["duration_sec"], info["scanned"], info["added"] + info["updated"],
                         info.get("irrelevant", 0), info.get("too_old", 0),
                         info["comments"], info["media_downloaded"])
                recycle_every = int((cfg.get("keyword", {}) or {}).get("recycle_browser_every_keywords", 0) or 0)
                if recycle_every and (i + 1) % recycle_every == 0 and i < len(keyword_entries) - 1:
                    log.info("  recycling browser after %d keywords", i + 1)
                    self._restart_browser()
                if i < len(keyword_entries) - 1:
                    lo, hi = cfg.get("delay_between_sources_sec", [6, 12])
                    time.sleep(random.uniform(lo, hi))
        except KeyboardInterrupt:
            log.warning("Interrupted - saving what was collected so far.")
        finally:
            self.finish()
