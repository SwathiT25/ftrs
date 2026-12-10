#!/usr/bin/env python3
"""
Playwright Discord keyword scraper (headless, channel-first).

Flow per server:
  1. list every channel in the sidebar (text, announcement, forum, media)
  2. open each channel, scroll back to the cutoff, collect messages / forum posts / threads
  3. keyword-match locally against text + embeds + attachment names + forwarded messages
  4. dedup and write JSON

(The Discord search-box keyword pre-selection has been removed. Every channel is crawled.)

Optional config.json keys:
  headless                (default true)
  matched_only            (default true)   only save messages that match keywords.json
  visit_threads           (default true)
  max_channels_per_server (default 200)
  max_scrolls_per_channel (default 40)
  channel_timeout_seconds (default 180)
  server_timeout_seconds  (default 3600)
  delay_seconds           (default [1.0, 2.5])

Usage:
  python scrape.py --discover
  python scrape.py                       # one run, headless
  python scrape.py --headed
  python scrape.py --loop 60
  python scrape.py --servers 624955124824932372 --hours 12
"""
import argparse, asyncio, json, logging, random, re
from datetime import datetime, timezone, timedelta
from playwright.async_api import async_playwright

from social_media.discord_scraper.discord_scraper.dscrape.common import ROOT, load_config, msg_text, parse_ts, snowflake_dt
from social_media.discord_scraper.discord_scraper.dscrape.logsetup import setup_logging
from social_media.discord_scraper.discord_scraper.dscrape.matcher import Matcher
from social_media.discord_scraper.discord_scraper.dscrape.output import make_record, write_output
from social_media.discord_scraper.discord_scraper.dscrape.store import Store

log = logging.getLogger("scrape")
MSG_RE = re.compile(r"/api/v\d+/channels/(\d+)/messages(?:\?|$)")
THR_RE = re.compile(r"/api/v\d+/channels/(\d+)/threads/search")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")

JS_GUILDS = """() => [...document.querySelectorAll('[data-list-item-id^="guildsnav___"]')].map(e => ({
  id: e.getAttribute('data-list-item-id').split('___')[1],
  name: ((e.getAttribute('aria-label') || e.innerText || '').split('\\n')[0]).trim()
})).filter(x => /^\\d+$/.test(x.id))"""

JS_CHANNEL_LINKS = """(gid) => [...document.querySelectorAll(`a[href^="/channels/${gid}/"]`)].map(a => ({
  href: a.getAttribute('href'), label: (a.getAttribute('aria-label') || a.innerText || '').trim()
}))"""

JS_EXPAND = """() => document.querySelectorAll('[aria-label="Channels"] [aria-expanded="false"]').forEach(e => { try { e.click() } catch(_){} })"""

JS_SCROLL_ANCESTOR = """([sel, dy]) => { const n = document.querySelector(sel); if (!n) return false;
  let el = n; while (el && el.scrollHeight <= el.clientHeight + 5) el = el.parentElement;
  if (!el) return false; el.scrollTop = (dy === 'top') ? 0 : el.scrollTop + dy; return true; }"""

JS_SCROLL_FORUM = """() => { let moved = false;
  const root = document.querySelector('main') || document.body;
  root.querySelectorAll('*').forEach(el => { if (el.scrollHeight > el.clientHeight + 80 && el.clientHeight > 200) { el.scrollTop = el.scrollHeight; moved = true; } });
  return moved; }"""

TYPE_RE = re.compile(r"^(.*?)\s*\(([^()]*)\)\s*$")
PREFIX_RE = re.compile(r"^(?:unread messages|unread|mentions?|\d+ mentions?)\s*,\s*", re.I)
SUFFIX_RE = re.compile(r",?\s*(?:(?:screenshare|voice call|video call|stream|live)\s+active\s*)+$", re.I)


def clean_label(s):
    s = (s or "").strip()
    prev = None
    while prev != s:
        prev = s
        s = PREFIX_RE.sub("", s)
        s = SUFFIX_RE.sub("", s)
    return s.strip()


