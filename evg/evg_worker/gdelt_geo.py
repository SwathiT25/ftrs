"""Location fallback from the GDELT tables, for events whose article text gave no exact place.

The S2 grid only ever draws GDELT ActionGeo places. The EVG layer takes places from the article TEXT first (TME geocoder). When that gives no
exact place (loc_level is admin1/country/none), the GDELT tables carry a second opinion for the very same article, found by URL:

    1. gdelt_event : raw.gdelt_mentions.mentionidentifier = url  ->  raw.gdelt_events.ActionGeo_* (the place GDELT gave the event the article
                     is about); also raw.scraped_articles.globaleventid when the article already carries one.
    2. gkg_text    : raw.gdelt_gkg.v2documentidentifier = url -> V2EnhancedLocations (places named in the article; most frequent exact one).

Per event the candidates of all its articles are voted (exact places beat state/country; GDELT event places beat GKG on ties).
A better place never replaces an existing exact place. Everything read here is read-only; only the EVG schema is written.
GDELT uses FIPS country codes; they are mapped to ISO-2 (GeoNames countryInfo) so they match the rest of the EVG tables.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from functools import lru_cache

import geo_fallback as GF

# GDELT geo types: 1 country, 2 US state, 3 US city, 4 world city, 5 world state/province
_LEVEL = {"1": "country", "2": "admin1", "3": "point", "4": "point", "5": "admin1"}
_RANK = {"none": 0, "country": 1, "admin1": 2, "point": 3}
SRC = {"gdelt_event": 2, "gkg_text": 1}
CHUNK = 1500


@lru_cache(maxsize=1)
def fips_to_iso() -> dict[str, str]:
    out = {}
    for line in (GF.GEO / "countryInfo.txt").read_text().splitlines():
        if line and not line.startswith("#"):
            c = line.split("\t")
            if len(c) > 3 and c[3]:
                out[c[3]] = c[0]
    return out


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _admin1_from_fullname(full: str | None, level: str) -> str | None:
    parts = [p.strip() for p in (full or "").split(",")]
    if level == "admin1" and parts:
        return parts[0]
    if level == "point" and len(parts) >= 3:
        return parts[-2]
    return None


def _cand(gtype, full, fips, lat, lon, by, fid=None):
    level = _LEVEL.get(str(gtype))
    lat, lon = _f(lat), _f(lon)
    if level is None or lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180:
        return None
    iso = fips_to_iso().get(fips or "") or (fips if fips and len(fips) == 2 else None)
    return dict(lat=lat, lon=lon, loc_level=level, loc_name=(full or None), country=iso, admin1=_admin1_from_fullname(full, level),
                resolved_by=by, key=str(fid) if fid else f"{round(lat, 2)},{round(lon, 2)}")


def parse_gkg(s: str | None) -> dict | None:
    """Best location of one GKG record. Format: Type#FullName#CC#ADM1#ADM2#Lat#Lon#FeatureID#CharOffset; ';' separated."""
    if not s:
        return None
    cnt: Counter = Counter()
    first: dict = {}
    for rec in s.split(";"):
        f = rec.split("#")
        if len(f) < 8:
            continue
        key = f[7] or f"{f[5]},{f[6]}"
        cnt[key] += 1
        first.setdefault(key, f)
    best = None
    for key, n in cnt.items():
        f = first[key]
        c = _cand(f[0], f[1], f[2], f[5], f[6], "gkg_text", f[7])
        if c is None:
            continue
        score = (_RANK[c["loc_level"]], n)
        if best is None or score > best[0]:
            best = (score, c)
    return best[1] if best else None


def lookup(src_cur, urls: list[str], gids: list[str]) -> tuple[dict, dict]:
    """-> ({url: candidate from the GDELT event place}, {url: candidate from GKG}); gids = globaleventid values of the articles (any lane)."""
    ev, gk = {}, {}
    for i in range(0, len(urls), CHUNK):
        part = urls[i:i + CHUNK]
        src_cur.execute(
            "select m.mentionidentifier, e.actiongeo_type, e.actiongeo_fullname, e.actiongeo_countrycode, e.actiongeo_lat, e.actiongeo_long, "
            "e.actiongeo_featureid, nullif(e.nummentions,'')::int from raw.gdelt_mentions m join raw.gdelt_events e on e.globaleventid = m.globaleventid "
            "where m.mentionidentifier = any(%s) and e.actiongeo_lat <> ''", (part,))
        best = {}
        for url, t, full, cc, lat, lon, fid, nm in src_cur.fetchall():
            c = _cand(t, full, cc, lat, lon, "gdelt_event", fid)
            if c and (url not in best or (_RANK[c["loc_level"]], nm or 0) > best[url][0]):
                best[url] = ((_RANK[c["loc_level"]], nm or 0), c)
        ev.update({u: v[1] for u, v in best.items()})
        src_cur.execute("select v2documentidentifier, v2enhancedlocations from raw.gdelt_gkg where v2documentidentifier = any(%s) and v2enhancedlocations <> ''", (part,))
        for url, locs in src_cur.fetchall():
            c = parse_gkg(locs)
            if c and (url not in gk or _RANK[c["loc_level"]] > _RANK[gk[url]["loc_level"]]):
                gk[url] = c
    return ev, gk


