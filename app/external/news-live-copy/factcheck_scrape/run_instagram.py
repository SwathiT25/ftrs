"""Instagram: scrape profile history (3 years) for the fact-checker accounts.

Same technique as vendor/instagram/src/monitor_profiles.py (Playwright + saved session +
interception of graphql / feed/user responses, WARP proxy), but scrolls the profile grid
deeply instead of 2 scrolls / last 24h. Own session copy, no DB. Writes raw/instagram_<site>.jsonl.

usage: run_instagram.py [handle ...]      (default: all instagram sources)
"""
import asyncio, json, os, random, re, sys, time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common
from playwright.async_api import async_playwright
try:
    from playwright_stealth import stealth_async
except Exception:
    stealth_async = None

VENDOR = HERE / "vendor" / "instagram"
for ln in (VENDOR / ".env").read_text().splitlines():
    if "=" in ln and not ln.startswith("#"):
        k, v = ln.split("=", 1); os.environ.setdefault(k.strip(), v.strip().strip("'\""))

LOG = (HERE / "logs" / "instagram.log").open("a", encoding="utf-8")
def log(*a):
    m = f"{datetime.now():%H:%M:%S} " + " ".join(str(x) for x in a)
    print(m, flush=True); LOG.write(m + "\n"); LOG.flush()

CUTOFF_TS = int(common.start_date_utc().replace(tzinfo=timezone.utc).timestamp())
MAX_IDLE_SCROLLS = 8        # stop after this many scrolls that add no new posts
MAX_SECONDS_PER_PROFILE = 3 * 3600


def extract_nodes(data, out):
    """Find post nodes anywhere in a graphql/feed response (same idea as the vendored scraper)."""
    if isinstance(data, dict):
        if ("taken_at_timestamp" in data or "taken_at" in data) and ("shortcode" in data or "code" in data):
            out.append(data); return
        for v in data.values():
            if isinstance(v, (dict, list)):
                extract_nodes(v, out)
    elif isinstance(data, list):
        for v in data:
            extract_nodes(v, out)


def parse_node(n):
    ts = n.get("taken_at_timestamp") or n.get("taken_at")
    code = n.get("shortcode") or n.get("code")
    if not ts or not code:
        return None
    cap = ""
    ed = n.get("edge_media_to_caption")
    if ed and ed.get("edges"):
        cap = ed["edges"][0].get("node", {}).get("text", "")
    elif n.get("caption"):
        c = n["caption"]; cap = c.get("text", "") if isinstance(c, dict) else str(c)
    owner = n.get("owner") or n.get("user") or {}
    likes = (n.get("edge_media_preview_like") or n.get("edge_liked_by") or {}).get("count", n.get("like_count"))
    comments = (n.get("edge_media_to_comment") or n.get("edge_media_preview_comment") or {}).get("count", n.get("comment_count"))
    img = n.get("display_url") or ""
    if not img:
        cands = (n.get("image_versions2") or {}).get("candidates") or []
        img = cands[0].get("url", "") if cands else (n.get("thumbnail_src") or "")
    images = [img] if img else []
    for cm in n.get("carousel_media") or []:
        c = ((cm.get("image_versions2") or {}).get("candidates") or [{}])[0].get("url")
        if c and c not in images:
            images.append(c)
    for sc in (n.get("edge_sidecar_to_children") or {}).get("edges", []):
        c = sc.get("node", {}).get("display_url")
        if c and c not in images:
            images.append(c)
    vids = []
    vv = n.get("video_versions") or []
    if vv:
        vids.append(vv[0].get("url", ""))
    elif n.get("video_url"):
        vids.append(n["video_url"])
    is_reel = n.get("product_type") == "clips"
    return dict(code=code, ts=int(ts), caption=cap, username=(owner.get("username") or ""),
                likes=likes, comments=comments, images=images, videos=[v for v in vids if v],
                is_reel=is_reel, pinned=bool(n.get("timeline_pin_info")),
                location=((n.get("location") or {}).get("name") or ""))