# ---------------------------------------------------------------- message text (text, embeds, video, forwards)
def _embed_parts(e, text_parts, urls):
    for k in ("title", "description", "url"):
        if e.get(k):
            text_parts.append(str(e[k]))
    for k in ("author", "footer", "provider"):
        v = e.get(k) or {}
        if v.get("name"):
            text_parts.append(str(v["name"]))
        if v.get("text"):
            text_parts.append(str(v["text"]))
    for f in e.get("fields") or []:
        text_parts.append(f"{f.get('name', '')} {f.get('value', '')}")
    for k in ("video", "image", "thumbnail"):
        v = e.get(k) or {}
        u = v.get("url") or v.get("proxy_url")
        if u:
            urls.append(u)
    if e.get("url"):
        urls.append(e["url"])


def full_text_and_media(m):
    """All searchable text of a message + list of media/links (attachments, embed video/image urls)."""
    parts, urls = [], []
    try:
        base = msg_text(m)
        if base:
            parts.append(base)
    except Exception:
        pass
    if m.get("content"):
        parts.append(m["content"])
    for e in m.get("embeds") or []:
        _embed_parts(e, parts, urls)
    for a in m.get("attachments") or []:
        if a.get("filename"):
            parts.append(a["filename"])
        if a.get("description"):
            parts.append(a["description"])
        if a.get("url"):
            urls.append(a["url"])
    for s in m.get("message_snapshots") or []:          # forwarded messages
        sm = s.get("message") or {}
        if sm.get("content"):
            parts.append(sm["content"])
        for e in sm.get("embeds") or []:
            _embed_parts(e, parts, urls)
        for a in sm.get("attachments") or []:
            if a.get("filename"):
                parts.append(a["filename"])
            if a.get("url"):
                urls.append(a["url"])
    ref = m.get("referenced_message") or {}
    if ref.get("content"):
        parts.append(ref["content"])
    seen, uniq = set(), []
    for p in parts:
        if p and p not in seen:
            seen.add(p)
            uniq.append(p)
    return "\n".join(uniq), list(dict.fromkeys(urls))


# ---------------------------------------------------------------- config helpers
def load_known_servers():
    p = ROOT / "config" / "known_servers.json"
    if not p.exists():
        return None
    d = json.loads(p.read_text(encoding="utf-8"))
    if isinstance(d, dict) and isinstance(d.get("servers"), (list, dict)):
        d = d["servers"]
    ids = []
    if isinstance(d, dict):
        ids = [str(k) for k in d if str(k).isdigit()]
    elif isinstance(d, list):
        for i in d:
            if isinstance(i, (str, int)):
                ids.append(str(i))
            elif isinstance(i, dict):
                v = i.get("id") or i.get("server_id") or i.get("guild_id")
                if v:
                    ids.append(str(v))
    return [i for i in ids if i.isdigit()] or None


# ---------------------------------------------------------------- monthly logging
def month_dir(base):
    d = base / datetime.now().strftime("%Y-%m")
    d.mkdir(parents=True, exist_ok=True)
    return d


class MonthlyFileHandler(logging.Handler):
    def __init__(self, base, level=logging.INFO):
        super().__init__(level)
        self.base = base
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))

    def emit(self, record):
        try:
            month = datetime.now().strftime("%Y-%m")
            path = month_dir(self.base) / f"scrape_{month}.log"
            with open(path, "a", encoding="utf-8") as f:
                f.write(self.format(record) + "\n")
        except Exception:
            self.handleError(record)


