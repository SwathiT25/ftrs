"""Lane adapters: Trusted, GDELT-discovered and SATP rows -> one common article frame.

Common columns: article_id, lane, source_table, url, source, title, text (markdown, first line '# title'),
published_at (naive, as stored), event_time (tz-aware UTC), time_basis, ingested_at (naive UTC = scraped_at),
language, globaleventid, published_date (ISO date in S2_DAY_TZ, what the TME pipeline calls published_date).

Everything here is read-only against raw.*. Dropped rows are returned with a reason so the caller can store them.
"""
from __future__ import annotations

import random
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pandas as pd

import db

IST = ZoneInfo("Asia/Kolkata")          # S2_DAY_TZ: the day boundary used by the S2 grid
UTC = timezone.utc
MIN_CHARS, MAX_CHARS = 300, 40000       # same as fetch_trusted.py
SATP_MIN_CHARS = 60                     # SATP records are short summaries
TRUSTED_MIN_DATE = datetime(2016, 1, 1)

LANES = ("trusted", "gdelt", "satp")
SATP_TABLES = (  # name, kind, id col, date col, title col, text col, url col, country col
    ("satp_incidents", "incident", "incident_id", "incident_date", None, "description", "source_url", "country"),
    ("satp_terrorism_updates", "update", "update_id", "update_date", "headline", "summary", "url", "country"),
    ("satp_second_sight_articles", "article", "article_id", "article_date", "title", "article", "url", None),
)

_STOP = frozenset("the of and to in a is that for on with as was by at from it said has have be are were this an his her their which will not but after "
                  "also its who been more than one new over into about could would other when two".split())
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATELINE = re.compile(r"^\W{0,3}[A-Z][A-Za-z .,'\-]{2,40}?[,:]?\s+\(?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b", re.I)


def host_of(url: str | None) -> str | None:
    if not url:
        return None
    h = urlsplit(url if "://" in url else "//" + url).netloc.lower().split(":")[0]
    return re.sub(r"^(www\d*|m|amp|mobile)\.", "", h) or None


def looks_english(text: str) -> bool:
    """Cheap stop-word test for lanes with no language column (GDELT-discovered articles)."""
    words = re.findall(r"[A-Za-z']+", text[:3000].lower())
    if len(words) < 40:
        return False
    return sum(w in _STOP for w in words) / len(words) >= 0.20


def _md(title: str, body: str) -> str:
    return f"# {title.strip()}\n\n{body.strip()}"


def _first_sentence(text: str, cap: int = 160) -> str:
    s = re.split(r"(?<=[.!?])\s+", text.strip(), maxsplit=1)[0]
    return (s or text.strip())[:cap]


def _dateline_date(text: str, anchor: datetime) -> datetime | None:
    m = _DATELINE.match((text or "")[:200])
    if not m:
        return None
    mon, day = _MONTHS[m.group(1).lower()[:3]], int(m.group(2))
    for yr in (anchor.year, anchor.year - 1):
        try:
            d = datetime(yr, mon, day, 12, tzinfo=UTC)
        except ValueError:
            return None
        if d <= anchor.replace(tzinfo=UTC) + timedelta(days=2):
            return d
    return None


def _gdelt_ts(s: str | None) -> datetime | None:
    try:
        return datetime.strptime(str(s)[:14], "%Y%m%d%H%M%S").replace(tzinfo=UTC) if s else None
    except ValueError:
        return None


