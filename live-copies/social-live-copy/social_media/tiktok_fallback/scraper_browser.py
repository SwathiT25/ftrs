"""TikTok keyword scraper using a logged-in persistent browser profile (headless-capable).

Reuses config, keywords, 24h filter, dedup, JSON output and monthly logs from scraper.py.
Run login.py once first.
"""
import argparse
import asyncio
import json
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from playwright.async_api import async_playwright

from scraper import CFG, OUT_DIR, load_keywords, load_seen, log, save_seen, to_record

BASE_DIR = Path(__file__).parent
PROFILE = BASE_DIR / "data" / "browser_profile"
SCROLLS = CFG.get("scroll_rounds", 4)


# ---- CHANGED: new helper functions (added) -------------------------------------------
def is_relevant(rec, keyword):
    """True if the keyword (or all its words) appears in caption, hashtags, author name/bio."""
    text = " ".join([
        rec.get("desc") or "",
        " ".join(rec.get("hashtags") or []),
        rec.get("author_username") or "",
        rec.get("author_nickname") or "",
        rec.get("author_signature") or "",
    ]).lower()
    kw = (keyword or "").lower().strip()
    if not kw:
        return False
    if kw in text or kw.replace(" ", "") in text:
        return True
    tokens = [t for t in re.split(r"\W+", kw) if len(t) > 2]
    return bool(tokens) and all(t in text for t in tokens)


def canonical_url(rec):
    """Normal video link (avoids m.tiktok.com share links that give HTTP 403)."""
    user, pid = rec.get("author_username"), rec.get("post_id")
    if user and pid:
        return f"https://www.tiktok.com/@{user}/video/{pid}"
    return rec.get("video_url")
# ---- end of added helpers -------------------------------------------------------------


# ---- CHANGED: captcha handling (added) ------------------------------------------------
CAPTCHA_RE = re.compile(r"Drag the slider|fit the puzzle|Verify to continue|Select 2 objects|Click on the shapes", re.I)


async def captcha_visible(page):
    try:
        return await page.get_by_text(CAPTCHA_RE).first.is_visible(timeout=1500)
    except Exception:
        return False


