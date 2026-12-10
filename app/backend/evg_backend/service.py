"""EVG read API: queries over evg_implementation_testing. Read-only; every handler takes parse_qs-shaped params ({key: [values]}).

* Connection per query, read-only session, statement_timeout 20 s, search_path pinned to the EVG schema (modelled on s2grid service_v41.q_v41).
* Windows are anchored to the DATA horizon (max event last_seen), not to wall-clock time, so a stalled feed still shows its last days.
* Cache (120 s TTL) is keyed by the last successful pipeline_run id, so a new tick invalidates everything at once.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from . import config

logger = logging.getLogger("backend.evg")

CACHE_TTL = 120
_cache: dict = {}
_cache_lock = threading.Lock()
_run_id_cache = {"t": 0.0, "v": None}

LANES = ("trusted", "gdelt", "satp")
# Domain names of the TME taxonomy (taxonomy_v41.json, tier "domain"); the frontend carries the same table in lib/evg.js.
DOMAIN_NAMES = {
    "D00": "Non-relevant / Other", "D01": "Conflict, Coercion & Security", "D02": "Political, Diplomatic & Governance",
    "D03": "Economic, Trade & Infrastructure", "D04": "Maritime Security & Operations", "D05": "Military & Defence",
    "D06": "Borders, Territory & Transboundary Resources", "D07": "Technology, Cyber & Hybrid Security",
    "D08": "Humanitarian & Civilian Security", "D09": "Terrorism, Insurgency & Internal Security",
}
LEVEL_FOR_ZOOM = {0: 2, 1: 2, 2: 3, 3: 4, 4: 4, 5: 5, 6: 6, 7: 7, 8: 8, 9: 9, 10: 10, 11: 11, 12: 12, 13: 13, 14: 14, 15: 15}
STORED_LEVELS = (4, 6, 8, 10)
MAX_POINTS = 4000
MAX_EVENTS = 500


# ------------------------------------------------------------------------------------------------ db
def q(sql: str, args=None) -> list[dict]:
    d = config.dsn()
    with psycopg.connect(**d, row_factory=dict_row, autocommit=True, connect_timeout=10, application_name="evg_api",
                         options=f"-c default_transaction_read_only=on -c statement_timeout=20000 -c lock_timeout=3000 "
                                 f"-c search_path={config.SCHEMA},pg_catalog -c TimeZone=Asia/Kolkata") as conn:
        with conn.cursor() as cur:
            cur.execute(sql, args or ())
            return cur.fetchall() if cur.description else []


def _md5(t: str) -> str:
    import hashlib
    return hashlib.md5(t.encode("utf-8")).hexdigest()          # same as postgres md5(text) on a UTF-8 database


def host_of(url) -> str:
    """The outlet of an article address: 'https://www.dawn.com/news/1' -> 'dawn.com' (what a reader would call the source)."""
    import re as _re
    m = _re.match(r"[a-z]+://(?:www\.)?([^/:?#]+)", url or "", _re.I)
    return (m.group(1).lower() if m else "") or "unknown"


def page_key(it: dict) -> str:
    """Identity of the article page: the address without scheme, `www.`, fragment and trailing slash. SATP records share one page per month and are told
    apart by the record id after '#', so they keep their own article id."""
    import re as _re
    url = (it.get("url") or "").strip()
    if not url or it.get("lane") == "satp":
        return str(it.get("article_id") or url or it.get("item_uid"))
    m = _re.match(r"[a-z]+://(?:www\.)?([^#]*)", url, _re.I)
    return (m.group(1) if m else url).rstrip("/").lower()


def outlets_by_run(items: list[dict], runs: list[int]) -> tuple[list[dict], dict]:
    """The outlets behind an event, with the article addresses. Counts unique ARTICLES (by page address), not items: one article can give an event several items.
    -> (outlets: [{host, n, first_run, urls:[{url, title}]}] most articles first,
        per run: {run_id: {n: outlets known after that run, articles: articles known after that run, n_added, added: [{host, url, title}] the articles that run added}}).
    Items carry the run that first ingested them, so what an event looked like after run r is exactly the articles whose first item has run_id <= r."""
    arts: dict = {}
    for it in sorted(items, key=lambda x: (x.get("run_id") or 0, str(x.get("event_time")))):
        arts.setdefault(page_key(it), it)             # one article per page address; its earliest item stands for it
    by_host: dict = {}
    for it in arts.values():
        h = host_of(it.get("url"))
        o = by_host.setdefault(h, {"host": h, "n": 0, "first_run": it.get("run_id"), "urls": []})
        o["n"] += 1
        if len(o["urls"]) < 6:
            o["urls"].append({"url": it.get("url"), "title": it.get("title") or it.get("headline")})
    per_run = {}
    prev = None
    for r in sorted(runs):
        upto = [it for it in arts.values() if (it.get("run_id") or 0) <= r]
        # what a listed run added = the articles first ingested after the previous listed run, up to this one. The event's first listed run also takes the
        # articles of earlier runs (they came in through a merge of older events, so no earlier row of this event exists for them).
        added = [{"host": host_of(it.get("url")), "url": it.get("url"), "title": it.get("title") or it.get("headline"), "article_id": it.get("article_id"), "at": it.get("event_time")}
                 for it in arts.values() if (it.get("run_id") or 0) <= r and (prev is None or (it.get("run_id") or 0) > prev)]
        prev = r
        ats = [a["at"] for a in added if a.get("at") is not None]               # when the news of this run was reported (the article times), not when the worker processed it
        per_run[r] = {"n": len({host_of(it.get("url")) for it in upto}), "articles": len(upto), "added": added[:40], "n_added": len(added),
                      "news_from": min(ats) if ats else None, "news_to": max(ats) if ats else None}
    return sorted(by_host.values(), key=lambda o: -o["n"]), per_run


# ------------------------------------------------------------------------------------------------ rolling-mean severity (tracked events)
# The pipeline re-scores an event at every run as articles join it, so a story reported over several days has one jumpy score. For the tracked views the score is
# smoothed: one DAILY severity per IST day on which the event had news (its score after that day's news joined), then the mean of the last ROLLING_DAYS news days.
# Quiet days are skipped, not counted as zero. Read-only: computed from event_timeline and the run of each article, nothing is stored.
ROLLING_DAYS = 3


def runs_with_news(timeline: list[dict], items: list[dict]) -> list[dict]:
    """Each run of the event with what it ADDED: `n_added` and `news_to` (the latest time of those articles). The event's first run also takes articles that came in
    through earlier runs (a merge of older events), as outlets_by_run does."""
    out, prev = [], None
    for t in sorted((t for t in timeline if t.get("run_id") is not None), key=lambda x: x["run_id"]):
        r = t["run_id"]
        added = [it for it in items if (it.get("run_id") or 0) <= r and (prev is None or (it.get("run_id") or 0) > prev)]
        ats = [it["event_time"] for it in added if it.get("event_time") is not None]
        out.append({**t, "n_added": len(added), "news_to": max(ats) if ats else None})
        prev = r
    return out


def _ist_day(t) -> tuple[str, datetime]:
    t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    return t.astimezone(IST).date().isoformat(), t


def daily_severity(runs: list[dict]) -> list[dict]:
    """[{run_id, ts, data_to, news_to, n_added, sev_s}] -> [{day, sev, at}], one per IST day with news, oldest first.
    A run that added articles belongs to the day of its news (news_to, else the end of the data it read, else when it ran); its score is that day's value, a later run of
    the same day overrides it. A run that added nothing only re-scored the event: its score replaces the value of the latest news day so far. `at` = the day's last news."""
    by: dict = {}
    cur = None
    for r in sorted(runs, key=lambda x: x["run_id"]):
        day = None
        if r.get("n_added"):
            t = r.get("news_to") or r.get("data_to") or r.get("ts")
            if t is not None:
                day, at = _ist_day(t)
                if day not in by or at > by[day]["at"]:
                    by.setdefault(day, {"day": day, "sev": None, "at": at})["at"] = at
                cur = day if cur is None or day > cur else cur
        target = day or cur
        if target is None or r.get("sev_s") is None:
            continue
        by.setdefault(target, {"day": target, "sev": None, "at": None})["sev"] = round(float(r["sev_s"]), 2)
    return [by[d] for d in sorted(by) if by[d]["sev"] is not None]


def rolling_severity(daily: list[dict], window: int = ROLLING_DAYS) -> list[dict]:
    """Each news day with the mean of the last `window` news days' severity ending on it (fewer at the start)."""
    out = []
    for i, d in enumerate(daily):
        vals = [x["sev"] for x in daily[max(0, i - window + 1):i + 1]]
        out.append({**d, "rolling": round(sum(vals) / len(vals), 2), "n": len(vals)})
    return out


def rolling_summary(rows: list[dict]) -> dict:
    """The current rolling severity, its change since the previous news day, and how many news days the event has."""
    if not rows:
        return {"sev_rolling": None, "sev_rolling_delta": None, "sev_rolling_days": 0}
    cur = rows[-1]["rolling"]
    prev = rows[-2]["rolling"] if len(rows) > 1 else cur
    return {"sev_rolling": cur, "sev_rolling_delta": round(cur - prev, 2), "sev_rolling_days": len(rows)}