def vote(cands: list[dict]) -> dict | None:
    """Pick the event's place from its articles' candidates: exact places first, then most votes, then GDELT-event over GKG."""
    if not cands:
        return None
    for level in ("point", "admin1", "country"):
        pool = [c for c in cands if c["loc_level"] == level]
        if pool:
            votes: dict = defaultdict(list)
            for c in pool:
                votes[c["key"]].append(c)
            key = max(votes, key=lambda k: (len(votes[k]), max(SRC[c["resolved_by"]] for c in votes[k])))
            win = max(votes[key], key=lambda c: SRC[c["resolved_by"]])
            return dict(win, votes=len(votes[key]), of=len(cands))
    return None


def apply_updates(evg_conn, updates: list, commit: bool = True) -> None:
    """updates: [(event_id, place)] with place = {lat, lon, loc_level, loc_name, country, admin1, resolved_by}. Writes the event row and its rank-0 location;
    older locations move down one rank. Own schema only."""
    ecur = evg_conn.cursor()
    for eid, w in updates:
        tok = GF.s2_tokens(w["lat"], w["lon"])
        ecur.execute("update events set lat=%s, lon=%s, loc_level=%s, loc_name=%s, country=coalesce(%s, country), admin1=coalesce(%s, admin1), "
                     "s2_l4=%s, s2_l6=%s, s2_l8=%s, s2_l10=%s where event_id=%s",
                     (w["lat"], w["lon"], w["loc_level"], w["loc_name"], w["country"], w["admin1"], tok["s2_l4"], tok["s2_l6"], tok["s2_l8"], tok["s2_l10"], eid))
        ecur.execute("delete from event_locations where event_id=%s and resolved_by in ('gdelt_event','gkg_text','text_frame','text_entity','text_scan')", (eid,))
        # shift ranks up by one without hitting the (event_id, rank) key mid-update: via a negative temporary value
        ecur.execute("update event_locations set rank = -(rank + 1) where event_id=%s", (eid,))
        ecur.execute("update event_locations set rank = -rank where event_id=%s", (eid,))
        ecur.execute("insert into event_locations(event_id, rank, name, level, country, admin1, lat, lon, resolved_by) values (%s,0,%s,%s,%s,%s,%s,%s,%s)",
                     (eid, w["loc_name"], w["loc_level"], w["country"], w["admin1"], w["lat"], w["lon"], w["resolved_by"]))
    if commit:
        evg_conn.commit()


def relocate_events(evg_conn, src_conn, event_ids: list[str] | None = None, dry_run: bool = False) -> dict:
    """Apply the fallback to open events that have no exact place. Returns counts. Writes only events/event_locations of the EVG schema."""
    ecur, scur = evg_conn.cursor(), src_conn.cursor()
    sql = ("select e.event_id, e.loc_level, a.url, a.globaleventid from events e join event_members m using (event_id) join items i using (item_uid) "
           "join articles a on a.article_id = i.article_id where e.status = 'open' and coalesce(e.loc_level,'none') <> 'point'")
    args: tuple = ()
    if event_ids is not None:
        sql += " and e.event_id = any(%s)"
        args = (list(event_ids),)
    ecur.execute(sql, args)
    rows = ecur.fetchall()
    by_ev: dict = defaultdict(lambda: {"level": None, "urls": set(), "gids": set()})
    for eid, lvl, url, gid in rows:
        d = by_ev[eid]
        d["level"] = lvl or "none"
        if url:
            d["urls"].add(url.split("#")[0])
        if gid:
            d["gids"].add(str(gid))
    urls = sorted({u for d in by_ev.values() for u in d["urls"]})
    ev_by_url, gkg_by_url = lookup(scur, urls, [])
    # globaleventid on the article itself (GDELT lane): the event's ActionGeo place
    gids = sorted({g for d in by_ev.values() for g in d["gids"] if g.isdigit()})
    ev_by_gid = {}
    for i in range(0, len(gids), CHUNK):
        scur.execute("select globaleventid, actiongeo_type, actiongeo_fullname, actiongeo_countrycode, actiongeo_lat, actiongeo_long, actiongeo_featureid "
                     "from raw.gdelt_events where globaleventid = any(%s) and actiongeo_lat <> ''", (gids[i:i + CHUNK],))
        for g, t, full, cc, lat, lon, fid in scur.fetchall():
            c = _cand(t, full, cc, lat, lon, "gdelt_event", fid)
            if c:
                ev_by_gid[g] = c
    stats = Counter(events_checked=len(by_ev))
    updates = []
    for eid, d in by_ev.items():
        cands = []
        for u in d["urls"]:
            c = ev_by_url.get(u) or gkg_by_url.get(u)
            if c:
                cands.append(c)
        for g in d["gids"]:
            if g in ev_by_gid:
                cands.append(ev_by_gid[g])
        win = vote(cands)
        if win is None or _RANK[win["loc_level"]] <= _RANK[d["level"]]:
            stats["no_better_place"] += 1
            continue
        stats[f"set_{win['resolved_by']}_{win['loc_level']}"] += 1
        updates.append((eid, win))
    stats["events_updated"] = len(updates)
    if dry_run or not updates:
        return dict(stats)
    apply_updates(evg_conn, updates, commit=False)
    evg_conn.commit()
    return dict(stats)