# ---------------------------------------------------------------- network capture
class Net:
    def __init__(self):
        self.msgs = {}          # channel_id -> {message_id: message}
        self.threads = {}       # parent_channel_id -> {thread_id: thread}
        self.pending = set()

    def handle(self, resp):
        t = asyncio.ensure_future(self.on_response(resp))
        self.pending.add(t)
        t.add_done_callback(self.pending.discard)

    async def drain(self, timeout=4):
        if self.pending:
            await asyncio.wait(list(self.pending), timeout=timeout)

    async def _json(self, resp):
        return await asyncio.wait_for(resp.json(), timeout=10)

    async def on_response(self, resp):
        try:
            if resp.request.method != "GET" or resp.status != 200:
                return
            url = resp.url
            m = MSG_RE.search(url)
            if m:
                data = await self._json(resp)
                if isinstance(data, list):
                    d = self.msgs.setdefault(m.group(1), {})
                    for x in data:
                        d[x["id"]] = x
                return
            m = THR_RE.search(url)
            if m:
                data = await self._json(resp)
                d = self.threads.setdefault(m.group(1), {})
                for t in data.get("threads", []):
                    d[t["id"]] = t
                for fm in data.get("first_messages") or []:
                    self.msgs.setdefault(fm["channel_id"], {})[fm["id"]] = fm
        except Exception as e:
            log.debug("response parse failed: %s", e)


async def pause(cfg, mult=1.0):
    lo, hi = cfg["delay_seconds"]
    await asyncio.sleep(random.uniform(lo, hi) * mult)


async def _route(route):
    if route.request.resource_type in ("image", "media", "font"):
        await route.abort()
    else:
        await route.continue_()


async def launch(p, cfg):
    headless = bool(cfg.get("headless", True))
    args = ["--disable-blink-features=AutomationControlled",
            "--disable-dev-shm-usage",
            "--window-size=1600,1000"]
    if not headless:
        args.append("--start-maximized")
    profile = str(ROOT / cfg["profile_dir"])
    if "onedrive" in profile.lower():
        log.warning("profile_dir is inside OneDrive (%s). This can hang Chromium; "
                    "prefer an absolute path like C:/discord_profile.", profile)
    last = None
    for channel in ("chromium", None):
        kw = dict(headless=headless, viewport={"width": 1600, "height": 1000}, user_agent=UA,
                  locale="en-US", args=args, ignore_default_args=["--enable-automation"], timeout=60000)
        if channel:
            kw["channel"] = channel
        try:
            log.info("launching chromium (channel=%s headless=%s)", channel or "bundled", headless)
            ctx = await asyncio.wait_for(p.chromium.launch_persistent_context(profile, **kw), timeout=90)
            ctx.set_default_timeout(15000)
            ctx.set_default_navigation_timeout(30000)
            await ctx.route("**/*", _route)    # no images/video/fonts downloaded: we only need API JSON
            return ctx
        except Exception as e:
            last = e
            log.warning("launch with channel=%s failed: %s", channel or "bundled", str(e)[:200])
    raise RuntimeError(f"could not launch browser: {last}")


async def safe_close(ctx):
    try:
        await ctx.close()
    except Exception as e:
        log.debug("context close ignored: %s", e)


async def discover_guilds(page):
    seen = {}
    for _ in range(12):
        for g in await page.evaluate(JS_GUILDS):
            seen.setdefault(g["id"], clean_label(g["name"]))
        if not await page.evaluate(JS_SCROLL_ANCESTOR, ['[data-list-item-id^="guildsnav___"]', 400]):
            break
        await asyncio.sleep(0.4)
    return seen


async def list_channels(page, gid, limit):
    await page.evaluate(JS_EXPAND)
    out = {}
    for _ in range(10):
        for l in await page.evaluate(JS_CHANNEL_LINKS, gid):
            m = re.match(rf"^/channels/{gid}/(\d+)", l["href"])
            if not m or m.group(1) in out:
                continue
            tm = TYPE_RE.match(l["label"])
            name, ctype = (tm.group(1), tm.group(2).lower()) if tm else (l["label"], "text channel")
            out[m.group(1)] = (clean_label(name) or m.group(1), ctype)
        if not await page.evaluate(JS_SCROLL_ANCESTOR, [f'a[href^="/channels/{gid}/"]', 500]):
            break
        await asyncio.sleep(0.4)
    keep = {c: v for c, v in out.items() if "voice" not in v[1] and "stage" not in v[1]}
    return dict(list(keep.items())[:limit])