async def handle_captcha(page, allow_wait):
    """Return True if a captcha is still blocking the page.
    With --show (allow_wait=True) it waits for YOU to solve it in the browser window."""
    if not await captcha_visible(page):
        return False
    if not allow_wait:
        log.warning("   captcha detected in headless mode - cannot solve it. "
                    "Run once with --show, solve it, then run headless again.")
        return True
    wait_s = CFG.get("captcha_wait_seconds", 180)
    log.warning(f"   CAPTCHA shown - please solve it in the browser window (waiting up to {wait_s}s)")
    for _ in range(wait_s // 3):
        await page.wait_for_timeout(3000)
        if not await captcha_visible(page):
            log.info("   captcha solved, continuing")
            await page.reload(wait_until="domcontentloaded")
            await page.wait_for_timeout(5000)
            return False
    log.warning("   captcha not solved in time, skipping this page")
    return True
# ---- end of captcha handling ----------------------------------------------------------


def extract_items(j):
    items = []
    for e in (j.get("data") or []):
        if isinstance(e, dict) and isinstance(e.get("item"), dict):
            items.append(e["item"])
    for e in (j.get("item_list") or j.get("itemList") or []):
        if isinstance(e, dict):
            items.append(e)
    return items


async def collect(ctx, url: str, allow_wait: bool = False):  # CHANGED: allow_wait added
    """Open a page, scroll, and return video dicts from TikTok's own API responses."""
    page = await ctx.new_page()
    responses = []

    def on_resp(r):
        u = r.url
        if "/api/search/" in u or "/api/challenge/item_list" in u:
            responses.append(r)

    page.on("response", on_resp)
    items = []
    failed = False  # CHANGED: tells the retry wrapper that this attempt failed (network/captcha)
    try:
        await page.goto(url, timeout=90000, wait_until="domcontentloaded")
        await page.wait_for_timeout(5000)
        if await handle_captcha(page, allow_wait):  # CHANGED
            return items, "captcha"
        for _ in range(SCROLLS):
            await page.mouse.wheel(0, 2500)
            await page.wait_for_timeout(random.randint(2000, 3500))
        notes = []  # CHANGED: debug notes are printed only if the page ends with 0 items
        for r in responses:
            try:
                j = await r.json()
                found = extract_items(j)
                items.extend(found)
                if not found:
                    notes.append(f"   debug: {r.url.split('?')[0][-45:]} http={r.status} "
                                 f"status_code={j.get('status_code')} msg={j.get('status_msg') or j.get('message')} "
                                 f"keys={list(j.keys())[:8]}")
            except Exception as e:
                notes.append(f"   debug: could not read {r.url.split('?')[0][-45:]} http={r.status} ({type(e).__name__})")
        if not items:
            for n in notes:
                log.info(n)
        if not responses:
            title = (await page.title()) or ""
            if "find this hashtag" in title:  # CHANGED: normal case, not a failure -> no retries
                log.info("   hashtag page does not exist for this keyword")
            else:
                log.warning(f"no API responses captured (page title: '{title}'). Captcha or login expired?")
                failed = True  # CHANGED
    except Exception as e:
        log.warning(f"page error: {type(e).__name__}: {e}")
        failed = True  # CHANGED
    finally:
        await page.close()
    return items, failed  # CHANGED: was "return items"


# ---- CHANGED: new retry wrapper (added) ----------------------------------------------
async def collect_retry(ctx, url: str, allow_wait: bool = False):  # CHANGED: allow_wait added
    """Try the same page again and again on network errors, then give up and return what we have."""
    attempts = CFG.get("retry_attempts", 3)
    lo, hi = CFG.get("retry_wait_seconds", [10, 25])
    items = []
    for n in range(1, attempts + 1):
        items, failed = await collect(ctx, url, allow_wait)
        if items or not failed:
            return items
        if failed == "captcha":  # CHANGED: do not hammer a captcha with retries
            return items
        if n < attempts:
            wait = random.uniform(lo, hi) * n  # wait a bit longer each time
            log.info(f"   attempt {n}/{attempts} failed, retrying in {wait:.0f}s")
            await asyncio.sleep(wait)
    log.warning(f"   gave up after {attempts} attempts, moving to next keyword")
    return items
# ---- end of retry wrapper -------------------------------------------------------------


async def main(args):
    pairs = load_keywords(args.limit_keywords, args.group)
    total = len(pairs)  # CHANGED: --start lets you resume from keyword N
    start = max(args.start or 1, 1)
    pairs = pairs[start - 1:]
    hours = args.hours or CFG["hours_back"]
    cutoff = int((datetime.now(timezone.utc) - timedelta(hours=hours)).timestamp())
    seen = load_seen()
    raw_saved = False
    stats = {"keywords": len(pairs), "fetched": 0, "too_old": 0, "duplicates": 0, "new": 0,
             "not_relevant": 0}  # CHANGED: added "not_relevant" counter
    headless = False if args.show else CFG["headless"]
    log.info(f"=== browser run start | {len(pairs)} keywords (from #{start} of {total}) | last {hours}h | headless={headless} ===")
    # CHANGED: with "single_output_file" in config.json, every batch is added to the SAME json file
    single = CFG.get("single_output_file")
    out = OUT_DIR / single if single else OUT_DIR / f"tiktok_{datetime.now():%Y-%m-%d_%H%M%S}.json"
    started_at = datetime.now(timezone.utc).isoformat()
    new_records, run_ids = [], set()
    prev_summary, prev_runs = {}, []
    if single and out.exists():
        try:
            prev = json.loads(out.read_text(encoding="utf-8"))
            new_records = list(prev.get("videos", []))
            prev_summary = prev.get("summary", {})
            prev_runs = prev.get("runs", [])
            run_ids = {r["post_id"] for r in new_records}
            log.info(f"   continuing {out.name}: {len(new_records)} videos already saved")
        except Exception as e:
            broken = out.with_name(out.stem + "_unreadable.json")
            out.replace(broken)
            log.warning(f"could not read {out.name} ({e}); moved it to {broken.name} and starting a new file")
    empty_streak = 0
    max_empty = CFG.get("stop_after_empty_keywords", 8)
    status = "completed"

    def flush():
        """Save results + seen ids so far (called after every keyword)."""
        save_seen(seen | run_ids)
        totals = {k: prev_summary.get(k, 0) + v for k, v in stats.items()}  # CHANGED: totals over all batches
        totals["total_videos"] = len(new_records)
        run_info = {"started_at_utc": started_at, "from_keyword": start, "status": status, "stats": dict(stats)}
        out.write_text(json.dumps({
            "run_at_utc": datetime.now(timezone.utc).isoformat(),
            "window_hours": hours,
            "status": status,
            "summary": totals,
            "runs": prev_runs + [run_info],
            "videos": sorted(new_records, key=lambda r: r["created_ts"], reverse=True),
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            str(PROFILE), headless=headless, channel="chrome",
            chromium_sandbox=True,
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled"],
            viewport={"width": 1280, "height": 900},
        )
        for i, (group, kw) in enumerate(pairs, start):  # CHANGED: numbering starts at --start
            log.info(f"[{i}/{total}] ({group}) '{kw}'")
            items = await collect_retry(ctx, f"https://www.tiktok.com/search/video?q={quote(kw)}", allow_wait=not headless)  # CHANGED: was collect
            if not items and CFG["use_hashtag_fallback"]:
                tag = re.sub(r"[^a-z0-9]", "", kw.lower())
                if tag:
                    items = await collect_retry(ctx, f"https://www.tiktok.com/tag/{tag}", allow_wait=not headless)  # CHANGED: was collect
            log.info(f"   captured {len(items)} items")
            empty_streak = empty_streak + 1 if not items else 0
            if items and not raw_saved and CFG.get("save_raw_sample", True):
                (BASE_DIR / "data" / "raw_sample.json").write_text(
                    json.dumps(items[:3], ensure_ascii=False, indent=2), encoding="utf-8")
                raw_saved = True
            stats["fetched"] += len(items)
            for d in items:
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
                    # CHANGED: the 3 lines below are new
                    rec["video_url"] = canonical_url(rec)
                    rec["keyword_match"] = is_relevant(rec, kw)
                    if not rec["keyword_match"]:
                        stats["not_relevant"] += 1
                    run_ids.add(rec["post_id"])
                    new_records.append(rec)
                    stats["new"] += 1
            flush()
            if max_empty and empty_streak >= max_empty:
                status = "stopped_early_possible_block_or_login_expired"
                log.error(f"{empty_streak} keywords in a row returned nothing - TikTok may be blocking "
                          "or the login expired. Stopping to protect the account. Run login.py, then try again.")
                break
            await asyncio.sleep(random.uniform(*CFG["delay_between_keywords"]))
        await ctx.close()

    flush()
    log.info(f"=== run {status} | {stats} | saved {out.name} ===")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit-keywords", type=int)
    ap.add_argument("--group")
    ap.add_argument("--hours", type=int)
    ap.add_argument("--start", type=int, help="resume from keyword number N (1 = first)")  # CHANGED
    ap.add_argument("--show", action="store_true", help="show the browser window (debug)")
    asyncio.run(main(ap.parse_args()))