def rolling_for(ids: list[str]) -> dict:
    """{event_id: rolling_summary} for a list of events (the tracking board, a popup list): two grouped reads."""
    if not ids:
        return {}
    tl, its = {}, {}
    for r in q("select t.event_id, t.run_id, t.ts, r.slice_to as data_to, t.sev_s from event_timeline t left join pipeline_run r on r.run_id = t.run_id "
               "where t.event_id = any(%s)", (ids,)):
        if r.get("run_id") is not None:
            tl.setdefault(r["event_id"], []).append(r)
    for r in q("select m.event_id, i.run_id, i.event_time from event_members m join items i using (item_uid) where m.event_id = any(%s)", (ids,)):
        its.setdefault(r["event_id"], []).append(r)
    return {eid: rolling_summary(rolling_severity(daily_severity(runs_with_news(tl.get(eid, []), its.get(eid, []))))) for eid in ids}


def en_map(texts) -> dict:
    """{text: English translation} for the texts that have one (non-English texts translated by the worker)."""
    uniq = sorted({t for t in texts if t and any(ord(ch) > 127 for ch in t)})        # English text has no translation row; skip the lookup
    if not uniq:
        return {}
    by_h = {_md5(t): t for t in uniq}
    rows = q("select h, en from translations where h = any(%s)", (list(by_h),))
    return {by_h[r["h"]]: r["en"] for r in rows if r["h"] in by_h}


def one(sql, args=None):
    r = q(sql, args)
    return r[0] if r else None


def last_run_id() -> int | None:
    now = time.time()
    if now - _run_id_cache["t"] > 15:
        r = one("select max(run_id) as r from pipeline_run where status='ok'")
        _run_id_cache.update(t=now, v=r["r"] if r else None)
    return _run_id_cache["v"]


def cached(endpoint: str, p: dict, fn):
    key = (endpoint, last_run_id(), json.dumps({k: sorted(v) for k, v in sorted(p.items())}))
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]
    val = fn()
    with _cache_lock:
        if len(_cache) > 200:
            _cache.clear()
        _cache[key] = (now, val)
    return val


# ------------------------------------------------------------------------------------------------ params
def _s(p, k, default=""):
    return (p.get(k) or [default])[0]


def _i(p, k, default):
    try:
        return int(_s(p, k, str(default)))
    except ValueError:
        return default


def _f(p, k):
    try:
        return float(_s(p, k, ""))
    except ValueError:
        return None


def _list(p, k):
    out = []
    for v in p.get(k, []):
        out += [x for x in str(v).split(",") if x]
    return out


def tier_of(level) -> str:
    try:
        lv = int(level)
    except (TypeError, ValueError):
        return "none"
    return "red" if lv >= 4 else ("yellow" if lv == 3 else "green")


_RANK = {"none": 0, "green": 1, "yellow": 2, "red": 3}

# Events shown anywhere in the UI: open, not a "stray" (made only of passages that unrelated pages share: it says nothing about an event) and not a "past" event
# (its text refers to a date more than 60 days before the reports: it is listed only when asked for, and never colours the map or enters a count).
OPEN = "status='open' and not stray and not past"


def horizon():
    r = one(f"select max(last_seen) as h, min(first_seen) as lo from events where {OPEN}")
    return (r or {}).get("h"), (r or {}).get("lo")


MAX_RANGE_DAYS = 92


def _range(p):
    """The From-To date filter: (start, end) as aware datetimes covering whole IST days [start, end), or None. `date_from` / `date_to` are YYYY-MM-DD; one missing end means
    that single day, a reversed pair is swapped, and a range over MAX_RANGE_DAYS keeps its end day and loses its oldest days. It replaces the `hours` window."""
    def day(k):
        try:
            return datetime.strptime(_s(p, k), "%Y-%m-%d").date()
        except ValueError:
            return None
    f, t = day("date_from"), day("date_to")
    if f is None and t is None:
        return None
    f, t = f or t, t or f
    if f > t:
        f, t = t, f
    if (t - f).days + 1 > MAX_RANGE_DAYS:
        f = t - timedelta(days=MAX_RANGE_DAYS - 1)
    lo = datetime(f.year, f.month, f.day, tzinfo=IST)
    hi = datetime(t.year, t.month, t.day, tzinfo=IST) + timedelta(days=1)
    return lo, hi


def _event_where(p: dict, alias: str = "e", scope: bool = True, past: bool = False, window=True) -> tuple[str, list]:
    """Common event filters: window (hours back from the data horizon), domain, lane, level, country, bbox, time confidence. `window` False leaves the time window out entirely;
    "range" applies only a chosen From-To date range (events active in those days) and never the default hours window: that is what the Storylines list and the Tracking board use,
    so they react to the date range the same way the Events list and the map do."""
    h, _ = horizon()
    w, a = [f"{alias}.status='open'", f"not {alias}.stray"], []
    followed = None
    if _s(p, "event"):
        followed = (f"{alias}.event_id = %s", _s(p, "event"))
    elif _s(p, "story"):
        followed = (f"{alias}.event_id in (select se.event_id from story_events se where se.story_id = %s)", _s(p, "story"))
    elif _s(p, "tracked") in ("1", "true"):
        # the Tracking tab's board: exactly the events it lists (`ids`), still open and not stray; the window and the rail filters are paused like for a followed event
        followed = (f"{alias}.event_id = any(%s)", _list(p, "ids")[:TRACK_AUTO_LIMIT + 200])
    if followed:
        # a followed event or storyline: exactly its tracked events, across their whole life. The window, the past switch and the rail filters are paused
        # (they would cut away older members). A cell or place that is also selected narrows it further (its events inside it);
        # the viewport box of the map is applied by api_map itself.
        w.append(followed[0])
        a.append(followed[1])
        if scope and (sc := _scope_sql(p, alias)):
            w.append(sc[0]); a += sc[1]
        return " and ".join(w), a
    mode = _s(p, "past")                                         # past events only ever join the event LIST: past=1 adds them, past=only shows nothing else
    if past and mode == "only":
        w.append(f"{alias}.past")
    elif not (past and mode in ("1", "true")):
        w.append(f"not {alias}.past")
    if _s(p, "stories") in ("1", "true"):                        # only events that belong to a storyline (the Storylines view of the grid)
        w.append(f"exists (select 1 from story_events se where se.event_id = {alias}.event_id)")
    rng = _range(p) if window else None
    hours = _i(p, "hours", 72)
    if rng:                                                      # events active in the chosen days: they overlap [from, to] (an ongoing event counts)
        w.append(f"({alias}.last_seen >= %s and {alias}.first_seen < %s)")
        a += list(rng)
    elif window is True and h is not None and hours > 0:
        w.append(f"{alias}.last_seen >= %s::timestamptz - make_interval(hours => %s)")
        a += [h, hours]
    if (d := _list(p, "domain")):
        w.append(f"{alias}.primary_domain = any(%s)"); a.append(d)
    if _list(p, "taxa"):                                         # the taxonomy tree's ticks: domains / topics / categories, expanded to categories as the S2 grid does
        cats, _ignored, _given = _tax().parse_taxa(p)
        w.append(f"{alias}.category_id = any(%s)"); a.append(cats)         # nothing valid ticked -> an empty list matches nothing, never everything
    if (ln := _list(p, "lane")) and set(ln) != set(LANES) and "all" not in ln:
        w.append("(" + " or ".join(f"({alias}.lane_mix ? %s)" for _ in ln) + ")"); a += ln
    if (ml := _i(p, "min_level", 0)) > 0:
        w.append(f"coalesce(nullif({alias}.sev_level,'')::int,0) >= %s"); a.append(ml)
    if (bands := {b for b in _list(p, "bands") if b in ("red", "yellow", "green")}) and len(bands) < 3:       # exactly these severities: Critical (level 4-5), Elevated (3), Normal (1-2)
        lvl = f"coalesce(nullif({alias}.sev_level,'')::int,0)"
        conds = [c for b, c in (("red", f"{lvl} >= 4"), ("yellow", f"{lvl} = 3"), ("green", f"({lvl} between 1 and 2)")) if b in bands]
        w.append("(" + " or ".join(conds) + ")")
    if (c := _list(p, "country")):
        w.append(f"{alias}.country = any(%s)"); a.append(c)
    if _s(p, "hide_low_time") in ("1", "true"):
        w.append(f"{alias}.time_conf <> 'low'")
    if _s(p, "approx") == "0":
        w.append(f"{alias}.loc_level = 'point'")
    bb = [_f(p, k) for k in ("south", "west", "north", "east")]
    if None not in bb:
        w.append(f"{alias}.lat between %s and %s")
        a += [bb[0], bb[2]]
        w.append(f"{alias}.lon between %s and %s" if bb[1] <= bb[3] else f"({alias}.lon >= %s or {alias}.lon <= %s)")
        a += [bb[1], bb[3]]
    if (qs := _s(p, "q").strip()):
        w.append(f"({alias}.headline ilike %s or {alias}.summary ilike %s)"); a += [f"%{qs}%", f"%{qs}%"]
    if scope and (sc := _scope_sql(p, alias)):
        w.append(sc[0]); a += sc[1]
    return " and ".join(w), a


# ------------------------------------------------------------------------------------------------ cell / location scope
# The right-hand panel follows the selected map object, as in the S2 grid: a cell (ctoken + clevel + the cell's exact bbox cn/cs/ce/cw) or one
# location (lat + lon). The bbox narrows the SQL; the exact S2 token test is done in Python (a bbox also catches neighbouring cells).
_S2 = {}


def _s2mod():
    if "m" not in _S2:
        from s2grid_backend import s2  # pure python, shared with the S2 grid
        _S2["m"] = s2
    return _S2["m"]


def _tax():
    """The S2 taxonomy v4.1 helpers (tree, parse_taxa): EVG events carry the same codes in `topic_id` ('D02.T04') and `category_id` ('D02.T04.C03')."""
    if "t" not in _S2:
        from s2grid_backend import service_v41  # noqa: PLC0415
        _S2["t"] = service_v41
    return _S2["t"]