async def scrape_profile(ctx, handle):
    page = await ctx.new_page()
    if stealth_async:
        await stealth_async(page)
    found, skipped_other = {}, 0
    state = {"batches": 0, "limited": False}

    async def on_resp(resp):
        nonlocal skipped_other
        u = resp.url
        if resp.status == 429:
            state["limited"] = True
        if "graphql" in u or "/api/v1/feed/user/" in u:
            try:
                body = await resp.json()
            except Exception:
                return
            nodes = []; extract_nodes(body, nodes)
            for n in nodes:
                p = parse_node(n)
                if not p:
                    continue
                if p["username"] and p["username"].lower() != handle.lower():
                    skipped_other += 1; continue
                if p["code"] not in found:
                    found[p["code"]] = p; state["batches"] += 1
    page.on("response", on_resp)

    await page.goto(f"https://www.instagram.com/{handle}/", wait_until="domcontentloaded", timeout=90000)
    await page.wait_for_timeout(random.randint(7000, 11000))
    if "/accounts/login" in page.url or "challenge" in page.url:
        log(f"[{handle}] LOGIN WALL / CHALLENGE ({page.url}) -> session not usable"); await page.close()
        return None

    t0, idle, last_n = time.time(), 0, 0
    while time.time() - t0 < MAX_SECONDS_PER_PROFILE:
        # newest-first feed: once a whole stretch is older than cutoff we are done
        nonpinned = [p for p in found.values() if not p["pinned"]]
        if nonpinned and min(p["ts"] for p in nonpinned) < CUTOFF_TS:
            log(f"[{handle}] reached cutoff with {len(found)} posts"); break
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await page.mouse.wheel(0, random.randint(800, 1800))
        await page.wait_for_timeout(random.randint(3500, 7000))
        if state["limited"]:
            log(f"[{handle}] HTTP 429 -> sleeping 5 min"); state["limited"] = False
            await asyncio.sleep(300)
        if len(found) == last_n:
            idle += 1
            if idle >= MAX_IDLE_SCROLLS:
                log(f"[{handle}] no new posts for {idle} scrolls -> end of grid/blocked ({len(found)} posts)"); break
        else:
            idle, last_n = 0, len(found)
            if len(found) % 60 < 12:
                oldest = min(p["ts"] for p in found.values())
                log(f"[{handle}] {len(found)} posts, oldest {datetime.fromtimestamp(oldest, timezone.utc):%Y-%m-%d}")
    log(f"[{handle}] other-owner nodes skipped: {skipped_other}")
    await page.close()
    return list(found.values())


async def main(only):
    todo = [(site, h) for pf, site, h in common.SOURCES if pf == "instagram" and (not only or h in only)]
    async with async_playwright() as pw:
        proxy = os.getenv("INSTAGRAM_PROXY")
        browser = await pw.chromium.launch(headless=True, args=["--no-sandbox"],
                                           **({"proxy": {"server": proxy}} if proxy else {}))
        ctx = await browser.new_context(
            storage_state=str(VENDOR / "data" / "sessions" / "session.json"),
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
        warm = await ctx.new_page()
        await warm.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=90000)
        await warm.wait_for_timeout(6000); await warm.close()
        for site, handle in todo:
            log(f"=== {handle} ({site})")
            try:
                posts = await scrape_profile(ctx, handle)
            except Exception as e:
                log(f"[{handle}] ERROR {type(e).__name__}: {e}"); continue
            if posts is None:
                break   # login wall: stop everything, do not hammer
            recs = []
            for p in posts:
                if p["ts"] < CUTOFF_TS:
                    continue
                pub = datetime.fromtimestamp(p["ts"], timezone.utc).isoformat(timespec="seconds")
                kind = "reel" if p["is_reel"] else "p"
                recs.append(common.build_record(
                    platform="instagram", site=site, native_id=p["code"],
                    url=f"https://www.instagram.com/{kind}/{p['code']}/", text=p["caption"], published=pub,
                    author=handle,
                    images=[{"url": u, "alt": "", "caption": "", "role": "lead" if i == 0 else ""} for i, u in enumerate(p["images"])],
                    videos=[{"url": u} for u in p["videos"]],
                    extra={"likes": p["likes"], "comments": p["comments"], "is_reel": p["is_reel"],
                           "pinned": p["pinned"], "location": p["location"]}))
            path = common.write_raw(f"instagram_{site}_{handle}".lower(), recs)
            log(f"[{handle}] saved {len(recs)} posts within 3y -> {path.name}")
            await asyncio.sleep(random.randint(45, 90))   # pause between accounts
        await browser.close()

asyncio.run(main(set(sys.argv[1:])))