async def open_channel(page, net, gid, cid):
    await net.drain()
    loc = page.locator(f'a[href="/channels/{gid}/{cid}"]')
    try:
        if await loc.count():
            await loc.first.click(timeout=3000)
            await page.wait_for_url(re.compile(cid), timeout=4000)
        else:
            raise RuntimeError("not in sidebar")
    except Exception:
        await page.goto(f"https://discord.com/channels/{gid}/{cid}", wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(2.0)
    await net.drain()


# ---------------------------------------------------------------- scrolling / harvesting
async def scroll_messages(page, net, cid, cutoff, cfg):
    last, stale = -1, 0
    for _ in range(cfg["max_scrolls_per_channel"]):
        await net.drain()
        msgs = net.msgs.get(cid, {})
        if msgs and min(parse_ts(m["timestamp"]) for m in msgs.values()) < cutoff:
            return
        stale = stale + 1 if len(msgs) == last else 0
        if stale >= 3:
            return
        last = len(msgs)
        await page.evaluate(JS_SCROLL_ANCESTOR, ['ol[data-list-id="chat-messages"]', "top"])
        await pause(cfg, 0.6)


async def scroll_forum(page, net, cid, cutoff, cfg):
    last, stale = -1, 0
    for _ in range(cfg["max_scrolls_per_channel"]):
        await net.drain()
        ts = net.threads.get(cid, {})
        if ts and min(snowflake_dt(t.get("last_message_id") or t["id"]) for t in ts.values()) < cutoff:
            return
        stale = stale + 1 if len(ts) == last else 0
        if stale >= 3:
            return
        last = len(ts)
        await page.evaluate(JS_SCROLL_FORUM)
        await pause(cfg, 0.6)


async def open_threads_popout(page):
    try:
        await page.locator('[aria-label="Threads"]').first.click(timeout=1500)
        await asyncio.sleep(1.5)
        await page.keyboard.press("Escape")
    except Exception:
        pass


def harvest(net, cid, info, cutoff, matcher, store, records, stats, matched_only):
    msgs = sorted(net.msgs.get(cid, {}).values(), key=lambda m: int(m["id"]))
    for m in msgs:
        if parse_ts(m["timestamp"]) < cutoff:
            continue
        stats["messages_seen"] += 1
        text, media = full_text_and_media(m)
        if info.get("title") and m["id"] == cid:
            text = info["title"] + "\n" + text
        hits = matcher.match(text)
        if not hits and matched_only:
            continue
        is_new, reason = store.check(m["id"], text)
        if not is_new:
            stats[reason] += 1
            continue
        if media:
            stats["with_media"] += 1
        content = m.get("content", "")
        if info.get("title") and m["id"] == cid:
            content = info["title"] + "\n" + content
        records.append(make_record(
            server_id=info["gid"], server_name=info["gname"], channel_id=cid,
            channel_name=info["name"], kind=info["kind"], parent_id=info.get("parent"),
            msg_id=m["id"], author=(m.get("author") or {}).get("username"),
            timestamp=m["timestamp"], content=content, matched=hits,
            attachments=media,
            embeds=len(m.get("embeds") or [])))
        stats["records"] += 1


# ---------------------------------------------------------------- per-server scrape
async def scrape_guild(page, net, gid, gname, cutoff, cfg, matcher, store, records, stats):
    await net.drain()
    await page.goto(f"https://discord.com/channels/{gid}", wait_until="domcontentloaded", timeout=30000)
    try:
        await page.wait_for_selector(f'a[href^="/channels/{gid}/"]', timeout=30000)
    except Exception:
        shot = month_dir(ROOT / "logs") / f"fail_{gid}.png"
        try:
            await page.screenshot(path=str(shot))
        except Exception:
            pass
        log.warning("[%s] no channel list (not a member / blocked / rules screening). screenshot=%s", gname, shot)
        stats["servers_skipped"] += 1
        return
    channels = await list_channels(page, gid, cfg["max_channels_per_server"])
    log.info("[%s] %d channels in sidebar", gname, len(channels))

    visited_threads = set()
    channel_timeout = cfg.get("channel_timeout_seconds", 180)

    async def do_thread(t, parent_id, parent_name, kind):
        tid = t["id"]
        if tid in visited_threads:
            return
        visited_threads.add(tid)
        if snowflake_dt(t.get("last_message_id") or tid) < cutoff:
            return
        stats["threads_visited"] += 1
        await open_channel(page, net, gid, tid)
        await scroll_messages(page, net, tid, cutoff, cfg)
        harvest(net, tid, {"gid": gid, "gname": gname, "name": f"{parent_name} / {t.get('name', tid)}",
                           "kind": kind, "parent": parent_id, "title": t.get("name")},
                cutoff, matcher, store, records, stats, cfg["matched_only"])
        await pause(cfg)

    async def process(cid, name, ctype):
        await open_channel(page, net, gid, cid)
        if "forum" in ctype or "media" in ctype:
            await scroll_forum(page, net, cid, cutoff, cfg)
            for t in list(net.threads.get(cid, {}).values()):
                await do_thread(t, cid, name, "forum_post")
        else:
            await scroll_messages(page, net, cid, cutoff, cfg)
            harvest(net, cid, {"gid": gid, "gname": gname, "name": name, "kind": "text"},
                    cutoff, matcher, store, records, stats, cfg["matched_only"])
            if cfg["visit_threads"]:
                await open_threads_popout(page)
                await net.drain()
                for t in list(net.threads.get(cid, {}).values()):
                    await do_thread(t, cid, name, "thread")
        await pause(cfg)

    for i, (cid, (name, ctype)) in enumerate(channels.items(), 1):
        before = stats["records"]
        try:
            log.info("[%s] (%d/%d) #%s [%s]", gname, i, len(channels), name, ctype)
            stats["channels_visited"] += 1
            await asyncio.wait_for(process(cid, name, ctype), timeout=channel_timeout)
        except asyncio.TimeoutError:
            log.warning("[%s #%s] timed out after %ss, keeping what was collected", gname, name, channel_timeout)
            stats["timeouts"] += 1
            try:
                if "forum" in ctype or "media" in ctype:
                    for t in list(net.threads.get(cid, {}).values()):
                        if t["id"] in net.msgs:
                            harvest(net, t["id"], {"gid": gid, "gname": gname,
                                                   "name": f"{name} / {t.get('name', t['id'])}",
                                                   "kind": "forum_post", "parent": cid, "title": t.get("name")},
                                    cutoff, matcher, store, records, stats, cfg["matched_only"])
                else:
                    harvest(net, cid, {"gid": gid, "gname": gname, "name": name, "kind": "text"},
                            cutoff, matcher, store, records, stats, cfg["matched_only"])
            except Exception as e:
                log.warning("[%s #%s] partial harvest failed: %s", gname, name, e)
        except Exception as e:
            log.warning("[%s #%s] failed: %s", gname, name, str(e)[:200])
            stats["errors"] += 1
        log.info("[%s] #%s -> %d new matched records (total %d)", gname, name,
                 stats["records"] - before, stats["records"])


class Counter(dict):
    def __missing__(self, k): return 0


async def run_once(cfg, matcher, store, only_servers=None):
    cutoff = datetime.now(timezone.utc) - timedelta(hours=cfg["window_hours"])
    records, stats = [], Counter()
    log.info("run start; window=%sh cutoff=%s headless=%s mode=crawl all channels",
             cfg["window_hours"], cutoff.isoformat(), cfg.get("headless", True))
    async with async_playwright() as p:
        ctx = await launch(p, cfg)
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            net = Net(); page.on("response", net.handle)
            await page.goto("https://discord.com/channels/@me", wait_until="domcontentloaded", timeout=30000)
            try:
                await page.wait_for_selector('[data-list-item-id^="guildsnav___"]', timeout=60000)
            except Exception:
                shot = month_dir(ROOT / "logs") / "fail_login.png"
                try:
                    await page.screenshot(path=str(shot))
                except Exception:
                    pass
                raise SystemExit(f"Not logged in (or Discord blocked headless). Run: python login.py  | see {shot}")
            guilds = await discover_guilds(page)
            want = only_servers or load_known_servers() or cfg.get("server_ids") or "all"
            targets = {g: n for g, n in guilds.items()
                       if (want == "all" or g in want) and g not in cfg.get("exclude_server_ids", [])}
            if want != "all":
                missing = [g for g in want if g not in guilds]
                if missing:
                    log.warning("%d requested server(s) not joined by this account (skipped): %s",
                                len(missing), ", ".join(missing))
            log.info("servers to scrape: %d of %d joined", len(targets), len(guilds))
            try:
                for gid, gname in targets.items():
                    stats["servers_visited"] += 1
                    try:
                        await asyncio.wait_for(
                            scrape_guild(page, net, gid, gname, cutoff, cfg, matcher, store, records, stats),
                            timeout=cfg.get("server_timeout_seconds", 3600))
                    except asyncio.TimeoutError:
                        log.warning("[%s] server timed out, moving on", gname)
                        stats["timeouts"] += 1
                    except Exception as e:
                        log.warning("[%s] server failed: %s", gname, str(e)[:200])
                        stats["errors"] += 1
            finally:
                try:
                    await net.drain()
                except Exception:
                    pass
                run_file = write_output(ROOT / "output", records,
                                        {"window_hours": cfg["window_hours"], "cutoff": cutoff.isoformat(),
                                         "stats": dict(stats), "servers": targets})
                log.info("run done: %s -> %s", dict(stats), run_file)
        finally:
            await safe_close(ctx)
    try:
        store.prune(cfg["dedup_prune_days"])
    except Exception as e:
        log.warning("prune failed: %s", e)


async def discover_only(cfg):
    async with async_playwright() as p:
        ctx = await launch(p, cfg)
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto("https://discord.com/channels/@me", wait_until="domcontentloaded")
            await page.wait_for_selector('[data-list-item-id^="guildsnav___"]', timeout=60000)
            for gid, name in (await discover_guilds(page)).items():
                print(gid, name)
        finally:
            await safe_close(ctx)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--discover", action="store_true")
    ap.add_argument("--loop", type=int, metavar="MINUTES")
    ap.add_argument("--hours", type=float)
    ap.add_argument("--servers", nargs="*")
    ap.add_argument("--headed", action="store_true", help="show the browser window (default: headless)")
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    cfg = load_config()
    cfg.setdefault("matched_only", True)
    cfg.setdefault("visit_threads", True)
    cfg.setdefault("max_scrolls_per_channel", 40)
    cfg.setdefault("max_channels_per_server", 200)
    cfg.setdefault("delay_seconds", [1.0, 2.5])
    if a.hours: cfg["window_hours"] = a.hours
    cfg["headless"] = cfg.get("headless", True) and not a.headed
    setup_logging(ROOT / "logs", a.debug)
    logging.getLogger().addHandler(MonthlyFileHandler(ROOT / "logs", logging.DEBUG if a.debug else logging.INFO))
    if a.discover:
        return asyncio.run(discover_only(cfg))
    matcher = Matcher(ROOT / "config" / "keywords.json")
    store = Store(ROOT / "data" / "seen.db", cfg["dedup_content_min_len"])
    while True:
        asyncio.run(run_once(cfg, matcher, store, a.servers))
        if not a.loop:
            break
        asyncio.run(asyncio.sleep(a.loop * 60))


if __name__ == "__main__":
    main()