def geo_kind(p: dict):
    if _s(p, "ctoken") and _s(p, "clevel") and None not in [_f(p, k) for k in ("cn", "cs", "ce", "cw")]:
        return "cell"
    if _f(p, "lat") is not None and _f(p, "lon") is not None:
        return "location"
    return None


def scope_kind(p: dict) -> str:
    """cell / location (a place on the map), else event (a followed event), else story (a followed storyline), else world. A followed storyline together with a cell or place is reported as the
    place: the storyline then only filters which events are in it."""
    return geo_kind(p) or ("event" if _s(p, "event") else "story" if _s(p, "story") else "world")


def _scope_sql(p: dict, alias: str = "e"):
    kind = geo_kind(p)
    if kind == "location":
        return f"({alias}.lat = %s and {alias}.lon = %s)", [_f(p, "lat"), _f(p, "lon")]
    if kind != "cell":
        return None
    cn, cs, ce, cw = (_f(p, k) for k in ("cn", "cs", "ce", "cw"))
    level, token = _i(p, "clevel", 0), _s(p, "ctoken")
    where, a = _event_where(p, "e", scope=False, past=True)
    lon_sql = "e.lon between %s and %s" if cw <= ce else "(e.lon >= %s or e.lon <= %s)"
    rows = q(f"select distinct e.lat, e.lon from events e where {where} and e.lat between %s and %s and {lon_sql} limit 20000", a + [cs, cn, cw, ce])
    s2 = _s2mod()
    keep = [(r["lat"], r["lon"]) for r in rows if s2.cell_of(r["lat"], r["lon"], level).token == token]
    if not keep:
        return "false", []
    return (f"exists (select 1 from unnest(%s::double precision[], %s::double precision[]) t(la, lo) where t.la = {alias}.lat and t.lo = {alias}.lon)",
            [[k[0] for k in keep], [k[1] for k in keep]])


def scope_info(p: dict) -> dict:
    k = scope_kind(p)
    st, ev = _s(p, "story") or None, _s(p, "event") or None
    if k == "cell":
        return {"kind": "cell", "token": _s(p, "ctoken"), "level": _i(p, "clevel", 0), "story": st, "event": ev}
    if k == "location":
        return {"kind": "location", "lat": _f(p, "lat"), "lon": _f(p, "lon"), "story": st, "event": ev}
    if k == "event":
        return {"kind": "event", "id": ev}
    if k == "story":
        return {"kind": "story", "id": st}
    return {"kind": "world"}


# ------------------------------------------------------------------------------------------------ routes
def api_meta(p):
    def build():
        h, lo = horizon()
        run = one("select run_id, kind, slice_from, slice_to, started_at, ended_at, counts from pipeline_run where status='ok' order by run_id desc limit 1")
        wm = {r["lane"]: r["last_ingested_at"] for r in q("select lane, last_ingested_at from ingest_watermark")}
        cnt = one(f"select (select count(*) from events where {OPEN}) ev, (select count(*) from items) it, (select count(*) from articles) ar, "
                  f"(select count(*) from stories) st, (select count(*) from events where {OPEN} and lat is not null) ev_loc, "
                  f"(select count(*) from events where status='open' and stray) hidden, "
                  f"(select count(*) from events where status='open' and not stray and past) past")
        newest = {r["lane"]: r["m"] for r in q("select lane, max(ingested_at) m from articles where status<>'dropped' group by 1")}
        now = datetime.now(timezone.utc)
        newest_any = max([v for v in newest.values() if v], default=None)
        stalled = None
        if newest_any is not None:
            stalled = (now.replace(tzinfo=None) - newest_any).total_seconds() > 2 * 3600
        return {"source": "evg", "schema": config.SCHEMA, "horizon": h, "first_seen": lo, "last_run": run, "watermarks": wm, "newest_ingested": newest,
                "counts": cnt, "ingestion_stalled": stalled, "now": now.isoformat(),
                "note": "Counts are articles/items processed by the EVG pipeline from text, not GDELT mentions: they are not comparable with the S2 grid."}
    return build() if _s(p, "nocache") else cached("meta", p, build)


def api_filters(p):
    def build():
        h, _ = horizon()
        doms = q(f"select primary_domain as code, count(*) n from events where {OPEN} group by 1 order by 2 desc")
        for d in doms:
            d["name"] = DOMAIN_NAMES.get(d["code"])
        return {"domains": doms,
                "countries": q(f"select country as code, count(*) n from events where {OPEN} and country is not null group by 1 order by 2 desc limit 80"),
                "lanes": [{"code": l} for l in LANES], "horizon": h}
    return cached("filters", p, build)


def _viewport(p):
    """Viewport box n/s/e/w (padded a little); w > e means it crosses the antimeridian. None when not sent."""
    n, s_, e, w = (_f(p, k) for k in ("n", "s", "e", "w"))
    if None in (n, s_, e, w):
        return None
    pad = 2.0
    return max(-90, s_ - pad), min(90, n + pad), w, e


def api_map(p):
    """S2-style map payload: cells (events per S2 cell at the zoom's level, severity tier, polygon) and locations (one dot per exact/approximate place).
    The map is always viewport-wide; the selected cell/location scopes only the right-hand panel (events, series, actors)."""
    def build():
        where, a = _event_where(p, scope=False)
        zoom = max(0, min(15, _i(p, "zoom", 5)))
        level = LEVEL_FOR_ZOOM[zoom]
        vp = _viewport(p)
        w2, a2 = where, list(a)
        if vp:
            lo, hi, w_, e_ = vp
            w2 += " and e.lat between %s and %s" + (" and e.lon between %s and %s" if w_ <= e_ else " and (e.lon >= %s or e.lon <= %s)")
            a2 += [lo, hi, w_, e_]
        rows = q("select e.event_id, e.headline, e.lat, e.lon, e.loc_level, e.loc_name, e.country, e.primary_domain, e.n_items, e.n_articles, e.n_sources, e.sev_s, "
                 "e.sev_level, e.last_seen, e.updated_at, e.time_conf, e.lane_mix, "
                 "(select l.resolved_by from event_locations l where l.event_id = e.event_id order by l.rank limit 1) as loc_source "
                 f"from events e where {w2} and e.lat is not null limit 30000", a2)
        total = one(f"select count(*) n, count(*) filter (where e.lat is null) unlocated, count(*) filter (where e.lat is not null and e.loc_level <> 'point') approx from events e where {where}", a)
        s2 = _s2mod()
        tok: dict = {}
        cells: dict = {}
        locs: dict = {}
        for r in rows:
            ll = (r["lat"], r["lon"])
            if ll not in tok:
                c = s2.cell_of(r["lat"], r["lon"], level)
                tok[ll] = c.token
            t = tier_of(r["sev_level"])
            exact = r["loc_level"] == "point"
            for coll, key, init in ((cells, tok[ll], {"token": tok[ll], "level": level}), (locs, ll, {"lat": r["lat"], "lon": r["lon"]})):
                c = coll.setdefault(key, {**init, "n": 0, "articles": 0, "critical_count": 0, "elevated_count": 0, "n_exact": 0, "n_approx": 0, "sev_sum": 0.0, "sev_n": 0,
                                          "sev_max": None, "locs": set(), "last": None, "updated_at": None, "_top": None})
                c["n"] += 1
                c["articles"] += r["n_articles"] or 0
                c["critical_count"] += t == "red"
                c["elevated_count"] += t == "yellow"
                c["n_exact" if exact else "n_approx"] += 1
                c["locs"].add(ll)
                if r["sev_s"] is not None:
                    c["sev_sum"] += r["sev_s"]; c["sev_n"] += 1
                    c["sev_max"] = r["sev_s"] if c["sev_max"] is None else max(c["sev_max"], r["sev_s"])
                if c["last"] is None or (r["last_seen"] and r["last_seen"] > c["last"]):
                    c["last"] = r["last_seen"]
                if c["updated_at"] is None or (r["updated_at"] and r["updated_at"] > c["updated_at"]):
                    c["updated_at"] = r["updated_at"]
                if c["_top"] is None or (r["sev_s"] or 0, r["n_items"]) > (c["_top"]["sev_s"] or 0, c["_top"]["n_items"]):
                    c["_top"] = r
        out_cells = []
        for c in cells.values():
            c["n_loc"] = len(c.pop("locs"))
            c["sev"] = c["sev_sum"] / c["sev_n"] if c["sev_n"] else None
            c["tier"] = "red" if c["critical_count"] else ("yellow" if c["elevated_count"] else "green")   # non-compensatory, as the S2 count mode
            c["_top"] = None
            c.pop("sev_sum"); c.pop("sev_n"); c.pop("_top")
            try:
                c["poly"] = [[lat, lon] for lat, lon in s2.cell_from_token(c["token"]).corners()]
            except Exception:  # noqa: BLE001
                c["poly"] = None
            out_cells.append(c)
        points = []
        for c in locs.values():
            top = c.pop("_top")
            c.pop("locs"); sev_sum = c.pop("sev_sum"); sev_n = c.pop("sev_n")
            c["sev"] = sev_sum / sev_n if sev_n else None
            c["tier"] = "red" if c["critical_count"] else ("yellow" if c["elevated_count"] else "green")
            c["approx"] = c["n_exact"] == 0
            c["level"] = "point" if c["n_exact"] else top["loc_level"]
            c["place"] = top["loc_name"]
            c["country"] = top["country"]
            c["event_id"] = top["event_id"]
            c["headline"] = top["headline"]
            c["sources"] = top["n_sources"]
            c["loc_source"] = top["loc_source"]
            points.append(c)
        points.sort(key=lambda c: -(((c["sev"] or 0) / 100.0 * 3 + 1) * c["n"]))
        en = en_map(c.get("headline") for c in points[:MAX_POINTS])
        for c in points[:MAX_POINTS]:
            c["headline_en"] = en.get(c.get("headline"))
        truncated = len(points) > MAX_POINTS
        out_cells.sort(key=lambda c: -_RANK[c["tier"]])
        return {"level": level, "zoom": zoom, "cell_km": round(40075.017 / 4 / 2 ** level, 3), "cells": out_cells, "points": points[:MAX_POINTS],
                "n_events": total["n"], "n_unlocated": total["unlocated"], "n_approx": total["approx"], "n_in_view": len(rows), "truncated": truncated}
    return cached("map", p, build)