def _sample_by_hour(rows: list[tuple], cap: int, seed: int) -> list[tuple]:
    """rows = (id, scraped_at): evenly spread `cap` ids over the hours present (deterministic)."""
    if cap <= 0 or len(rows) <= cap:
        return rows
    by_h: dict[datetime, list[tuple]] = {}
    for r in rows:
        by_h.setdefault(r[1].replace(minute=0, second=0, microsecond=0), []).append(r)
    rng = random.Random(seed)
    quota = max(1, cap // len(by_h))
    picked: list[tuple] = []
    rest: list[tuple] = []
    for h in sorted(by_h):
        g = by_h[h]
        rng.shuffle(g)
        picked += g[:quota]
        rest += g[quota:]
    if len(picked) < cap:                       # hours with fewer rows than the quota free capacity for the others
        rng.shuffle(rest)
        picked += rest[:cap - len(picked)]
    return picked[:cap]


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def fetch_trusted(cur, t0, t1, cap, seed, skip_ids, window_start=None):
    """Window filter first (indexed published_date), then sampling: old rows must not use up the cap."""
    ws = window_start.replace(tzinfo=None) if window_start is not None else None
    cur.execute("select id, scraped_at from raw.scraped_articles_trusted where scraped_at >= %s and scraped_at < %s "
                "and (%s::timestamp is null or published_date >= %s)", (t0, t1, ws, ws))
    ids = [r for r in cur.fetchall() if f"raw.scraped_articles_trusted:{r[0]}" not in skip_ids]
    n_cand = len(ids)
    cur.execute("select count(*) from raw.scraped_articles_trusted where scraped_at >= %s and scraped_at < %s "
                "and %s::timestamp is not null and (published_date < %s or published_date is null)", (t0, t1, ws, ws))
    fetch_trusted.outside = cur.fetchone()[0]
    ids = _sample_by_hour(ids, cap, seed)
    rows = []
    for ch in _chunks([i[0] for i in ids], 500):
        cur.execute("select id, article_title, article_content, sourceurl, source, published_date, language, scraped_at "
                    "from raw.scraped_articles_trusted where id = any(%s)", (ch,))
        rows += cur.fetchall()
    return rows, n_cand


def fetch_gdelt(cur, t0, t1, cap, seed, skip_ids):
    cur.execute("select id, scraped_at from raw.scraped_articles where scraped_at >= %s and scraped_at < %s", (t0, t1))
    ids = [r for r in cur.fetchall() if f"raw.scraped_articles:{r[0]}" not in skip_ids]
    n_cand = len(ids)
    ids = _sample_by_hour(ids, cap, seed)
    rows = []
    for ch in _chunks([i[0] for i in ids], 300):
        cur.execute("select id, article_title, article_content, sourceurl, globaleventid, scraped_at "
                    "from raw.scraped_articles where id = any(%s)", (ch,))
        rows += cur.fetchall()
    return rows, n_cand


def resolve_gdelt_times(cur, urls: list[str], geids: dict[str, int]) -> tuple[dict, dict]:
    """(url -> mention time UTC, geid -> event dateadded UTC), batched on the indexed columns."""
    m_t: dict[str, datetime] = {}
    for ch in _chunks(sorted(set(urls)), 500):
        cur.execute("select mentionidentifier, min(mentiontimedate) from raw.gdelt_mentions where mentionidentifier = any(%s) group by 1", (ch,))
        for u, ts in cur.fetchall():
            t = _gdelt_ts(ts)
            if t:
                m_t[u] = t
    e_t: dict[int, datetime] = {}
    need = sorted({g for u, g in geids.items() if g is not None and u not in m_t})
    for ch in _chunks([str(g) for g in need], 500):
        cur.execute("select globaleventid, dateadded from raw.gdelt_events where globaleventid = any(%s)", (ch,))
        for g, ts in cur.fetchall():
            t = _gdelt_ts(ts)
            if t:
                e_t[int(g)] = t
    return m_t, e_t


def fetch_satp(cur, t0, t1, skip_ids):
    out, n_cand = [], 0
    for name, kind, idc, datec, titlec, textc, urlc, countryc in SATP_TABLES:
        sel = f"{idc}, {datec}, {titlec or 'null::text'}, {textc}, {urlc}, {countryc or 'null::text'}, scraped_at"
        cur.execute(f"select {sel} from raw.{name} where scraped_at >= %s and scraped_at < %s", (t0, t1))
        for r in cur.fetchall():
            n_cand += 1
            if f"raw.{name}:{r[0]}" not in skip_ids:
                out.append((name, kind) + tuple(r))
    return out, n_cand


def fetch_slice(lanes, t0: datetime, t1: datetime, *, cap_per_lane: int | dict = 0, seed: int = 7, skip_ids: frozenset = frozenset(),
                skip_urls: frozenset = frozenset(), window_start: datetime | None = None):
    """Pull the arrivals scraped_at in [t0, t1) of the given lanes.

    Returns (articles DataFrame of kept rows, drops DataFrame (article_id, lane, ..., drop_reason), stats per lane).
    `window_start` (UTC, tz-aware): rows whose event_time is older are dropped with reason 'outside_window' (stored, not processed).
    """
    kept, dropped, stats = [], [], {}
    cap = (lambda lane: cap_per_lane.get(lane, 0)) if isinstance(cap_per_lane, dict) else (lambda lane: cap_per_lane)
    conn = db.src_conn()
    cur = conn.cursor()
    seen_urls = set(skip_urls)

    def drop(lane, aid, url, reason, ing):
        dropped.append({"article_id": aid, "lane": lane, "url": url, "drop_reason": reason, "ingested_at": ing})

    if "trusted" in lanes:
        rows, n_cand = fetch_trusted(cur, t0, t1, cap('trusted'), seed, skip_ids, window_start)
        st = {"candidates": n_cand, "fetched": len(rows), "dropped": {}, "outside_window_not_fetched": getattr(fetch_trusted, "outside", 0)}
        for rid, title, text, url, source, pub, lang, ing in rows:
            aid = f"raw.scraped_articles_trusted:{rid}"
            text = (text or "").strip()
            reason = None
            if len(text) < MIN_CHARS:
                reason = "short"
            elif len(text) > MAX_CHARS:
                reason = "long"
            elif lang and not str(lang).lower().startswith("en"):
                reason = "language"
            elif pub is None or pub < TRUSTED_MIN_DATE or pub > datetime.utcnow() + timedelta(days=1):
                reason = "no_usable_date"
            elif url and url in seen_urls:
                reason = "duplicate_url"
            if reason:
                st["dropped"][reason] = st["dropped"].get(reason, 0) + 1
                drop("trusted", aid, url, reason, ing)
                continue
            if url:
                seen_urls.add(url)
            et = pub.replace(tzinfo=UTC)
            kept.append(dict(article_id=aid, lane="trusted", source_table="scraped_articles_trusted", url=url, source=source or host_of(url),
                             title=(title or "").strip(), text=_md(title or "", text), published_at=pub, event_time=et, time_basis="published_date",
                             ingested_at=ing, language=lang, globaleventid=None))
        st["kept"] = sum(1 for k in kept if k["lane"] == "trusted")
        stats["trusted"] = st

    if "gdelt" in lanes:
        rows, n_cand = fetch_gdelt(cur, t0, t1, cap('gdelt'), seed, skip_ids)
        st = {"candidates": n_cand, "fetched": len(rows), "dropped": {}}
        good = []
        for rid, title, text, url, geid, ing in rows:
            aid = f"raw.scraped_articles:{rid}"
            text = (text or "").strip()
            reason = None
            if len(text) < MIN_CHARS:
                reason = "short"
            elif len(text) > MAX_CHARS:
                reason = "long"
            elif url and url in seen_urls:
                reason = "duplicate_url"
            elif not looks_english(text):
                reason = "language"
            if reason:
                st["dropped"][reason] = st["dropped"].get(reason, 0) + 1
                drop("gdelt", aid, url, reason, ing)
                continue
            if url:
                seen_urls.add(url)
            good.append((aid, title or "", text, url, geid, ing))
        m_t, e_t = resolve_gdelt_times(cur, [g[3] for g in good if g[3]], {g[3]: g[4] for g in good if g[3]})
        basis_count: dict[str, int] = {}
        for aid, title, text, url, geid, ing in good:
            if url in m_t:
                et, basis = m_t[url], "mention_time"
            elif geid is not None and int(geid) in e_t:
                et, basis = e_t[int(geid)], "event_dateadded"
            elif (dl := _dateline_date(text, ing)) is not None:
                et, basis = dl, "dateline"
            else:
                # raw.scraped_articles.scraped_at is NAIVE IST (the crawler container runs in Asia/Kolkata); labelling it UTC put
                # these events 5.5 h in the future (08/12/2026: 108 items)
                et, basis = ing.replace(tzinfo=IST).astimezone(UTC), "ingest_fallback"
            if window_start is not None and et < window_start:
                st["dropped"]["outside_window"] = st["dropped"].get("outside_window", 0) + 1
                drop("gdelt", aid, url, "outside_window", ing)
                continue
            basis_count[basis] = basis_count.get(basis, 0) + 1
            kept.append(dict(article_id=aid, lane="gdelt", source_table="scraped_articles", url=url, source=host_of(url), title=title.strip(),
                             text=_md(title, text), published_at=None, event_time=et, time_basis=basis, ingested_at=ing, language="en",
                             globaleventid=int(geid) if geid is not None else None))
        st["kept"] = sum(basis_count.values())
        st["time_basis"] = basis_count
        stats["gdelt"] = st

    if "satp" in lanes:
        rows, n_cand = fetch_satp(cur, t0, t1, skip_ids)
        st = {"candidates": n_cand, "fetched": len(rows), "dropped": {}, "kept": 0}
        for name, kind, rid, d, title, text, url, country, ing in rows:
            aid = f"raw.{name}:{rid}"
            text = (text or "").strip()
            base_url = ((url or "").strip() or "https://www.satp.org/").split("#", 1)[0]
            full_url = f"{base_url}#{kind}-{rid}"
            reason = None
            if not isinstance(d, date):
                reason = "no_date"
            elif len(text) < SATP_MIN_CHARS:
                reason = "short"
            elif full_url in seen_urls:
                reason = "duplicate_url"
            if reason:
                st["dropped"][reason] = st["dropped"].get(reason, 0) + 1
                drop("satp", aid, full_url, reason, ing)
                continue
            head = (title or "").strip()[:200] or _first_sentence(text)
            et = datetime(d.year, d.month, d.day, tzinfo=IST).astimezone(UTC)
            if window_start is not None and et < window_start:
                st["dropped"]["outside_window"] = st["dropped"].get("outside_window", 0) + 1
                drop("satp", aid, full_url, "outside_window", ing)
                continue
            seen_urls.add(full_url)
            kept.append(dict(article_id=aid, lane="satp", source_table=name, url=full_url, source="satp.org", title=head, text=_md(head, text),
                             published_at=datetime(d.year, d.month, d.day), event_time=et, time_basis="satp_date", ingested_at=ing, language="en",
                             globaleventid=None, country_hint=country))
            st["kept"] += 1
        stats["satp"] = st
    conn.close()

    A = pd.DataFrame(kept)
    D = pd.DataFrame(dropped)
    if len(A):
        A["published_date"] = [t.astimezone(IST).date().isoformat() for t in A.event_time]
        A["late"] = False                      # rows older than the window are dropped (reason outside_window), never processed
        for c in ("country_hint",):
            if c not in A:
                A[c] = None
    return A, D, stats