def _event_list_rows(where: str, a: list, order: str = "e.last_seen desc", lim: int = 100, off: int = 0) -> list[dict]:
    """The rows of an event list (the Events tab, the map popup, the tracking board): the event, its first place source, the English headline, tier and actor names."""
    rows = q(f"select event_id, headline, primary_domain, topic_id, category_id, n_items, n_articles, n_sources, lane_mix, time_conf, lat, lon, loc_level, loc_name, "
             f"country, sev_s, sev_level, sev_p, killed, killed_total, injured, past, ref_date, event_date, event_date_basis, first_seen, last_seen, updated_at, initiators, targets, "
             f"(select l.resolved_by from event_locations l where l.event_id = e.event_id order by l.rank limit 1) as loc_source, "
             f"(select t.en from translations t where t.h = md5(e.headline)) as headline_en, "
             f"(select a.url from event_members m join items i using (item_uid) join articles a on a.article_id = i.article_id "
             f"where m.event_id = e.event_id order by i.event_time limit 1) as url, "
             f"(select se.story_id from story_events se where se.event_id = e.event_id limit 1) as story_id "
             f"from events e where {where} order by {order} limit {lim} offset {off}", a)
    sids = sorted({r["story_id"] for r in rows if r.get("story_id")})
    stories = {x["story_id"]: x for x in q("select story_id, title, phase, n_events from stories where story_id = any(%s)", (sids,))} if sids else {}
    names = {x["id"] for r in rows for k in ("initiators", "targets") for x in (r.get(k) or [])[:2] if x.get("id") and ":" not in x["id"]}
    en = en_map(names)
    for r in rows:
        r["tier"] = tier_of(r["sev_level"])
        r["actors_en"] = {x["id"]: en[x["id"]] for k in ("initiators", "targets") for x in (r.get(k) or [])[:2] if x.get("id") in en}
        r["tracked"] = (r.get("n_articles") or 0) >= TRACK_MIN_ARTICLES                      # on the Tracking board automatically (a pin by the viewer is their own, in the browser)
        st = stories.get(r.get("story_id"))
        r["story"] = {"story_id": st["story_id"], "title": st["title"], "phase": st["phase"], "n_events": st["n_events"]} if st else None
    return rows


def api_events(p):
    def build():
        where, a = _event_where(p, past=True)
        if _s(p, "located") == "0":
            where += " and e.lat is null"
        sort = {"recent": "e.last_seen desc", "eventdate": "e.event_date desc nulls last, e.last_seen desc", "severity": "coalesce(e.sev_s,0) desc", "items": "e.n_items desc", "updated": "e.updated_at desc"}.get(_s(p, "sort", "recent"), "e.last_seen desc")
        lim, off = min(_i(p, "limit", 100), MAX_EVENTS), max(0, _i(p, "offset", 0))
        rows = _event_list_rows(where, a, sort, lim, off)
        roll = rolling_for([r["event_id"] for r in rows if r.get("tracked")])          # the 3-day rolling severity of the tracked ones (2+ articles)
        for r in rows:
            if r["event_id"] in roll:
                r.update(roll[r["event_id"]])
        total = one(f"select count(*) n from events e where {where}", a)["n"]
        return {"events": rows, "total_events": total, "limit": lim, "offset": off, "scope": scope_info(p)}
    return cached("events", p, build)


# ------------------------------------------------------------------------------------------------ event tracking
TRACK_MIN_ARTICLES = 2            # an event is tracked automatically from its second article on
TRACK_AUTO_LIMIT = 400


def tracking_state(n_articles: int, first_at, added_24h: int, added_prev: int, horizon_t) -> str:
    """Where an event is in its life, measured from the END OF THE DATA (not the wall clock: a stalled feed must not make everything quiet).
    single (one article: nothing to track) | quiet (no article in the last 24 h) | new (first article in the last 24 h) | growing | steady | cooling."""
    from datetime import timedelta
    if n_articles < TRACK_MIN_ARTICLES:
        return "single"
    if added_24h == 0:
        return "quiet"
    if first_at is not None and horizon_t is not None and horizon_t - first_at <= timedelta(hours=24):
        return "new"
    if added_24h > added_prev:
        return "growing"
    return "steady" if added_24h == added_prev else "cooling"


def spark_buckets(times, n: int = 24) -> list[int]:
    """Articles per slice across the event's life (first to last article cut into n equal slices): the little trend line of the board."""
    ts = sorted(t for t in times if t is not None)
    if not ts:
        return []
    if len(ts) == 1 or ts[0] == ts[-1]:
        return [len(ts)]
    span = (ts[-1] - ts[0]).total_seconds()
    out = [0] * n
    for t in ts:
        out[min(n - 1, int((t - ts[0]).total_seconds() / span * n))] += 1
    return out


def outlet_timeline(items: list[dict]) -> list[dict]:
    """Who reported first, in order: per outlet its first article (time, address) and the delay after the very first report."""
    by: dict = {}
    for it in sorted(items, key=lambda x: (x.get("event_time") is None, str(x.get("event_time")), x.get("item_uid") or "")):
        h = host_of(it.get("url"))
        o = by.setdefault(h, {"host": h, "first_at": it.get("event_time"), "url": it.get("url"), "title": it.get("title") or it.get("headline"),
                              "article_id": it.get("article_id"), "articles": set()})
        o["articles"].add(it.get("article_id") or it.get("item_uid"))
    rows = list(by.values())
    t0 = rows[0]["first_at"] if rows else None
    for r in rows:
        r["n"] = len(r.pop("articles"))
        try:
            r["delay_s"] = (r["first_at"] - t0).total_seconds() if r["first_at"] is not None and t0 is not None else None
        except TypeError:
            r["delay_s"] = None
    return rows


def day_groups(items: list[dict], per_day: int = 200) -> list[dict]:
    """An event's articles by IST day: how many, from how many outlets, and the headlines of the day in time order (up to `per_day`; the page shows the first three and opens the
    rest on a click): the event read as a story over its days."""
    by: dict = {}
    for it in sorted(items, key=lambda x: (x.get("event_time") is None, str(x.get("event_time")), x.get("item_uid") or "")):
        t = it.get("event_time")
        if t is None:
            continue
        g = by.setdefault(t.astimezone(IST).date().isoformat(), {"articles": set(), "hosts": set(), "headlines": []})
        aid = it.get("article_id") or it.get("item_uid")
        if aid in g["articles"]:
            continue
        g["articles"].add(aid)
        g["hosts"].add(host_of(it.get("url")))
        if len(g["headlines"]) < per_day:
            g["headlines"].append({"title": it.get("title") or it.get("headline"), "host": host_of(it.get("url")), "article_id": aid, "at": t})
    return [{"day": d, "articles": len(g["articles"]), "outlets": len(g["hosts"]), "headlines": g["headlines"]} for d, g in sorted(by.items())]


TRACK_SORTS = {"growth": lambda e: (-e["added_24h"], -e["n_articles"]), "articles": lambda e: (-e["n_articles"], -e["added_24h"]),
               "outlets": lambda e: (-e["n_outlets"], -e["n_articles"]), "severity": lambda e: (-(e.get("sev_rolling_delta") or 0), -(e.get("sev_rolling") or 0)),      # severity rising: the 3-day rolling mean, against the news day before
               "recent": lambda e: (e["last_article_at"] is None, -(e["last_article_at"].timestamp() if e["last_article_at"] else 0)),
               "longest": lambda e: (-(e["span_days"] or 0), -e["n_articles"])}


def api_tracking(p):
    """The Event Tracking board: the events that are growing (2+ articles) plus the viewer's pinned ones (`watch`), each with its trend: articles and outlets, what was
    added in the last 24 h of data, a sparkline, severity since its first run, the latest burst state and its state. Pinned events that are no longer open come back in
    `unavailable` with the event they were merged into."""
    def build():
        from datetime import timedelta
        h, _ = horizon()
        watch = list(dict.fromkeys(_list(p, "watch")))[:200]
        # the rail's filters (domain / taxonomy, source lane, severity, country, quality, search, past, storyline) and its From-To date range apply to the board and, through it,
        # to the map: an event is listed when it was active in the chosen days. Without a range there is no window (the board has its own `active in` selector)
        where, wargs = _event_where(p, scope=False, window="range")
        auto = [r["event_id"] for r in q(f"select e.event_id from events e where {where} and e.n_articles >= %s order by e.last_seen desc limit {TRACK_AUTO_LIMIT}",
                                         wargs + [TRACK_MIN_ARTICLES])]
        known = {r["event_id"]: r for r in q("select event_id, status, headline from events where event_id = any(%s)", (watch,))} if watch else {}
        unavailable = []
        open_watch = [w for w in watch if known.get(w, {}).get("status") == "open"]
        shown_watch = {r["event_id"] for r in q(f"select e.event_id from events e where {where} and e.event_id = any(%s)", wargs + [open_watch])} if open_watch else set()
        filtered_pins = [w for w in open_watch if w not in shown_watch]          # pinned events the rail filters hide
        open_watch = [w for w in open_watch if w in shown_watch]
        gone = [w for w in watch if w not in open_watch and w not in filtered_pins]
        if gone:
            remap = {r["old_id"]: r["new_id"] for r in q("select old_id, new_id from event_id_remap where old_id = any(%s) order by run_id", (gone,))}
            heads = {r["event_id"]: r["headline"] for r in q("select event_id, headline from events where event_id = any(%s)", (list(remap.values()),))} if remap else {}
            for w in gone:
                unavailable.append({"event_id": w, "status": known.get(w, {}).get("status") or "unknown", "headline": known.get(w, {}).get("headline"),
                                    "merged_into": remap.get(w), "merged_headline": heads.get(remap.get(w))})
        ids = list(dict.fromkeys(auto + open_watch))
        if not ids:
            return {"events": [], "counts": {}, "total_auto": len(auto), "horizon": h, "last_run_id": last_run_id(), "unavailable": unavailable, "filtered_pins": len(filtered_pins), "capped": len(auto) >= TRACK_AUTO_LIMIT}
        rows = {r["event_id"]: r for r in _event_list_rows("e.event_id = any(%s)", [ids], "e.last_seen desc", len(ids))}
        arts = q("select m.event_id, i.article_id, min(i.event_time) as t, min(i.run_id) as run_id, min(a.url) as url from event_members m join items i using (item_uid) "
                 "join articles a on a.article_id = i.article_id where m.event_id = any(%s) and i.event_time is not null group by m.event_id, i.article_id", (ids,))
        by_ev: dict = {}
        for r in arts:
            by_ev.setdefault(r["event_id"], []).append(r)
        sev = {r["event_id"]: r for r in q("select event_id, (array_agg(sev_s order by run_id) filter (where sev_s is not null))[1] as first, "
                                            "(array_agg(sev_s order by run_id desc) filter (where sev_s is not null))[1] as last from event_timeline where event_id = any(%s) group by 1", (ids,))}
        burst = {r["entity_id"]: r["burst_state"] for r in q("select distinct on (entity_id) entity_id, burst_state from metrics_daily where entity_kind='event' and entity_id = any(%s) "
                                                              "and items > 0 order by entity_id, day desc", (ids,))}
        lr = last_run_id()
        roll = rolling_for(ids)
        out = []
        for eid in ids:
            e = rows.get(eid)
            if not e:
                continue
            a = by_ev.get(eid, [])
            ts = [x["t"] for x in a]
            added = sum(1 for t in ts if h is not None and t >= h - timedelta(hours=24))
            prev = sum(1 for t in ts if h is not None and h - timedelta(hours=48) <= t < h - timedelta(hours=24))
            first_at, last_at = (min(ts), max(ts)) if ts else (None, None)
            sv = sev.get(eid) or {}
            e.update(n_articles=len(a) or e["n_articles"], n_outlets=len({host_of(x["url"]) for x in a if x.get("url")}), first_article_at=first_at, last_article_at=last_at, span_days=(round((last_at - first_at).total_seconds() / 86400, 1) if first_at and last_at else 0),
                     added_24h=added, added_prev_24h=prev, added_last_run=sum(1 for x in a if lr is not None and x["run_id"] == lr), spark=spark_buckets(ts),
                     sev_first=sv.get("first"), sev_delta=(None if sv.get("first") is None or e["sev_s"] is None else round(e["sev_s"] - sv["first"], 1)),
                     **roll.get(eid, rolling_summary([])),
                     burst=int(burst.get(eid) or 0), pinned=eid in watch,
                     state=tracking_state(len(a) or e["n_articles"], first_at, added, prev, h))
            out.append(e)
        counts: dict = {}
        for e in out:
            if not e["pinned"]:
                counts[e["state"]] = counts.get(e["state"], 0) + 1
        states = set(_list(p, "state"))
        if states:
            out = [e for e in out if e["pinned"] or e["state"] in states]
        span = _s(p, "span", "all")                                   # active in the last N days of data (the last article is within N days of the data end), or all
        if span.isdigit() and h is not None:
            cut = h - timedelta(days=int(span))
            out = [e for e in out if e["pinned"] or (e["last_article_at"] is not None and e["last_article_at"] >= cut)]
        out.sort(key=TRACK_SORTS.get(_s(p, "sort", "growth"), TRACK_SORTS["growth"]))
        return {"events": out, "counts": counts, "total_auto": len(auto), "horizon": h, "last_run_id": lr, "unavailable": unavailable, "filtered_pins": len(filtered_pins), "capped": len(auto) >= TRACK_AUTO_LIMIT}
    return cached("tracking", p, build)


def api_event(p):
    eid = _s(p, "id")
    def build():
        ev = one("select * from events where event_id=%s", (eid,))
        if not ev:
            return {"error": "not found"}
        ev["headline_en"] = (one("select en from translations where h = md5(%s)", (ev.get("headline") or "",)) or {}).get("en")
        ev["summary_en"] = (one("select en from translations where h = md5(%s)", (ev.get("summary") or "",)) or {}).get("en")
        items = q("select i.item_uid, i.article_id, i.headline, i.summary, i.lane, i.event_time, i.event_date, i.event_date_basis, i.time_basis, i.zone, i.primary_domain, a.title, a.url, a.source, a.published_at, i.run_id, "
                  "(select t.en from translations t where t.h = md5(i.headline)) as headline_en, (select t.en from translations t where t.h = md5(a.title)) as title_en "
                  "from event_members m join items i using (item_uid) join articles a on a.article_id=i.article_id where m.event_id=%s order by i.event_time", (eid,))
        actors = q("select ia.role, coalesce(ia.canonical_id, ia.name) as actor, max(ia.name) as name, max(ia.actor_type) as actor_type, max(ia.country) as country, count(*) n "
                   "from item_actors ia join event_members m using (item_uid) where m.event_id=%s group by 1,2 order by n desc", (eid,))
        pairs = q("select coalesce(a.canonical_id,a.name) as initiator, coalesce(b.canonical_id,b.name) as target, count(*) n from item_actors a "
                  "join item_actors b on a.item_uid=b.item_uid and a.role='initiator' and b.role='target' join event_members m on m.item_uid=a.item_uid "
                  "where m.event_id=%s group by 1,2 order by n desc limit 20", (eid,))
        en = en_map([x["actor"] for x in actors] + [x["name"] for x in actors] + [e[k] for e in pairs for k in ("initiator", "target")])
        for x in actors:
            x["name_en"] = en.get(x["name"]) or en.get(x["actor"])
        for e in pairs:
            e["initiator_en"], e["target_en"] = en.get(e["initiator"]), en.get(e["target"])
        # `ts` is when the worker PROCESSED the run (wall clock); `data_to` is the end of the data that run read, and news_from/news_to are when the articles it added were reported.
        # A historical backfill processes old news today, so only the last two say when things happened.
        timeline = q("select t.run_id, t.ts, r.slice_to as data_to, t.n_items, t.n_sources, t.sev_s from event_timeline t left join pipeline_run r on r.run_id = t.run_id "
                     "where t.event_id=%s order by t.run_id", (eid,))
        outlets, per_run = outlets_by_run(items, [t["run_id"] for t in timeline])
        for t in timeline:
            r = per_run[t["run_id"]]
            t["outlets"], t["n_articles"], t["added"], t["n_added"] = r["n"], r["articles"], r["added"], r["n_added"]
            t["news_from"], t["news_to"] = r["news_from"], r["news_to"]
        sev_daily = rolling_severity(daily_severity(timeline))            # the timeline rows already carry n_added / news_to / data_to / ts
        return {"severity_daily": sev_daily, **rolling_summary(sev_daily), "event": ev, "items": items, "outlets": outlets, "actors": actors, "edges": pairs,
                "locations": q("select * from event_locations where event_id=%s order by rank", (eid,)),
                "timeline": timeline,
                "outlet_timeline": outlet_timeline(items),
                "by_day": day_groups(items),
                "daily": daily_rows("event", eid),
                "remaps": q("select old_id, new_id, reason, run_id from event_id_remap where old_id=%s or new_id=%s", (eid, eid)),
                "stories": q("select s.story_id, s.title, s.phase, (select t.en from translations t where t.h = md5(s.title)) as title_en from story_events se join stories s using (story_id) where se.event_id=%s", (eid,)),
                "xref_gdelt": q("select * from xref_gdelt where event_id=%s", (eid,)), "xref_satp": q("select * from xref_satp where event_id=%s", (eid,))}
    return cached("event", p, build)


def api_actors(p):
    def build():
        where, a = _event_where(p)
        edges = q(f"select coalesce(x.canonical_id,x.name) as initiator, coalesce(y.canonical_id,y.name) as target, count(distinct x.item_uid) n, "
                  f"count(distinct m.event_id) events from item_actors x join item_actors y on x.item_uid=y.item_uid and x.role='initiator' and y.role='target' "
                  f"join event_members m on m.item_uid=x.item_uid join events e on e.event_id=m.event_id where {where} "
                  f"group by 1,2 order by n desc limit 100", a)
        top = q(f"select ia.role, coalesce(ia.canonical_id,ia.name) as actor, max(ia.name) name, max(ia.actor_type) actor_type, max(ia.country) country, "
                f"count(distinct ia.item_uid) n from item_actors ia join event_members m on m.item_uid=ia.item_uid join events e on e.event_id=m.event_id "
                f"where {where} group by 1,2 order by n desc limit 80", a)
        en = en_map([e[k] for e in edges for k in ("initiator", "target")] + [t["actor"] for t in top] + [t["name"] for t in top])
        for e in edges:
            e["initiator_en"], e["target_en"] = en.get(e["initiator"]), en.get(e["target"])
        for t in top:
            t["name_en"] = en.get(t["actor"]) or en.get(t["name"])
        return {"edges": edges, "top": top}
    return cached("actors", p, build)


def api_stories(p):
    def build():
        lim = min(_i(p, "limit", 100), 300)
        # a storyline is listed when at least one of its events passes the rail filters and was active in the chosen From-To days (the whole list when no range is chosen)
        where, wargs = _event_where(p, scope=False, window="range")
        sql = ("with c as (select se.story_id, count(*) as n from story_events se join events e on e.event_id = se.event_id where " + where + " group by 1) "
               "select s.story_id, s.title, s.summary, s.primary_domain, s.phase, s.first_date, s.last_date, s.n_events, s.n_items, s.n_sources, s.mean_link, s.top_actors, s.updated_at, "
               "c.n as n_in_range, count(*) over () as listed, (select t.en from translations t where t.h = md5(s.title)) as title_en "
               "from stories s join c on c.story_id = s.story_id order by s.last_date desc, s.n_items desc limit %s")
        rows = q(sql, wargs + [lim])
        return {"stories": rows, "total": one("select count(*) n from stories")["n"], "listed": (rows[0]["listed"] if rows else 0)}
    return cached("stories", p, build)


DAILY_COLS = "day, items, unique_sources, velocity, acceleration, burst_z, burst_state, severity, killed_daily, insufficient_history, partial_day"


def daily_rows(kind: str, eid: str) -> list[dict]:
    """The worker's daily metrics of one event or storyline. A day from the end of the data on is marked `partial_day`: its figures are still growing (or the feed
    stopped), so it must not be read as "now"."""
    from datetime import timedelta, timezone
    rows = q(f"select {DAILY_COLS} from metrics_daily where entity_kind=%s and entity_id=%s order by day", (kind, eid))
    h, _ = horizon()
    if h is not None:
        last = h.astimezone(timezone(timedelta(hours=5, minutes=30))).date()          # metrics_daily days are IST days
        for r in rows:
            d = r["day"]
            if hasattr(d, "toordinal") and d >= last:
                r["partial_day"] = True
    return rows


def story_bounds(events: list[dict]):
    """[[south, west], [north, east]] of the located events, or None."""
    pts = [(e["lat"], e["lon"]) for e in events if e.get("lat") is not None and e.get("lon") is not None]
    if not pts:
        return None
    return [[min(p[0] for p in pts), min(p[1] for p in pts)], [max(p[0] for p in pts), max(p[1] for p in pts)]]


def story_places(events: list[dict], top: int = 8) -> list[dict]:
    n: dict = {}
    for e in events:
        k = e.get("loc_name") or e.get("country") or "no location"
        n[k] = n.get(k, 0) + 1
    return [{"name": k, "n": v} for k, v in sorted(n.items(), key=lambda kv: -kv[1])[:top]]


def story_daily_from_counts(rows: list[dict], last_full_day=None) -> list[dict]:
    """Daily rows of a storyline from its own articles when the worker's dynamics have none for it yet (a storyline rebuilt after the fact): [{day, items, sources}] ->
    one row per day from the first to the last (zero-filled) in the shape of `metrics_daily`: items, unique_sources, velocity (change from the day before), acceleration
    (change in velocity). Burst needs a baseline the worker's dynamics build up, so it is left out and the rows say `insufficient_history`."""
    from datetime import timedelta
    if not rows:
        return []
    by = {r["day"]: r for r in rows}
    d, end = min(by), max(by)
    out, prev_items, prev_vel = [], None, None
    while d <= end:
        r = by.get(d) or {"items": 0, "sources": 0}
        vel = None if prev_items is None else r["items"] - prev_items
        acc = None if vel is None or prev_vel is None else vel - prev_vel
        out.append({"day": d, "items": r["items"], "unique_sources": r["sources"], "velocity": vel, "acceleration": acc, "burst_z": None, "burst_state": 0, "severity": None,
                    "killed_daily": None, "insufficient_history": True, "partial_day": bool(last_full_day is not None and d >= last_full_day)})
        prev_items, prev_vel = r["items"], vel
        d += timedelta(days=1)
    return out


def story_daily_rows(sid: str) -> list[dict]:
    rows = q("select (i.event_time at time zone 'Asia/Kolkata')::date as day, count(*) as items, count(distinct a.source) as sources from story_events se "
             "join events e on e.event_id = se.event_id and e.status = 'open' and not e.stray join event_members m on m.event_id = se.event_id join items i on i.item_uid = m.item_uid "
             "join articles a on a.article_id = i.article_id where se.story_id = %s and i.event_time is not null group by 1 order by 1", (sid,))
    h, _ = horizon()
    last = h.astimezone(IST).date() if h is not None else None
    return story_daily_from_counts(rows, last)


def api_story(p):
    """One storyline for the tracker: the story, its tracked (open) events with place / date / severity, its daily metrics (velocity, acceleration, burst ... from
    the worker's dynamics), the articles and outlets behind it, where it happens and the box that fits it on the map."""
    sid = _s(p, "id")
    def build():
        s = one("select * from stories where story_id=%s", (sid,))
        if not s:
            return {"error": "not found"}
        s["title_en"] = (one("select en from translations where h = md5(%s)", (s.get("title") or "",)) or {}).get("en")
        evs = q("select e.event_id, e.headline, e.first_seen, e.last_seen, e.n_items, e.n_articles, e.sev_s, e.sev_level, e.primary_domain, e.loc_name, e.loc_level, e.lat, e.lon, "
                "e.country, e.event_date, e.event_date_basis, e.past, e.killed, e.injured, se.link, "
                "(select t.en from translations t where t.h = md5(e.headline)) as headline_en, "
                "fa.url, fa.article_id "
                "from story_events se join events e using (event_id) "
                "left join lateral (select a.url, a.article_id from event_members m join items i on i.item_uid = m.item_uid join articles a on a.article_id = i.article_id "
                "                   where m.event_id = e.event_id order by (a.url is null), i.event_time limit 1) fa on true "
                "where se.story_id=%s and e.status='open' and not e.stray order by e.first_seen", (sid,))
        for e in evs:
            e["tier"] = tier_of(e["sev_level"])
        arts = q("select distinct a.article_id, a.url from story_events se join event_members m on m.event_id = se.event_id join items i on i.item_uid = m.item_uid "
                 "join articles a on a.article_id = i.article_id join events e on e.event_id = se.event_id where se.story_id=%s and e.status='open' and not e.stray", (sid,))
        daily = daily_rows("story", sid)
        basis = "dynamics"
        if not daily:                                            # no dynamics yet for this storyline (rebuilt after the fact): the plain day-by-day counts of its articles
            daily, basis = story_daily_rows(sid), "items"
        return {"story": s, "events": evs, "daily": daily, "daily_basis": basis, "n_members_open": len(evs), "n_articles": len(arts),
                "n_outlets": len({host_of(a["url"]) for a in arts if a.get("url")}), "places": story_places(evs), "bounds": story_bounds(evs),
                "killed": sum(e["killed"] or 0 for e in evs), "injured": sum(e["injured"] or 0 for e in evs)}
    return cached("story", p, build)


IST = timezone(timedelta(hours=5, minutes=30))
BUCKETS = {"hour": 1, "day": 24, "week": 168, "month": 720}          # bucket -> nominal hours (the charts name the bucket from this)
MAX_BUCKETS = {"hour": 24 * 31, "day": 400, "week": 400, "month": 400}


def bucket_floor(t, unit: str):
    """The start of the bucket containing t: the hour (UTC instant) or the IST calendar day / ISO week (Monday) / month, as an aware datetime."""
    if unit == "hour":
        return t.replace(minute=0, second=0, microsecond=0)
    t = t.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    if unit == "week":
        t = t - timedelta(days=t.weekday())
    elif unit == "month":
        t = t.replace(day=1)
    return t


def bucket_next(t, unit: str):
    if unit == "hour":
        return t + timedelta(hours=1)
    if unit == "day":
        return t + timedelta(days=1)
    if unit == "week":
        return t + timedelta(days=7)
    return t.replace(year=t.year + (t.month == 12), month=1 if t.month == 12 else t.month + 1)


def bucket_param(p) -> str:
    return _s(p, "bucket", "hour") if _s(p, "bucket", "hour") in BUCKETS else "hour"


def _scoped_series(p):
    """Hourly buckets for the selected cell/location, computed from the items of the events in scope (SATP excluded: date only).
    velocity = items vs previous hour, acceleration = change in velocity (same definition as the global series); burst_z = z-score of the hour's items."""
    import math
    from datetime import timedelta
    where, a = _event_where(p)
    h, _ = horizon()
    hours = max(1, _i(p, "hours", 72))
    story = bool(_s(p, "story") or _s(p, "event") or _s(p, "tracked") in ("1", "true"))                # a followed storyline or event (alone or inside a cell): its whole life, from its first to its last item
    rng = None if story else _range(p)
    where_i, a_i = where, a                                         # for the items query (the events query below has no `i`)
    if rng:                                                         # the From-To days: only the items inside them are counted
        where_i, a_i = where + " and i.event_time >= %s and i.event_time < %s", a + list(rng)
    unit = bucket_param(p)
    satp_off = "and i.lane <> 'satp' " if unit == "hour" else ""      # SATP records carry a date, not a time: out of the hourly view, in from the day bucket up
    trunc = "date_trunc('hour', i.event_time)" if unit == "hour" else f"date_trunc('{unit}', i.event_time at time zone 'Asia/Kolkata')"      # unit is whitelisted
    rows = q(f"select {trunc} as t, count(*) n, count(distinct i.article_id) articles, count(distinct e.event_id) events, "
             "count(distinct e.event_id) filter (where coalesce(nullif(e.sev_level,'')::int,0) >= 4) red, "
             "count(distinct e.event_id) filter (where coalesce(nullif(e.sev_level,'')::int,0) = 3) yellow "
             f"from events e join event_members m using (event_id) join items i using (item_uid) where {where_i} {satp_off}and i.event_time is not null "
             "group by 1 order by 1", a_i)
    if unit != "hour":                                              # date_trunc on a local time gives a naive IST value: make it aware
        for r in rows:
            r["t"] = r["t"].replace(tzinfo=IST)
    ev = q(f"select e.event_id, e.primary_domain, e.sev_s, e.sev_level, e.n_items, e.n_articles, e.killed, e.injured, e.lane_mix from events e where {where}", a)
    by_t = {r["t"]: r for r in rows}
    buckets = []
    if rows:
        t0, t1 = rows[0]["t"], rows[-1]["t"]
        if h is not None and not story and unit == "hour" and not rng:
            hh = h.replace(minute=0, second=0, microsecond=0)
            t1 = max(t1, hh) if hh.tzinfo == t1.tzinfo else t1
            t0 = max(t0, t1 - timedelta(hours=hours))
        t = t0
        while t <= t1 and len(buckets) < MAX_BUCKETS[unit]:
            r = by_t.get(t)
            buckets.append({"t": t, "n": r["n"] if r else 0, "articles": r["articles"] if r else 0, "events": r["events"] if r else 0,
                            "red": r["red"] if r else 0, "yellow": r["yellow"] if r else 0})
            t = bucket_next(t, unit)
    prev_n = prev_v = None
    ns = [b["n"] for b in buckets]
    mean = sum(ns) / len(ns) if ns else 0
    sd = math.sqrt(sum((x - mean) ** 2 for x in ns) / len(ns)) if ns else 0
    for b in buckets:
        b["vel"] = None if prev_n is None else b["n"] - prev_n
        b["acc"] = None if prev_v is None or b["vel"] is None else b["vel"] - prev_v
        b["burst_z"] = round((b["n"] - mean) / sd, 2) if sd > 0 else 0.0
        b["green"] = max(0, b["events"] - b["red"] - b["yellow"])
        prev_n, prev_v = b["n"], b["vel"]
    vals = [b["vel"] for b in buckets if b["vel"] is not None]
    acs = [b["acc"] for b in buckets if b["acc"] is not None]
    sevs = [e["sev_s"] for e in ev if e["sev_s"] is not None]
    tiers = {"red": 0, "yellow": 0, "green": 0}
    doms: dict = {}
    lanes: dict = {}
    for e in ev:
        tiers[tier_of(e["sev_level"]) if tier_of(e["sev_level"]) in tiers else "green"] += 1
        doms[e["primary_domain"]] = doms.get(e["primary_domain"], 0) + 1
        for ln, n in (e["lane_mix"] or {}).items():
            lanes[ln] = lanes.get(ln, 0) + n
    peak = max(buckets, key=lambda b: b["n"], default=None)
    return {"buckets": buckets, "scope": scope_info(p), "bucket": unit, "bucket_hours": BUCKETS[unit],
            "summary": {"n_events": len(ev), "n_items": sum(e["n_items"] or 0 for e in ev), "n_articles": sum(e["n_articles"] or 0 for e in ev),
                        "sev_mean": sum(sevs) / len(sevs) if sevs else None, "sev_max": max(sevs, default=None), **tiers,
                        "vel_peak": max(vals, default=None), "vel_min": min(vals, default=None), "acc_peak": max(acs, default=None), "acc_trough": min(acs, default=None),
                        "burst_hours": sum(1 for b in buckets if b["burst_z"] >= 2), "n_buckets": len(buckets), "peak_bucket": peak["t"] if peak else None,
                        "killed": sum(e["killed"] or 0 for e in ev), "injured": sum(e["injured"] or 0 for e in ev),
                        "domain_counts": doms, "lane_items": lanes},
            "note": "SATP records carry a date, not a time: they are left out of the hourly view and counted from the day bucket up."}


def api_series(p):
    """Hourly buckets with velocity/acceleration/burst (kind=global|domain, id=all|D01.., lane=all|gdelt|trusted)."""
    def build():
        if scope_kind(p) != "world" or _s(p, "filtered") in ("1", "true"):          # filtered=1: the same tiles and hourly charts for the current filters (no place picked)
            return _scoped_series(p)
        kind, eid, lane = _s(p, "kind", "global"), _s(p, "id", "all"), _s(p, "lane", "all")
        h, _ = horizon()
        hours = _i(p, "hours", 72)
        if (rng := _range(p)):
            rows = q("select bucket as t, items as n, sources, velocity as vel, acceleration as acc, burst_z from metrics_hourly where entity_kind=%s and entity_id=%s and lane=%s "
                     "and bucket >= %s and bucket < %s order by bucket", (kind, eid, lane, rng[0], rng[1]))
        else:
            rows = q("select bucket as t, items as n, sources, velocity as vel, acceleration as acc, burst_z from metrics_hourly where entity_kind=%s and entity_id=%s and lane=%s "
                     "and (%s::timestamptz is null or bucket >= %s::timestamptz - make_interval(hours => %s)) order by bucket", (kind, eid, lane, h, h, hours))
        vals = [r["vel"] for r in rows if r["vel"] is not None]
        acs = [r["acc"] for r in rows if r["acc"] is not None]
        daily = q("select day, items, unique_sources, velocity, acceleration, burst_z, burst_state, insufficient_history, partial_day from metrics_daily "
                  "where entity_kind=%s and entity_id=%s order by day", (kind if kind != "global" else "domain", eid if kind != "global" else "D01"))[:0]
        return {"buckets": rows, "summary": {"vel_peak": max(vals, default=None), "vel_min": min(vals, default=None), "acc_peak": max(acs, default=None),
                                             "n_buckets": len(rows), "burst_hours": sum(1 for r in rows if (r["burst_z"] or 0) >= 2)},
                "daily": daily, "note": "SATP is excluded from hourly series: its records carry a date, not a time."}
    return cached("series", p, build)


def api_daily(p):
    def build():
        kind, eid = _s(p, "kind", "domain"), _s(p, "id")
        return {"days": q("select day, items, unique_sources, velocity, acceleration, burst_z, burst_state, severity, insufficient_history, partial_day "
                          "from metrics_daily where entity_kind=%s and entity_id=%s order by day", (kind, eid))}
    return cached("daily", p, build)


def api_movers(p):
    def build():
        kind, metric = _s(p, "kind", "domain"), _s(p, "metric", "velocity")
        r = one("select max(run_id) r from top_movers")
        if not r or r["r"] is None:
            return {"movers": [], "run_id": None}
        rows = q("select entity_kind, entity_id, metric, rank, label, value, payload from top_movers where run_id=%s and entity_kind=%s and metric=%s order by rank limit 30",
                 (r["r"], kind, metric))
        return {"movers": rows, "run_id": r["r"]}
    return cached("movers", p, build)


def api_pipeline(p):
    def build():
        runs = q("select run_id, kind, status, slice_from, slice_to, started_at, ended_at, extract(epoch from (ended_at-started_at)) as secs, params, counts, error "
                 "from pipeline_run order by run_id desc limit 30")
        stages = q("select run_id, stage, secs, items_in, items_out, gemma_calls, gpu_peak_gb, note from stage_log where run_id = any(%s) order by run_id desc, stage",
                   ([r["run_id"] for r in runs[:10]],))
        wm = q("select lane, last_ingested_at, updated_at from ingest_watermark order by lane")
        prog = None
        try:
            prog = json.loads(Path(config.PROGRESS_FILE).read_text())
        except Exception:  # noqa: BLE001
            pass
        return {"runs": runs, "stages": stages, "watermarks": wm, "progress": prog}
    return build()      # never cached: this is the live monitor


def api_coverage(p):
    def build():
        lanes = q("select lane, count(*) filter (where status<>'dropped') kept, count(*) filter (where status='dropped') dropped, count(*) total from articles group by 1 order by 1")
        drops = q("select lane, drop_reason, count(*) n from articles where status='dropped' group by 1,2 order by 1,3 desc")
        basis = q("select lane, time_basis, count(*) n from articles where status<>'dropped' group by 1,2 order by 1,3 desc")
        zones = q("select lane, zone, count(*) n from items group by 1,2 order by 1,3 desc")
        loc = q(f"select loc_level, count(*) n from events where {OPEN} group by 1 order by 2 desc")
        return {"lanes": lanes, "drops": drops, "time_basis": basis, "zones": zones, "event_location_levels": loc,
                "late_sample": q("select article_id, lane, url, event_time from articles where drop_reason='outside_window' order by ingested_at desc limit 30")}
    return cached("coverage", p, build)


EXPORTS = {"events": "select event_id, headline, primary_domain, n_items, n_sources, first_seen, last_seen, loc_level, loc_name, country, lat, lon, sev_s, sev_level, killed, injured, status from events order by last_seen desc",
           "items": "select item_uid, article_id, lane, event_time, time_basis, primary_domain, zone, event_id, headline from items order by event_time desc limit 50000",
           "metrics_hourly": "select * from metrics_hourly order by bucket desc limit 50000",
           "metrics_daily": "select * from metrics_daily order by day desc limit 50000", "runs": "select run_id, kind, status, slice_from, slice_to, started_at, ended_at, counts from pipeline_run order by run_id desc"}


def export_csv(table: str) -> str | None:
    sql = EXPORTS.get(table)
    if not sql:
        return None
    rows = q(sql)
    buf = io.StringIO()
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        w.writeheader()
        for r in rows:
            w.writerow({k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in r.items()})
    return buf.getvalue()


# where the full text of an article lives: raw table -> (id column, title column, text column). Read only, qualified names: the API connection cannot write.
BODY_TABLES = {"scraped_articles": ("id", "article_title", "article_content"), "scraped_articles_trusted": ("id", "article_title", "article_content"),
               "satp_incidents": ("incident_id", None, "description"), "satp_terrorism_updates": ("update_id", "headline", "summary"),
               "satp_second_sight_articles": ("article_id", "title", "article")}
MAX_BODY = 60000


def _nonlatin_share(text: str) -> float:
    letters = [ch for ch in (text or "")[:2000] if ch.isalpha()]
    return (sum(1 for ch in letters if ord(ch) > 0x24F) / len(letters)) if letters else 0.0


SOURCE_TRANSLATED = {"scraped_articles": "gdelt_translated", "scraped_articles_trusted": "trustedsource_translated"}     # raw.<table>.source_id = the scraped article's id


def article_ref(article_id: str):
    tab, _, rid = (article_id or "").partition(":")
    tab = tab.replace("raw.", "")
    return (tab, int(rid)) if tab in BODY_TABLES and rid.isdigit() else (None, None)


def _norm_map(text: str) -> tuple[str, list[int]]:
    """The text with every run of whitespace as one space, and for each kept character its position in the original: passages are found in a text whose line breaks and
    spacing differ from the stored passage's."""
    out, idx, prev_space = [], [], True
    for i, ch in enumerate(text):
        if ch.isspace():
            if not prev_space:
                out.append(" "); idx.append(i); prev_space = True
        else:
            out.append(ch); idx.append(i); prev_space = False
    return "".join(out), idx


def locate_passages(body: str, items: list[dict]) -> list[dict]:
    """Where each item (a passage the pipeline classified on its own) sits in the article text: [{item_uid, event_id, domain, topic_id, category_id, start, end}] in text order.
    An article that speaks about many events is cut into several items, each with its own domain, topic and event; this is what lets the popup highlight the part that belongs to
    a filter. A passage is found whole, or by its first and last 80 characters; the headline the pipeline put in front of the first passage is allowed to be missing from the text."""
    nb, idx = _norm_map(body or "")
    found, taken = [], 0
    for it in items:
        txt = _norm_map(it.get("text") or "")[0].strip()
        if len(txt) < 20:
            continue
        variants = [txt]
        if "\n" in (it.get("text") or ""):                                  # the pipeline puts the headline on the first line of a passage
            rest = _norm_map((it["text"].split("\n", 1)[1]))[0].strip()
            if len(rest) >= 20:
                variants.append(rest)
        start = end = None
        for v in variants:
            pos = nb.find(v)
            if pos >= 0:
                start, end = pos, pos + len(v)
                break
            hp = nb.find(v[:80])
            if hp >= 0:
                tp = nb.find(v[-80:], hp)
                if tp >= 0:
                    start, end = hp, tp + len(v[-80:])
                    break
        if start is None or end <= start:
            continue
        found.append({"item_uid": it["item_uid"], "event_id": it.get("event_id"), "domain": it.get("primary_domain"), "topic_id": it.get("topic_id"), "category_id": it.get("category_id"),
                      "start": idx[start], "end": idx[end - 1] + 1})
    found.sort(key=lambda x: x["start"])
    return found


def api_article(p):
    """One article for the popup: its text from the source table (the items' text when the source row is gone), the address of the original, the dates, and the
    English translation of the whole text when it is not English (made by the worker; `translation_pending` while it is not there yet)."""
    aid = _s(p, "id")
    a = one("select article_id, lane, source_table, url, source, title, published_at, event_time, time_basis, language from articles where article_id=%s", (aid,))
    if not a:
        return {"error": "not found"}
    items = q("select i.item_uid, i.headline, i.event_time, i.event_date, i.event_date_basis, i.event_id, i.text, i.primary_domain, i.topic_id, i.category_id from items i where i.article_id=%s order by i.item_uid", (aid,))
    tab, rid = article_ref(aid)
    body, from_source = None, False
    if tab:
        idc, _t, textc = BODY_TABLES[tab]
        r = one(f"select {textc} as body from raw.{tab} where {idc} = %s", (rid,))
        body = (r or {}).get("body")
        from_source = bool(body)
    if not body:
        body = "\n\n".join(i["text"] for i in items if i.get("text"))
    truncated = len(body or "") > MAX_BODY
    body = (body or "")[:MAX_BODY]
    tr = one("select lang, en from translations where h = md5(%s)", (body,)) if body and not truncated else None
    title = a.get("title") or (items[0]["headline"] if items else None)
    title_en = (one("select en from translations where h = md5(%s)", (title,)) or {}).get("en") if title else None
    if tab in SOURCE_TRANSLATED and (not tr or not title_en):
        # the translation the data team already made for this very article (raw.*_translated): used straight away, whether or not the worker has copied it yet
        st = one(f"select translated_title, translated_content, detected_language from raw.{SOURCE_TRANSLATED[tab]} where source_id = %s and translation_status = 'translated' "
                 "and translation_required order by id desc limit 1", (rid,))
        if st:
            if not tr and body and not truncated and (st.get("translated_content") or "").strip():
                tr = {"lang": st.get("detected_language"), "en": st["translated_content"]}
            if not title_en and (st.get("translated_title") or "").strip():
                title_en = st["translated_title"]
    lang = (tr or {}).get("lang") or (a.get("language") if a.get("language") and not str(a["language"]).lower().startswith("en") else None)
    non_english = bool(tr) or bool(lang) or _nonlatin_share(body) > 0.3
    events = q("select e.event_id, e.headline, e.event_date, e.event_date_basis from events e where e.event_id = any(%s)", ([i["event_id"] for i in items if i.get("event_id")],))
    first = items[0] if items else {}
    actors = q("select ia.role, coalesce(ia.canonical_id, ia.name) as actor, max(ia.name) as name, count(*) n from item_actors ia join items i using (item_uid) "
               "where i.article_id=%s group by 1,2 order by n desc limit 30", (aid,))
    return {"article": {**a, "title": title, "title_en": title_en if title_en and title_en != title else None, "lang": lang,
                        "event_date": first.get("event_date"), "event_date_basis": first.get("event_date_basis")},
            "text": body, "text_source": "source table" if from_source else "stored passages", "truncated": truncated,
            "translation": (tr or {}).get("en"), "non_english": non_english, "translation_pending": bool(non_english and not tr and body),
            "events": events, "actors": actors, "n_passages": len(items), "passages": locate_passages(body, items)}


def api_taxa(p):
    """The taxonomy tree (domain > topic > category, S2 v4.1's) with the number of EVG events under each node for the other filters (date range, lanes, countries ...). The ticks themselves are
    ignored: the tree must show what could be ticked. Same response shape as /api/s2/taxa, so the S2 taxonomy filter draws it unchanged."""
    q_params = {k: v for k, v in p.items() if k not in ("taxa", "domain")}

    def build():
        t = _tax()._tree()
        where, a = _event_where(q_params)
        rows = q(f"select e.category_id as code, count(*) n from events e where {where} and e.category_id is not null group by 1", a)
        by_cat = {r["code"]: int(r["n"]) for r in rows}
        name = _tax()._name
        domains, total = [], 0
        for d in t["domains"]:
            topics, d_n = [], 0
            for tp in t["children"][d]:
                cats = [{"code": c, "name": name(c), "n_events": by_cat.get(c, 0), "n_hidden": 0} for c in t["children"][tp]]
                tp_n = sum(c["n_events"] for c in cats)
                topics.append({"code": tp, "name": name(tp), "n_events": tp_n, "n_hidden": 0, "categories": cats})
                d_n += tp_n
            domains.append({"code": d, "name": name(d), "n_events": d_n, "n_hidden": 0, "topics": topics})
            total += d_n
        return {"source": "evg", "taxonomy_version": t["version"], "n_events": total, "domains": domains}
    return cached("taxa", q_params, build)


def api_countries(p):
    """The Country picker: ISO-2 codes with the number of events in scope (date range, lanes, taxonomy ...; the country ticks themselves are ignored). `country_list=events` (default) lists
    the countries with events in scope; `country_list=all` lists every country any open event has been placed in, with 0 where nothing is in scope. Names are added by the page."""
    all_mode = _s(p, "country_list") == "all"
    q_params = {k: v for k, v in p.items() if k not in ("country", "country_list")}

    def build():
        where, a = _event_where(q_params)
        rows = q(f"select e.country as code, count(*) n_events from events e where {where} and e.country is not null group by 1", a)
        by = {r["code"]: int(r["n_events"]) for r in rows}
        if all_mode:
            for r in q(f"select country as code from events where {OPEN} and country is not null group by 1"):
                by.setdefault(r["code"], 0)
        return {"countries": [{"code": c, "n_events": n} for c, n in sorted(by.items(), key=lambda kv: (-kv[1], kv[0]))], "list_mode": "all" if all_mode else "events"}
    return cached("countries", {**q_params, "_mode": ["all" if all_mode else "events"]}, build)


ROUTES = {"meta": api_meta, "filters": api_filters, "map": api_map, "events": api_events, "event": api_event, "actors": api_actors, "stories": api_stories,
          "story": api_story, "series": api_series, "daily": api_daily, "movers": api_movers, "pipeline": api_pipeline, "coverage": api_coverage, "article": api_article, "tracking": api_tracking, "taxa": api_taxa, "countries": api_countries}
