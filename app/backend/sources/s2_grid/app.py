"""S2-grid map viewer -- filter by thematic root/event code, see where those events are.

Two tables, one job each:
  * filtered.filtered_table (classify_gdelt_events.py) is the **code authority**. Every filter,
    tick list and label on this page speaks its extended thematic taxonomy
    (alteredeventrootcode / alteredeventcode). The original CAMEO columns in event_base are
    never filtered on.
  * filtered_ecv2_prod_metrics.event_base + geo_* + event_decay supply the **measurements** -- severity, casualties,
    tone, velocity, decay -- for the events the filtered table selects.

The UI's universe is therefore the classified set: 3.9 M of event_base's 8.5 M geolocated events
carry a classification, so tick-list counts always add up to what the map shows. raw.gkg is
still read for one thing, the article page title, which exists in no other table.

    python app.py                 # http://127.0.0.1:8130
    python app.py --port 9000 --host 0.0.0.0

Run it with the Gdelt project's interpreter so psycopg and resolve_dsn() are on hand:

    ../Gdelt/.venv/bin/python app.py

Read-only: every statement here is a SELECT, and the connection is opened with a
read-only transaction so it cannot be anything else. (Two indexes were added to
filtered.filtered_table out-of-band to make it usable -- see README.) stdlib http.server + psycopg, no new
Python dependencies; Leaflet and the Natural Earth borders are vendored in static/vendor, so
nothing is fetched from a CDN at run time.

WHAT IS ON THE MAP
  - S2 cells covering the visible area, at a level chosen from the zoom (see LEVEL_FOR_ZOOM),
    shaded by the severity of the events inside them. This is the grid.
  - One dot per GDELT location (lat/lon is location-grain, not event-grain -- 20 events at the
    same featureid share one coordinate), sized by how many matching events it carries.
  - Colour is the severity of the events at that location: green normal, yellow elevated,
    red critical, using the frozen spec's per-event weight w(e) (see SEV_EXPR).
  - A growing location -- one whose events are still accelerating per filtered_ecv2_prod_metrics.event_decay --
    gets a second, larger, translucent halo around its dot.

Only `is_point_location` events are mapped (D-009): types 1/2/5 carry country/state centroids,
which would pile thousands of unrelated events onto one fake coordinate.
"""

import argparse
import gzip
import html
import json
import math
import mimetypes
import re
import smtplib
import sys
import threading
import time
from datetime import datetime, timedelta
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import psycopg
from psycopg.rows import dict_row

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
sys.path.insert(0, str(HERE.parent / "Gdelt"))

from build_metrics import ALPHA, BETA, CAS_LOG_DENOM, GAMMA  # noqa: E402
from ingest_raw import resolve_dsn, _read_env_file  # noqa: E402

import s2  # noqa: E402

DSN = None
NEWS_DSN = None   # shaktidb_news, same server -- see api_news for why this is a second database

# The reclassified event table (classify_gdelt_events.py) is the code authority for this UI:
# alteredeventrootcode / alteredeventcode carry the extended thematic taxonomy, and the raw
# CAMEO columns in event_base are not used for filtering at all. It is mention-grain, one row
# per (event, mention), which is why every reference to it is an EXISTS or a LATERAL LIMIT 1.
FILTERED = "filtered.filtered_table"

# Root and code labels for that taxonomy live in the classifier's own JSON, not in ref.cameo_*,
# because roots 21-39 exist nowhere else. Roots 13-20 are original CAMEO carried through, and
# root 20 is in the data but missing from the JSON -- so ref.cameo_event_code stays as the
# fallback rather than printing "(unnamed)".
TAXONOMY_JSON = HERE.parent / "Gdelt" / "GDELT_Event_code_Filter" / "New_json_test_2.json"
ROOT_NAMES, CODE_NAMES, ROOT_SOURCE = {}, {}, {}


def load_taxonomy():
    try:
        doc = json.loads(TAXONOMY_JSON.read_text())
    except OSError as exc:
        sys.stderr.write(f"WARN: taxonomy labels unavailable ({exc}); falling back to ref.*\n")
        return
    for root in doc.get("gdelt_cameo_event_codes", []):
        rc = str(root.get("root_code", "")).strip()
        if not rc:
            continue
        ROOT_NAMES[rc] = root.get("action") or rc
        ROOT_SOURCE[rc] = root.get("source") or ""
        for code in root.get("event_codes", []):
            CODE_NAMES[str(code.get("code", "")).strip()] = code.get("description") or ""

# Per-event harm weight w(e), frozen spec v1.2 metric 3, minus the grain-scoped per-document
# dedup (that only means anything across a whole geo key -- see CLAUDE.md). Range [0, 1].
SEV_EXPR = f"""
CASE WHEN b.cas_kill IS NOT NULL OR b.cas_wound IS NOT NULL
       OR b.cas_arrest IS NOT NULL OR b.cas_affect IS NOT NULL
     THEN {ALPHA} * greatest(0, -b.goldsteinscale)/10.0
        + {BETA} * (CASE b.quadclass WHEN 4 THEN 1.0 WHEN 3 THEN 0.6
                                     WHEN 2 THEN 0.1 ELSE 0.0 END)
        + {GAMMA} * least(1.0, ( ln(1+coalesce(b.cas_kill,0))
                               + 0.50*ln(1+coalesce(b.cas_wound,0))
                               + 0.25*ln(1+coalesce(b.cas_arrest,0))
                               + 0.10*ln(1+coalesce(b.cas_affect,0)) ) / {CAS_LOG_DENOM})
     ELSE ({ALPHA} * greatest(0, -b.goldsteinscale)/10.0
        + {BETA} * (CASE b.quadclass WHEN 4 THEN 1.0 WHEN 3 THEN 0.6
                                     WHEN 2 THEN 0.1 ELSE 0.0 END)) / {ALPHA + BETA}
END"""

# Severity cuts. Measured over all point-location events in the current 90-day window these put
# ~66% green, ~21% yellow, ~13% red -- red stays rare enough to mean something.
TIER_YELLOW = 0.34
TIER_RED = 0.67

# A location counts as "growing" when this share of its fitted events are still accelerating.
GROWING_SHARE = 0.5

# Leaflet zoom -> S2 level. Level 4 cells are ~630 km on a side, level 12 ~2.4 km, level 15
# ~300 m, so this keeps roughly 40-150 cells across the viewport at every zoom.
LEVEL_FOR_ZOOM = {0: 2, 1: 2, 2: 3, 3: 4, 4: 4, 5: 5, 6: 6, 7: 7, 8: 8,
                  9: 9, 10: 10, 11: 11, 12: 12, 13: 13, 14: 14, 15: 15}
MAX_POINTS = 4000       # locations returned per request; the rest are still counted in cells
MAX_LOCATIONS = 150000  # safety valve on the group-by result (the whole table is ~100k)
CACHE_TTL = 120         # seconds; the underlying tables are rebuilt in batches, never live


def q(sql, params=()):
    """One read-only SELECT. Nothing in this process may write to the database."""
    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        conn.read_only = True
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()


def q_news(sql, params=()):
    """One read-only SELECT against shaktidb_news -- the separate news-media application's own
    database on the same server (see README's "Database" section on why it's separate from
    `gdelt`). Its raw.gdelt_events/gdelt_mentions/gdelt_gkg are a second, independently-ingested
    copy of GDELT that happens to stay current; this project's own filtered.filtered_table can
    lag behind filtered_ecv2_prod_metrics.event_base (see api_news), so it's used as a fallback URL
    source, not the primary one."""
    with psycopg.connect(NEWS_DSN, row_factory=dict_row) as conn:
        conn.read_only = True
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()


_cache = {}
_cache_lock = threading.Lock()


def cached(key, fn):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]
    val = fn()
    with _cache_lock:
        _cache[key] = (now, val)
        if len(_cache) > 200:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:100]:
                del _cache[k]
    return val


def tier(sev):
    return "red" if sev >= TIER_RED else ("yellow" if sev >= TIER_YELLOW else "green")


# --- filters -----------------------------------------------------------------------------

def _multi(p, key, shape):
    """Comma-separated multi-select -> a de-duplicated list. Every value must match the
    digits-only shape CAMEO uses, so nothing user-supplied can reach the SQL; anything else is
    dropped rather than escaped, because there is no legitimate CAMEO code it could be."""
    raw = ",".join(p.get(key) or [])
    out = []
    for v in raw.split(","):
        v = v.strip()
        if v and re.fullmatch(shape, v) and v not in out:
            out.append(v)
    return out[:400]


def _code_filter(p, window=None):
    """roots=/codes=/countries= (all multi-select) -> SQL fragment.

    filtered_ecv2_prod_metrics.event_base's eventrootcode/eventcode already hold the **altered** thematic
    taxonomy (roots 13-20 carried through from CAMEO, 22-39 from classify_gdelt_events.py), so
    this is a plain indexed column predicate again. It used to be a semi-join against
    filtered.filtered_table, which cost 8 s on a three-month series purely to de-duplicate that
    table's 15 M mention rows down to distinct events.

    Roots, codes and countries are ANDed: ticking roots 14 and 18 and then codes 141 and 145
    means "those two codes", since the code list only offers codes inside the ticked roots.
    countrycode is FIPS 10-4 (2-letter, e.g. "IN", "US") -- the same code event_base already
    carries, so no join is needed to filter by it, only to label it (see api_countries).
    """
    where, params = [], []
    roots = _multi(p, "roots", r"\d{2}")
    codes = _multi(p, "codes", r"\d{3,4}")
    countries = _multi(p, "countries", r"[A-Z]{1,2}")
    if roots:
        where.append("b.eventrootcode = ANY(%s)")
        params.append(roots)
    if codes:
        where.append("b.eventcode = ANY(%s)")
        params.append(codes)
    if countries:
        where.append("b.countrycode = ANY(%s)")
        params.append(countries)
    dw, dp = _date_filter(p)
    return where + dw, params + dp


def _date_filter(p):
    """date=YYYY-MM-DD -> that one day; all=1 -> the whole loaded window; span=<key> (the same
    SPANS keys the metrics panel's duration buttons use) -> that many days back from date (or
    the latest data day). span lets api_events/api_news -- both routed through _code_filter,
    below -- follow the metrics panel's own duration instead of staying pinned to whatever
    single day a location/cell happened to be clicked on, mirroring _window()'s anchor logic.

    Filtering on hour_bucket, not dateadded_ts::date: the two agree exactly (hour_bucket is
    dateadded_ts truncated to the hour) but a range on hour_bucket uses event_base_hour_idx,
    which turns a 0.75 s scan into a 0.07 s index read.

    The anchor is DATEADDED, the detection time -- never `event_day`. GDELT's Day column is the
    date of the event as the article describes it and reaches back to 2016 in this window
    (D-014), so a calendar built on it would scatter today's news across a decade.
    """
    if (p.get("all") or [""])[0] == "1":
        return [], []
    day = (p.get("date") or [""])[0].strip()
    span = (p.get("span") or [""])[0].strip()
    if span in SPANS:
        dmax = _data_max()
        anchor = (datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dmax.tzinfo)
                  if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
                  else dmax.replace(hour=0, minute=0, second=0, microsecond=0))
        end = anchor + timedelta(days=1)
        start = end - timedelta(days=SPANS[span][0])
        return (["b.hour_bucket >= %s", "b.hour_bucket < %s"], [start, end])
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return [], []
    return (["b.hour_bucket >= %s::date", "b.hour_bucket < %s::date + 1"], [day, day])


def _bbox_filter(p):
    """Viewport bounds. A viewport straddling the antimeridian arrives with west > east,
    which is two longitude ranges, not one."""
    try:
        n, s = float(p["n"][0]), float(p["s"][0])
        e, w = float(p["e"][0]), float(p["w"][0])
    except (KeyError, ValueError):
        return [], []
    pad = min(5.0, max(0.05, (n - s) * 0.15))
    where = ["b.lat BETWEEN %s AND %s"]
    params = [max(-90.0, s - pad), min(90.0, n + pad)]
    if w <= e:
        where.append("b.lon BETWEEN %s AND %s")
        params += [max(-180.0, w - pad), min(180.0, e + pad)]
    else:
        where.append("(b.lon >= %s OR b.lon <= %s)")
        params += [w - pad, e + pad]
    return where, params


def _cell_bbox_filter(p):
    """Exact bounds of one clicked S2 grid cell (cn/cs/ce/cw) -- unlike _bbox_filter's viewport
    version, deliberately unpadded, since padding here would pull in neighbouring cells and
    defeat the point of scoping a graph to just this one."""
    try:
        n, s = float(p["cn"][0]), float(p["cs"][0])
        e, w = float(p["ce"][0]), float(p["cw"][0])
    except (KeyError, ValueError):
        return [], []
    where = ["b.lat BETWEEN %s AND %s"]
    params = [s, n]
    if w <= e:
        where.append("b.lon BETWEEN %s AND %s")
        params += [w, e]
    else:
        where.append("(b.lon >= %s OR b.lon <= %s)")
        params += [w, e]
    return where, params


# Distinct locations inside one clicked cell's bbox pre-filter is a superset of the cell itself:
# S2 cells are only axis-aligned rectangles near the equator at low levels -- away from it, and
# at coarse levels generally, they render as visibly rotated quadrilaterals (the corners its own
# bbox is built from), so a bbox-only WHERE clause pulls in a wedge of the neighbouring cell too.
MAX_CELL_LOCATIONS = 20000


def _cell_locations(p):
    """(lats, lons) of exactly the locations inside one clicked S2 cell -- the bbox narrows the
    candidate rows cheaply, s2.cell_of() then keeps only the ones whose own cell token actually
    matches, so a series scoped to this cell agrees with the count printed on the cell itself.
    Returns (None, None) when ctoken/clevel/the bbox aren't all present."""
    try:
        token = (p.get("ctoken") or [""])[0].strip()
        level = int((p.get("clevel") or [""])[0])
    except ValueError:
        return None, None
    if not re.fullmatch(r"[0-9a-f]{1,16}", token):
        return None, None
    bw, bp = _cell_bbox_filter(p)
    if not bw:
        return None, None
    where = ["b.is_point_location", "b.lat IS NOT NULL", "b.lon IS NOT NULL"] + bw
    params = bp
    cw, cp = _code_filter(p)
    where += cw
    params += cp
    rows = q(
        f"SELECT DISTINCT b.lat, b.lon FROM filtered_ecv2_prod_metrics.event_base b "
        f"WHERE {' AND '.join(where)} LIMIT {MAX_CELL_LOCATIONS}",
        tuple(params),
    )
    matched = [(float(r["lat"]), float(r["lon"])) for r in rows
               if s2.cell_of(float(r["lat"]), float(r["lon"]), level).token == token]
    return [la for la, _ in matched], [lo for _, lo in matched]


def _location_or_cell_filter(p):
    """The two click-through scopes every per-selection endpoint (series, events, news)
    narrows to: one clicked dot (lat=/lon=) or one whole clicked S2 cell (ctoken=/clevel=/
    cn=/cs=/ce=/cw=). Returns (where, params, scope); scope is "world" when neither is present,
    and the caller should treat that as "no selection" rather than run the query unscoped."""
    try:
        lat, lon = float(p["lat"][0]), float(p["lon"][0])
        return ["b.lat = %s::real", "b.lon = %s::real"], [lat, lon], "location"
    except (KeyError, ValueError):
        pass
    lats, lons = _cell_locations(p)
    if lats is None:
        return [], [], "world"
    if not lats:
        return ["false"], [], "cell"  # cell has no locations under the current filters
    where = ["EXISTS (SELECT 1 FROM unnest(%s::real[], %s::real[]) AS t(lat, lon) "
             "         WHERE t.lat = b.lat AND t.lon = b.lon)"]
    return where, [lats, lons], "cell"


# --- API ---------------------------------------------------------------------------------

def _describe(rows, kind):
    """Attach labels from the taxonomy JSON, falling back to ref.cameo_event_code for the codes
    it does not carry (root 20 and its children exist in the data but not in the JSON)."""
    names = ROOT_NAMES if kind == "root" else CODE_NAMES
    missing = [r["code"] for r in rows if not names.get(r["code"])]
    fallback = {}
    if missing:
        fallback = {r["code"]: r["description"] for r in
                    q("SELECT code, description FROM ref.cameo_event_code WHERE code = ANY(%s)",
                      (missing,))}
    for r in rows:
        r["description"] = names.get(r["code"]) or fallback.get(r["code"]) or "(unnamed)"
        if kind == "root":
            r["source"] = ROOT_SOURCE.get(r["code"], "")
    return rows


def api_roots(p):
    """Thematic root codes, with how many mappable events each has on the selected day.

    count(DISTINCT globaleventid), not count(*): filtered_table has one row per mention, so a
    plain count would report the classifier's coverage of *articles* while the map plots events.
    """
    dw, dp = _date_filter(p)
    rows = q(
        "SELECT b.eventrootcode AS code, count(*) AS n_events "
        "  FROM filtered_ecv2_prod_metrics.event_base b "
        " WHERE b.is_point_location AND b.eventrootcode <> '' "
        + "".join(" AND " + w for w in dw) +
        " GROUP BY 1 ORDER BY 1",
        tuple(dp),
    )
    return {"roots": _describe(rows, "root")}


def api_codes(p):
    """Event codes under the ticked roots -- only those actually present on the selected day,
    so the code list can never offer a combination the map would come back empty for."""
    roots = _multi(p, "roots", r"\d{2}")
    if not roots:
        return {"roots": [], "codes": []}
    dw, dp = _date_filter(p)
    rows = q(
        "SELECT b.eventcode AS code, b.eventrootcode AS root, count(*) AS n_events "
        "  FROM filtered_ecv2_prod_metrics.event_base b "
        " WHERE b.is_point_location AND b.eventrootcode = ANY(%s) AND b.eventcode <> '' "
        + "".join(" AND " + w for w in dw) +
        " GROUP BY 1, 2 ORDER BY 1",
        (roots, *dp),
    )
    return {"roots": roots, "codes": _describe(rows, "code")}


def api_countries(p):
    """Countries with how many mappable events each has on the selected day.

    event_base only carries the FIPS 10-4 code (countrycode); the display name comes from
    filtered_ecv2_prod_metrics.geo_dim's grain='country' rows, which already hold the mode() dominant
    spelling per code (see build_filtered_ecv2_prod_metrics.py's geo_dim stage) -- no new lookup table.
    """
    dw, dp = _date_filter(p)
    rows = q(
        "SELECT b.countrycode AS code, "
        "       coalesce(gd.name, b.countrycode) AS description, "
        "       count(*) AS n_events "
        "  FROM filtered_ecv2_prod_metrics.event_base b "
        "  LEFT JOIN filtered_ecv2_prod_metrics.geo_dim gd "
        "         ON gd.grain = 'country' AND gd.geo_key = b.countrycode "
        " WHERE b.is_point_location AND b.countrycode <> '' "
        + "".join(" AND " + w for w in dw) +
        " GROUP BY 1, 2 ORDER BY 2",
        tuple(dp),
    )
    return {"countries": rows}


def _locations(p):
    """One row per distinct coordinate in the viewport, with its event count, mean severity
    and how much of it is still growing. Grouping in SQL is what keeps this cheap: a filtered
    viewport is thousands of coordinates, not millions of events."""
    where = ["b.is_point_location", "b.lat IS NOT NULL", "b.lon IS NOT NULL"]
    params = []
    for frag, prm in (_code_filter(p), _bbox_filter(p)):
        where += frag
        params += prm
    sql = f"""
        SELECT b.lat, b.lon,
               count(*)                                    AS n_events,
               avg({SEV_EXPR})                             AS sev_mean,
               max({SEV_EXPR})                             AS sev_max,
               sum(b.n_mentions)                           AS n_mentions,
               avg(b.tone_mean)                            AS tone_mean,
               count(*) FILTER (WHERE d.decay_state = 'growing') AS n_growing,
               count(d.globaleventid)                      AS n_fitted,
               max(b.dateadded_ts)                         AS last_seen,
               -- max(), not an ordered array_agg: a coordinate is one GDELT featureid, so the
               -- names at it are the same string anyway, and the ordered aggregate more than
               -- doubled the cost of this query over the full table.
               max(b.fullname)                             AS place
          FROM filtered_ecv2_prod_metrics.event_base b
          LEFT JOIN filtered_ecv2_prod_metrics.event_decay d ON d.globaleventid = b.globaleventid
         WHERE {' AND '.join(where)}
         GROUP BY b.lat, b.lon
         ORDER BY count(*) DESC
         LIMIT {MAX_LOCATIONS}
    """
    return q(sql, tuple(params))


def api_map(p):
    """The map payload: S2 cells for the grid, plus the individual locations inside them."""
    try:
        zoom = int(float((p.get("zoom") or ["2"])[0]))
    except ValueError:
        zoom = 2
    level = LEVEL_FOR_ZOOM.get(max(0, min(15, zoom)), 13)
    key = ("map", level, tuple(sorted((k, tuple(v)) for k, v in p.items() if k != "_")))

    def build():
        t0 = time.time()
        rows = _locations(p)
        cells = {}
        points = []
        for r in rows:
            lat, lon = float(r["lat"]), float(r["lon"])
            n = r["n_events"]
            sev = float(r["sev_mean"] or 0)
            fitted, growing = r["n_fitted"] or 0, r["n_growing"] or 0
            is_growing = fitted > 0 and growing / fitted >= GROWING_SHARE
            points.append({
                "lat": lat, "lon": lon, "n": n,
                "sev": round(sev, 3), "sev_max": round(float(r["sev_max"] or 0), 3),
                "tier": tier(sev), "growing": is_growing,
                "growth": round(growing / fitted, 2) if fitted else None,
                "mentions": r["n_mentions"], "tone": round(float(r["tone_mean"] or 0), 2),
                "place": r["place"] or "(unnamed)",
                "last": r["last_seen"].isoformat() if r["last_seen"] else None,
            })
            cell = s2.cell_of(lat, lon, level)
            c = cells.get(cell.token)
            if c is None:
                c = cells[cell.token] = {
                    "token": cell.token, "poly": [[round(a, 5), round(b, 5)]
                                                  for a, b in cell.corners()],
                    "n": 0, "sev_sum": 0.0, "n_growing": 0, "n_fitted": 0, "n_loc": 0,
                }
            c["n"] += n
            c["sev_sum"] += sev * n
            c["n_growing"] += growing
            c["n_fitted"] += fitted
            c["n_loc"] += 1

        out_cells = []
        for c in cells.values():
            sev = c["sev_sum"] / c["n"] if c["n"] else 0.0
            grow = c["n_growing"] / c["n_fitted"] if c["n_fitted"] else 0.0
            out_cells.append({
                "token": c["token"], "poly": c["poly"], "n": c["n"], "n_loc": c["n_loc"],
                "sev": round(sev, 3), "tier": tier(sev), "growth": round(grow, 2),
                "growing": c["n_fitted"] > 0 and grow >= GROWING_SHARE,
            })

        # Points are capped for the browser's sake; the heaviest and most severe survive, and
        # the cell layer still accounts for every event behind the ones dropped.
        points.sort(key=lambda d: (d["sev"] * 3 + 1) * d["n"], reverse=True)
        truncated = len(points) > MAX_POINTS
        return {
            "level": level, "zoom": zoom,
            "cell_km": round(s2.cell_edge_km(level), 1),
            "cells": out_cells,
            "points": points[:MAX_POINTS],
            "n_locations": len(points), "truncated": truncated,
            "n_events": sum(c["n"] for c in out_cells),
            "ms": int((time.time() - t0) * 1000),
        }

    return cached(key, build)


MAX_GRID_SAMPLES = 220  # per axis -- keeps a pathological viewport/level combo from blowing up


def _full_grid_cells(n, s, w, e, level):
    """Every S2 cell token+corners touching [s, n] x the w->e longitude span (handling an
    antimeridian-crossing viewport the same way _bbox_filter does), found by sampling: S2's
    cube projection has no cheap closed-form "cells in this lat/lon box" query, so this walks a
    grid of points spaced under a third of a cell's width and dedups by token. Coarse enough to
    miss a sliver cell only a hair past the viewport edge, which is exactly the effect padding
    the viewport itself would have -- not a correctness problem for a region picker."""
    edge_deg = max(1e-6, s2.cell_edge_km(level) / 111.0)
    lat_span = max(1e-6, n - s)
    lon_span = (e - w) if w <= e else (e - w + 360)
    lon_span = max(1e-6, lon_span)
    cos_lat = max(0.05, math.cos(math.radians(min(89.0, max(abs(n), abs(s))))))
    ny = min(MAX_GRID_SAMPLES, max(1, int(lat_span / (edge_deg / 3)) + 1))
    nx = min(MAX_GRID_SAMPLES, max(1, int(lon_span / (edge_deg / cos_lat / 3)) + 1))

    seen = {}
    for iy in range(ny + 1):
        lat = max(-89.9, min(89.9, s + lat_span * iy / ny))
        for ix in range(nx + 1):
            lon = ((w + lon_span * ix / nx + 180) % 360) - 180
            cell = s2.cell_of(lat, lon, level)
            if cell.token not in seen:
                seen[cell.token] = [[round(a, 5), round(b, 5)] for a, b in cell.corners()]
    return [{"token": tok, "poly": poly} for tok, poly in seen.items()]


def api_grid(p):
    """Every S2 cell tiling the viewport at the zoom-derived level -- unlike api_map's cells,
    every cell is included whether or not it has any data, so the alert-region picker
    (regionSelecting in app.js) can pick an empty area, not just wherever an event happens to
    have landed. Pure geometry, no DB query -- cheap even at fine levels.

    `level` overrides the zoom-derived one when present: showing a saved alert rule's own
    region (see showRuleOnMap() in app.js) needs the grid at that rule's own cell_level, which
    is whatever level it happened to be picked at and has nothing to do with the map's current
    zoom when the rule list is opened later."""
    try:
        zoom = int(float((p.get("zoom") or ["2"])[0]))
    except ValueError:
        zoom = 2
    try:
        level = int((p.get("level") or [""])[0])
        if not (0 <= level <= 30):
            raise ValueError
    except ValueError:
        level = LEVEL_FOR_ZOOM.get(max(0, min(15, zoom)), 13)
    try:
        n, s = float(p["n"][0]), float(p["s"][0])
        e, w = float(p["e"][0]), float(p["w"][0])
    except (KeyError, ValueError):
        return {"level": level, "cell_km": round(s2.cell_edge_km(level), 1), "cells": []}
    key = ("grid", level, round(n, 3), round(s, 3), round(e, 3), round(w, 3))
    return cached(key, lambda: {
        "level": level, "cell_km": round(s2.cell_edge_km(level), 1),
        "cells": _full_grid_cells(n, s, w, e, level),
    })


def api_events(p):
    """The individual events behind one dot, or behind one whole clicked grid cell, for the
    click-through panel."""
    frag, prm, scope = _location_or_cell_filter(p)
    if scope == "world":
        return {"scope": scope, "events": []}
    # ::real matters -- lat/lon are float4, and comparing them against a float8 literal
    # (which is what a Python float arrives as) never matches.
    where = ["b.is_point_location"] + frag
    params = list(prm)
    cfrag, cprm = _code_filter(p)
    where += cfrag
    params += cprm
    rows = q(
        f"""SELECT b.globaleventid, b.dateadded_ts, b.fullname, b.lat, b.lon,
                   b.actor1code, b.actor2code, b.quadclass, b.goldsteinscale, b.n_mentions,
                   b.tone_mean, b.cas_kill, b.cas_wound, b.cas_arrest,
                   {SEV_EXPR} AS sev, d.decay_state, d.half_life_hours,
                   b.eventcode, b.eventrootcode, b.decision_kind AS classification_method
              FROM filtered_ecv2_prod_metrics.event_base b
              LEFT JOIN filtered_ecv2_prod_metrics.event_decay d ON d.globaleventid = b.globaleventid
             WHERE {' AND '.join(where)}
             ORDER BY {SEV_EXPR} DESC NULLS LAST, b.n_mentions DESC NULLS LAST
             LIMIT {40 if scope == "location" else 80}""",
        tuple(params),
    )
    for r in rows:
        r["dateadded_ts"] = r["dateadded_ts"].isoformat() if r["dateadded_ts"] else None
        r["sev"] = round(float(r["sev"] or 0), 3)
        r["tier"] = tier(r["sev"])
        r["description"] = CODE_NAMES.get(r["eventcode"] or "", "")
    return {"scope": scope, "events": rows}


UNIVERSE_N = None   # events carrying a classification; counted once at startup, see main()


def universe_count():
    """How many events this UI can map. filtered_ecv2_prod_metrics.event_base *is* the classified set, so
    this is a plain count; it is still done once at startup because api_meta is on the critical
    path -- the tick lists wait for it."""
    global UNIVERSE_N
    if UNIVERSE_N is None:
        UNIVERSE_N = q("SELECT count(*) AS n FROM filtered_ecv2_prod_metrics.event_base "
                       "WHERE is_point_location")[0]["n"]
    return UNIVERSE_N


def api_meta(p):
    """Bounds for the calendar. min()/max() on an indexed column, so this is free."""
    def build():
        row = q("SELECT min(hour_bucket) AS t0, max(hour_bucket) AS t1 "
                "  FROM filtered_ecv2_prod_metrics.event_base")[0]
        return {
            "t0": row["t0"].isoformat() if row["t0"] else None,
            "t1": row["t1"].isoformat() if row["t1"] else None,
            "date_min": row["t0"].date().isoformat() if row["t0"] else None,
            # The latest day is the default view. It is a partial day -- the window ends at
            # 09:45 UTC -- which is why its event count is lower than a full day's.
            "date_max": row["t1"].date().isoformat() if row["t1"] else None,
            "n_events": universe_count(),
            "tiers": {"yellow": TIER_YELLOW, "red": TIER_RED},
        }
    return cached(("meta",), build)


# --- analytics ----------------------------------------------------------------------------

# Timeline spans the selector offers, in days, and the bucket each one aggregates into. The
# bucket is chosen so every span lands between ~90 and ~170 points: dense enough to show shape,
# sparse enough that the browser draws it in one frame.
SPANS = {
    "1d": (1, "1 hour", 1), "7d": (7, "1 hour", 1), "14d": (14, "3 hours", 3),
    "21d": (21, "3 hours", 3), "1m": (30, "6 hours", 6), "2m": (60, "12 hours", 12),
    "3m": (90, "1 day", 24),
}
DEFAULT_SPAN = "1m"

# Quad class is an ordered cooperation -> conflict scale, not four unrelated categories:
# 1 verbal cooperation, 2 material cooperation, 3 verbal conflict, 4 material conflict.
QUAD_SQL = ", ".join(
    f"count(*) FILTER (WHERE b.quadclass = {i}) AS n{i}" for i in (1, 2, 3, 4)
)


def _span(p):
    key = (p.get("span") or [""])[0].strip()
    return key if key in SPANS else DEFAULT_SPAN


def _data_max():
    return cached(("data_max",), lambda: q(
        "SELECT max(hour_bucket) AS t FROM filtered_ecv2_prod_metrics.event_base")[0]["t"])


def _window(p):
    """The graph window as two concrete timestamps: `span` days back from the selected day.

    Resolved in Python, not in a SQL CTE. When the bounds came out of a `WITH bounds AS (...)`
    the planner could no longer see them as constants and stopped using event_base_hour_idx --
    a month of one root took 9.8 s instead of 0.5 s. Passing real timestamps as parameters is
    the whole fix.

    t1 is clamped to where the data actually stops, or the newest day's window would run to
    midnight and the graph would cliff to zero for hours GDELT has not delivered -- which reads
    as "it stopped happening" rather than "we stopped looking".
    """
    key = _span(p)
    days, bucket, hours = SPANS[key]
    dmax = _data_max()
    day = (p.get("date") or [""])[0].strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        anchor = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dmax.tzinfo)
    else:
        anchor = dmax.replace(hour=0, minute=0, second=0, microsecond=0)
    end = anchor + timedelta(days=1)
    t1 = min(end, dmax + timedelta(hours=1))
    t0 = end - timedelta(days=days)
    return key, days, bucket, hours, t0, t1


def api_series(p):
    """The time series every graph on the right-hand panel is drawn from.

    One pass over filtered_ecv2_prod_metrics.event_base, bucketed, with the code/location filters applied.
    Deliberately no count(DISTINCT (lat, lon)) per bucket: it cost 8.4 s of an 11 s three-month
    query -- five times the rest of it put together -- to fill a field nothing on the page read. the
    derived rates (velocity, acceleration) are differences of that series, computed here so the
    page never has to know the bucket width. `generate_series` supplies the empty buckets --
    without them a quiet week would draw as a straight line between two spikes and the
    acceleration would be wrong.
    """
    key, days, bucket, hours, t0, t1 = _window(p)
    where = ["b.is_point_location"]
    params = []
    cw, cp = _code_filter({k: v for k, v in p.items() if k not in ("date", "all")},
                          window=(t0, t1))
    where += cw
    params += cp

    frag, prm, scope = _location_or_cell_filter(p)
    where += frag
    params += prm
    lats, lons = prm if scope == "cell" and frag != ["false"] else ([], [])

    def build():
        sql = f"""
        WITH grid AS (
            SELECT generate_series(date_trunc('hour', %s::timestamptz),
                                   %s::timestamptz - interval '1 second',
                                   interval '{bucket}') AS t
        ),
        ev AS (
            SELECT date_trunc('hour', b.hour_bucket)
                     - make_interval(hours =>
                         (extract(hour FROM b.hour_bucket)::int %% {hours}))   -- %% : literal
                                                                              -- modulo, not a
                                                                              -- psycopg slot
                   AS t,
                   count(*) AS n,
                   sum(b.n_mentions) AS n_mentions,
                   avg({SEV_EXPR}) AS sev_mean,
                   count(*) FILTER (WHERE {SEV_EXPR} >= {TIER_RED}) AS n_red,
                   count(*) FILTER (WHERE {SEV_EXPR} >= {TIER_YELLOW}
                                      AND {SEV_EXPR} < {TIER_RED}) AS n_yellow,
                   count(*) FILTER (WHERE {SEV_EXPR} < {TIER_YELLOW}) AS n_green,
                   avg(b.tone_mean) AS tone_mean,
                   {QUAD_SQL},
                   -- Events *carrying* a casualty reading, never the sum of the readings:
                   -- V1COUNTS is document-grain and one casualty document is attributed to
                   -- 10.58 events on average (D-003), so a sum is meaningless by construction.
                   count(*) FILTER (WHERE b.cas_kill IS NOT NULL OR b.cas_wound IS NOT NULL
                                       OR b.cas_arrest IS NOT NULL
                                       OR b.cas_affect IS NOT NULL) AS n_cas
              FROM filtered_ecv2_prod_metrics.event_base b
             WHERE {' AND '.join(where)}
               AND b.hour_bucket >= %s AND b.hour_bucket < %s
             GROUP BY 1
        )
        SELECT g.t, coalesce(ev.n, 0) AS n, coalesce(ev.n_mentions, 0) AS n_mentions,
               ev.sev_mean, coalesce(ev.n_red, 0) AS n_red,
               coalesce(ev.n_yellow, 0) AS n_yellow, coalesce(ev.n_green, 0) AS n_green,
               ev.tone_mean,
               coalesce(ev.n1, 0) AS n1, coalesce(ev.n2, 0) AS n2,
               coalesce(ev.n3, 0) AS n3, coalesce(ev.n4, 0) AS n4,
               coalesce(ev.n_cas, 0) AS n_cas
          FROM grid g LEFT JOIN ev ON ev.t = g.t
         ORDER BY g.t
        """
        # Placeholder order follows the SQL text: the grid bounds, then the code/location
        # filters, then the same bounds again in `ev`.
        rows = q(sql, tuple([t0, t1] + params + [t0, t1]))
        # The clamp still leaves a *partial* final bucket (a 12-hour bucket holding one hour of
        # data). Drop it rather than plot a fraction as if it were a whole bucket.
        data_max = _data_max()
        while rows and (rows[-1]["t"] + timedelta(hours=hours)) > data_max + timedelta(hours=1):
            rows.pop()

        out, prev_v = [], None
        for r in rows:
            # Velocity is events per hour (spec metric 1), so it is comparable across spans
            # even though the bucket width is not.
            v = r["n"] / hours
            out.append({
                "t": r["t"].isoformat(),
                "n": r["n"], "mentions": r["n_mentions"],
                "sev": round(float(r["sev_mean"]), 3) if r["sev_mean"] is not None else None,
                "green": r["n_green"], "yellow": r["n_yellow"], "red": r["n_red"],
                "tone": round(float(r["tone_mean"]), 2) if r["tone_mean"] is not None else None,
                "q1": r["n1"], "q2": r["n2"], "q3": r["n3"], "q4": r["n4"],
                "cas": r["n_cas"],
                "vel": round(v, 3),
                "acc": round(v - prev_v, 3) if prev_v is not None else 0.0,
            })
            prev_v = v

        tot = sum(b["n"] for b in out)
        q_tot = sum(b["q1"] + b["q2"] + b["q3"] + b["q4"] for b in out)
        sev_num = sum((b["sev"] or 0) * b["n"] for b in out)
        summary = {
            "n_events": tot,
            "n_mentions": sum(b["mentions"] for b in out),
            "n_buckets": len(out),
            "n_quiet_buckets": sum(1 for b in out if b["n"] == 0),
            "sev_mean": round(sev_num / tot, 3) if tot else None,
            "green": sum(b["green"] for b in out),
            "yellow": sum(b["yellow"] for b in out),
            "red": sum(b["red"] for b in out),
            "vel_mean": round(tot / (days * 24), 3),
            "vel_peak": round(max((b["vel"] for b in out), default=0), 3),
            "acc_peak": round(max((b["acc"] for b in out), default=0), 3),
            "acc_trough": round(min((b["acc"] for b in out), default=0), 3),
            "conflict_share": round((sum(b["q3"] + b["q4"] for b in out)) / q_tot, 4)
                              if q_tot else None,
            "material_conflict_share": round(sum(b["q4"] for b in out) / q_tot, 4)
                                       if q_tot else None,
            "n_cas": sum(b["cas"] for b in out),
            "peak_bucket": max(out, key=lambda b: b["n"])["t"] if out else None,
        }
        payload = {"span": key, "days": days, "bucket_hours": hours, "bucket": bucket,
                   "scope": scope, "buckets": out, "summary": summary}
        if scope == "cell":
            # The exact locations this scope resolved to (see _cell_locations) -- sent back so
            # the busiest-locations chart can match against them precisely instead of the cell's
            # bbox, which for a rotated cell would include a wedge of its neighbour too.
            payload["cell_locs"] = list(zip(lats, lons))
        return payload

    return cached(("series", key, tuple(sorted((k, tuple(v)) for k, v in p.items()))), build)


WARM_INTERVAL = 100   # seconds; under CACHE_TTL (120s) so a warmed span never goes cold


def warm_series_loop(interval=WARM_INTERVAL):
    """Keeps api_series warm for the unfiltered "Selection metrics" default view -- every span
    on the sidebar with no location/code filters applied -- so opening the page or clicking
    between duration buttons never pays the several-second full-table scan cold (see api_series's
    docstring: this query has no selective index to fall back on, so first-hit latency is real).

    Params mirror exactly what static/app.js's renderMetrics() sends for that view (date=<the
    selected day>, span=<key>, nothing else) -- cached() keys on the raw param dict, not the
    resolved window, so anything less exact would warm a cache entry no request ever reads.
    """
    while True:
        try:
            day = _data_max().strftime("%Y-%m-%d")
            for span in SPANS:
                api_series({"date": [day], "span": [span]})
        except Exception as exc:
            sys.stderr.write(f"series cache warmer error: {exc!r}\n")
        time.sleep(interval)


def api_location(p):
    """Everything filtered_ecv2_prod_metrics.geo_metrics knows about the clicked coordinate's location.

    These are the frozen spec's 8 metrics as built -- computed over *all* events at the
    location, not just the ticked codes, because that is how the table is built. The page
    labels them accordingly; the code-filtered view of the same place is api_series().
    """
    try:
        lat, lon = float(p["lat"][0]), float(p["lon"][0])
    except (KeyError, ValueError):
        return {"location": None}
    row = q("""SELECT b.loc_key, b.countrycode, b.adm1code, max(b.fullname) AS fullname
                 FROM filtered_ecv2_prod_metrics.event_base b
                WHERE b.is_point_location AND b.lat = %s::real AND b.lon = %s::real
                GROUP BY 1, 2, 3 ORDER BY count(*) DESC LIMIT 1""", (lat, lon))
    if not row:
        return {"location": None}
    loc = row[0]
    met = q("SELECT * FROM filtered_ecv2_prod_metrics.geo_metrics WHERE grain = 'loc' AND geo_key = %s",
            (loc["loc_key"],))
    dim = q("SELECT name, full_name, country_name, adm1_name, n_events "
            "  FROM filtered_ecv2_prod_metrics.geo_dim WHERE grain = 'loc' AND geo_key = %s", (loc["loc_key"],))
    parents = q("""SELECT grain, geo_key, n_events, harm_score, severity_tier, velocity_mean,
                          conflict_share, half_life_hours
                     FROM filtered_ecv2_prod_metrics.geo_metrics
                    WHERE (grain, geo_key) IN (('adm1', %s), ('country', %s))""",
                (loc["adm1code"], loc["countrycode"]))
    return {
        "location": {"loc_key": loc["loc_key"], "lat": lat, "lon": lon,
                     "fullname": loc["fullname"], **(dim[0] if dim else {})},
        "metrics": met[0] if met else None,
        "parents": parents,
    }


def api_event(p):
    """One event: its own row, its classification, its fitted decay, and the mention curve that
    decay was fitted to.

    Both the classification and the curve come from filtered.filtered_table, which is indexed on
    globaleventid, so each is an index lookup even though the table holds 15 M rows. The curve is
    the only place the decay model can be judged by eye -- fit_r2 averages ~0.40 across the
    corpus, so seeing the actual points matters.
    """
    gid = (p.get("gid") or [""])[0].strip()
    if not gid.isdigit():
        return {"event": None}
    ev = q(f"""SELECT b.*, {SEV_EXPR} AS sev, d.lambda, d.half_life_hours, d.fit_r2,
                      d.n_buckets, d.mention_count, d.decay_state,
                      fc.matched_signals, fc.alt_candidate_root
                 FROM filtered_ecv2_prod_metrics.event_base b
                 LEFT JOIN filtered_ecv2_prod_metrics.event_decay d ON d.globaleventid = b.globaleventid
                 -- matched_signals and alt_candidate_root are the classifier's audit trail and
                 -- live only in the mention-grain table. LIMIT 1, not a join: one event never
                 -- carries two classifications (verified), so this reads one row, not N.
                 LEFT JOIN LATERAL (
                       SELECT f.matched_signals, f.alt_candidate_root
                         FROM {FILTERED} f WHERE f.globaleventid = b.globaleventid LIMIT 1
                 ) fc ON true
                WHERE b.globaleventid = %s""", (int(gid),))
    if not ev:
        return {"event": None}
    curve = q(f"""SELECT date_trunc('hour', f.mentiontimedate) AS t, count(*) AS n
                    FROM {FILTERED} f
                   WHERE f.globaleventid = %s AND f.mentiontimedate IS NOT NULL
                   GROUP BY 1 ORDER BY 1""", (int(gid),))
    e = ev[0]
    e["sev"] = round(float(e["sev"] or 0), 3)
    e["tier"] = tier(e["sev"])
    e["description"] = CODE_NAMES.get(e["eventcode"] or "", "")
    e["root_description"] = ROOT_NAMES.get(e["eventrootcode"] or "", "")
    return {
        "event": e,
        "curve": [{"t": r["t"].isoformat(), "n": r["n"]} for r in curve],
    }


# The headline lives in GKG's V2EXTRASXML as <PAGE_TITLE>, sometimes CDATA-wrapped. That column
# averages 397 KB/row, so it is never selected whole -- the substring is extracted server-side
# and only the title crosses the wire.
TITLE_EXPR = (
    r"substring(g.v2extrasxml from '<PAGE_TITLE>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</PAGE_TITLE>')"
)


def _host(url):
    """The outlet, from the URL -- filtered_table has no mentionsourcename column."""
    if not url:
        return None
    host = url.split("//", 1)[-1].split("/", 1)[0].split("@")[-1].split(":")[0]
    return host[4:] if host.startswith("www.") else host


def _mention_when(v):
    """mentiontimedate/dateadded arrives as a real timestamptz from this project's own tables,
    or as a plain 'YYYYMMDDHHMMSS' string (GDELT's native format) from shaktidb_news's mirrored
    raw.gdelt_mentions/gdelt_events -- normalise either to 'YYYY-MM-DD HH:MM'."""
    if not v:
        return None
    if hasattr(v, "isoformat"):
        return v.isoformat(sep=" ", timespec="minutes")
    s = str(v)
    return f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}" if len(s) >= 12 else None


def _resolve_news(gids):
    """Headlines + source URLs for a list of globaleventids -- backs /api/news.

    raw.mentions is indexed on globaleventid and raw.gkg on v2documentidentifier, so this stays
    an index lookup even though both tables are tens of millions of rows. Join path is the one
    validated route: events -> mentions.mentionidentifier = gkg.v2documentidentifier.

    URLs, times and tone come from the filtered table; raw.gkg is kept for one thing only -- the
    page title, which exists nowhere else. filtered_table has no mentionsourcename either, so
    the outlet is the URL's host.
    """
    if not gids:
        return []
    rows = q(
        f"""SELECT f.globaleventid, f.mentionidentifier AS url, f.mentiontimedate,
                   f.mentiondoctone, {TITLE_EXPR} AS title
              FROM {FILTERED} f
              LEFT JOIN raw.gkg g ON g.v2documentidentifier = f.mentionidentifier
             WHERE f.globaleventid = ANY(%s) AND f.mentionidentifier IS NOT NULL
             ORDER BY f.mentiontimedate
             LIMIT 120""",
        ([int(g) for g in gids],),
    )

    # This project's own filtered.filtered_table (classify_gdelt_events.py's output) can lag
    # filtered_ecv2_prod_metrics.event_base by a large stretch of globaleventids -- as of this writing, a
    # total gap: nothing event_base currently serves is old enough for filtered_table to cover
    # yet (see README/METRICS.md). Rather than show "no article found" for events that in fact
    # have coverage, fall back to this same database's raw.mentions/raw.gkg next: that's the
    # direct ingestion Gdelt/run_pipeline.py builds event_base from (raw.* -> classify ->
    # filtered_ecv2_prod_metrics.*), so it is never older than event_base itself -- unlike
    # shaktidb_news below, which is a separate application's independent ingestion and can lag.
    if not rows:
        rows = q(
            f"""SELECT m.globaleventid, m.mentionidentifier AS url, m.mentiontimedate,
                       m.mentiondoctone, {TITLE_EXPR} AS title
                  FROM raw.mentions m
                  LEFT JOIN raw.gkg g ON g.v2documentidentifier = m.mentionidentifier
                 WHERE m.globaleventid = ANY(%s) AND m.mentionidentifier IS NOT NULL
                 ORDER BY m.mentiontimedate
                 LIMIT 120""",
            ([str(g) for g in gids],),   # raw.mentions.globaleventid is text here, not int
        )

    # Last fallback: shaktidb_news, a separate application's database on the same server, with
    # its own independently-ingested GDELT copy (see README's "Database" section for why two
    # GDELT copies live on this one Postgres instance). Only reached if this project's own
    # tables -- both filtered_table and raw.mentions above -- have nothing for these gids.
    if not rows:
        rows = q_news(
            f"""SELECT m.globaleventid, m.mentionidentifier AS url, m.mentiontimedate,
                       m.mentiondoctone, {TITLE_EXPR} AS title
                  FROM raw.gdelt_mentions m
                  LEFT JOIN raw.gdelt_gkg g ON g.v2documentidentifier = m.mentionidentifier
                 WHERE m.globaleventid = ANY(%s) AND m.mentionidentifier IS NOT NULL
                 ORDER BY m.mentiontimedate
                 LIMIT 120""",
            (gids,),   # shaktidb_news stores globaleventid as text, not int -- no cast here
        )
    if not rows:
        # Last resort: raw.gdelt_events is event-grain (GDELT's SOURCEURL, one per event, no
        # title/tone/outlet-specific mention) but covers events shaktidb_news's own mentions
        # table hasn't picked up a mention row for yet either.
        rows = [
            {"globaleventid": r["globaleventid"], "url": r["sourceurl"],
             "mentiontimedate": r["dateadded"], "mentiondoctone": None, "title": None}
            for r in q_news(
                "SELECT globaleventid, sourceurl, dateadded FROM raw.gdelt_events "
                "WHERE globaleventid = ANY(%s) AND sourceurl IS NOT NULL", (gids,))
        ]

    # GDELT reports syndicated copies separately -- one wire story can arrive as 40 mentions
    # with identical titles on different affiliate domains. Collapse on the title, keep the
    # first URL, and count the rest as extra coverage.
    seen, news = {}, []
    for r in rows:
        # Page titles arrive HTML-encoded ("&#x2014;", "&amp;"). Decode once here so the browser
        # escapes a real character rather than re-escaping the entity into visible mojibake.
        t = html.unescape(r["title"] or "").strip()
        key = t.lower() or (r["url"] or "")
        if key in seen:
            seen[key]["n_copies"] += 1
            continue
        item = {
            "title": t or None,
            "url": r["url"],
            "source": _host(r["url"]),
            "gid": r["globaleventid"],
            "when": _mention_when(r["mentiontimedate"]),
            "tone": (round(float(r["mentiondoctone"]), 1)
                     if r["mentiondoctone"] is not None else None),
            "n_copies": 1,
        }
        seen[key] = item
        news.append(item)
    return news[:25]


def api_news(p):
    """Headlines + source URLs behind an event, behind everything at one coordinate, or behind
    everything in one clicked grid cell."""
    gid = (p.get("gid") or [""])[0].strip()
    if gid.isdigit():
        gids = [gid]
    else:
        # No event given: take the most-reported events at this coordinate (or across the whole
        # clicked cell), under the same filters the map is showing, and pool their coverage.
        frag, prm, scope = _location_or_cell_filter(p)
        if scope == "world":
            return {"news": []}
        where = ["b.is_point_location"] + frag
        params = list(prm)
        cfrag, cprm = _code_filter(p)
        where += cfrag
        params += cprm
        rows = q(f"""SELECT b.globaleventid FROM filtered_ecv2_prod_metrics.event_base b
                      WHERE {' AND '.join(where)}
                      ORDER BY b.n_mentions DESC NULLS LAST LIMIT 12""", tuple(params))
        gids = [str(r["globaleventid"]) for r in rows]
        if not gids:
            return {"news": []}
    return {"news": _resolve_news(gids), "gids": gids}


# --- alerts -------------------------------------------------------------------------------
#
# A deliberate, documented exception to the read-only design above (see README's "everything
# is read-only" guarantee): alert rules and history have to persist somewhere, and the shared
# filtered_ecv2_prod_metrics.* analytics tables are not it. A separate `alerts` schema keeps that
# exception visible in \dn/\dt listings rather than mixed into the read-only tier, and write_q()
# (below) is the only place in this file that is not opened read_only.

ALERTS_SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS alerts;

-- One-time migration off the old code_severity/cell_tier design: a rule used to describe a
-- severity floor over a country/code scope (or watch every cell in that scope for a colour
-- change); a rule now instead watches a hand-picked set of grid cells for any matching event,
-- for one named user (see api_alert_rules_post). The two shapes don't reconcile column-for
-- -column, so a database still carrying the old `rules.kind` column gets its alert tables
-- dropped and rebuilt fresh -- alert rules are cheap to recreate, unlike the read-only
-- analytics tables the rest of this app never touches.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = 'alerts' AND table_name = 'rules' AND column_name = 'kind'
    ) THEN
        DROP TABLE IF EXISTS alerts.cell_tier_state CASCADE;
        DROP TABLE IF EXISTS alerts.log CASCADE;
        DROP TABLE IF EXISTS alerts.rules CASCADE;
    END IF;
END $$;

-- Placeholder identities until this UI is embedded in the login-bearing "Mother UI" it is
-- being built for -- alert rules belong to a user_id, not a free-typed email, so a rule reads
-- as "notify Alice", not "notify whoever typed an address in that one day".
CREATE TABLE IF NOT EXISTS alerts.users (
    id         SERIAL PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    email      TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO alerts.users (name, email) VALUES
    ('Analyst 1', 'analyst1@example.com'),
    ('Analyst 2', 'analyst2@example.com'),
    ('Ops Desk',  'ops@example.com')
ON CONFLICT (name) DO NOTHING;

-- A rule's region is a hand-picked set of S2 cells at one level (cell_tokens/cell_level, from
-- clicking cells on the map with "select grid cells" -- see toggleRegionCell() in app.js), on
-- top of the same country/root/event code scope the map itself filters on. cell_tokens is
-- never empty in practice (api_alert_rules_post rejects that) -- a rule with no region would
-- alert on its code/country scope everywhere, which is not what "click cells to pick a region"
-- promises.
CREATE TABLE IF NOT EXISTS alerts.rules (
    id           SERIAL PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES alerts.users(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    countries    TEXT[] NOT NULL DEFAULT '{}',
    root_codes   TEXT[] NOT NULL DEFAULT '{}',
    event_codes  TEXT[] NOT NULL DEFAULT '{}',
    cell_level   INTEGER NOT NULL,
    cell_tokens  TEXT[] NOT NULL,
    active       BOOLEAN NOT NULL DEFAULT true,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Additive: a rule is either 'event' (the original design, above) or 'tier' (watches its cells'
-- day-aggregate severity colour -- see check_tier_rules() -- for a green->yellow/yellow->red
-- worsening, at whatever S2 level it was picked at, same as an event rule). Kept a column on
-- the same table rather than a parallel one: a rule is still one user + one region either way,
-- only what "fires" means differs, and the bell/list/delete paths are shared.
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS alert_type TEXT NOT NULL DEFAULT 'event';

-- Additive: the bounding box of every cell in cell_tokens, as the client already had it in
-- hand from the corners it just drew (toggleRegionCell/loadFullGrid in app.js) -- captured at
-- creation rather than derived server-side, since an S2 token alone doesn't decode back to a
-- lat/lon without walking the same Hilbert-curve transform cell_of() builds it with, which this
-- codebase deliberately doesn't carry the inverse of (see s2.py's docstring: "the subset the
-- map needs and nothing else"). Lets a rule's own region be panned to and highlighted on the
-- map (see api_alert_rules_get / the frontend's rule-click handler) without that decode. NULL
-- for any rule created before this column existed -- clicking one of those just can't show a
-- highlight, which is a strictly better failure than a wrong one.
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS bbox_n REAL;
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS bbox_s REAL;
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS bbox_e REAL;
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS bbox_w REAL;

CREATE TABLE IF NOT EXISTS alerts.log (
    id            SERIAL PRIMARY KEY,
    rule_id       INTEGER REFERENCES alerts.rules(id) ON DELETE SET NULL,
    rule_name     TEXT NOT NULL,
    user_id       INTEGER REFERENCES alerts.users(id) ON DELETE SET NULL,
    globaleventid BIGINT,
    triggered_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    event_date    TIMESTAMPTZ,
    severity      REAL,
    root_code     TEXT,
    event_code    TEXT,
    country       TEXT,
    place         TEXT,
    cell_token    TEXT,
    lat           REAL,
    lon           REAL,
    url           TEXT,
    email_sent    BOOLEAN NOT NULL DEFAULT false,
    email_error   TEXT,
    -- One log row per (rule, event), ever -- notify the first time an event matches a rule,
    -- not again every time "test now" or a poll cycle re-scans the same window. NULL
    -- globaleventid (every tier-rule row) never conflicts with itself here -- Postgres treats
    -- NULLs as distinct for uniqueness, so tier transitions dedup via cell_tier_state instead.
    UNIQUE (rule_id, globaleventid)
);

-- Additive, tier-rule only: which two tiers the transition this row logs was between. NULL for
-- every 'event'-type row.
ALTER TABLE alerts.log ADD COLUMN IF NOT EXISTS tier_from TEXT;
ALTER TABLE alerts.log ADD COLUMN IF NOT EXISTS tier_to   TEXT;

CREATE INDEX IF NOT EXISTS alert_log_triggered_idx ON alerts.log (triggered_at DESC);

-- One row per (tier rule, watched cell): the last severity tier we saw it at, so
-- check_tier_rules() can tell "just became yellow" from "has been yellow for days" and only
-- fire on a genuine worsening.
CREATE TABLE IF NOT EXISTS alerts.cell_tier_state (
    rule_id     INTEGER NOT NULL REFERENCES alerts.rules(id) ON DELETE CASCADE,
    cell_token  TEXT NOT NULL,
    last_tier   TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (rule_id, cell_token)
);

-- Single-row watermark: the poller only fires on data newer than this, never re-scanning
-- history it already checked. See check_all_rules().
CREATE TABLE IF NOT EXISTS alerts.poller_state (
    id                  SMALLINT PRIMARY KEY DEFAULT 1,
    last_checked_bucket TIMESTAMPTZ,
    CHECK (id = 1)
);
INSERT INTO alerts.poller_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
"""


def write_q(sql, params=()):
    """The one write path in this app -- alerts.* only, never filtered_ecv2_prod_metrics.*/filtered.*/
    raw.*. Deliberately a separate function from q(): that connection is opened read_only and
    always will be; this one is autocommit and is never used against anything but alerts.*."""
    with psycopg.connect(DSN, row_factory=dict_row, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else []


def ensure_alerts_schema():
    write_q(ALERTS_SCHEMA_SQL)


def _rule_where(rule):
    """Alert scope: country, root code and event code -- the same three tick lists the map
    itself filters on. Nothing ticked in a given dimension means "any" for that dimension, same
    convention as the map's own filterParams(). The region (cell_tokens/cell_level) is applied
    separately in match_events, since it is a per-row geometry test, not a column comparison."""
    where, params = ["b.is_point_location", "b.lat IS NOT NULL", "b.lon IS NOT NULL"], []
    if rule["countries"]:
        where.append("b.countrycode = ANY(%s)")
        params.append(list(rule["countries"]))
    if rule["root_codes"]:
        where.append("b.eventrootcode = ANY(%s)")
        params.append(list(rule["root_codes"]))
    if rule["event_codes"]:
        where.append("b.eventcode = ANY(%s)")
        params.append(list(rule["event_codes"]))
    return where, params


def match_events(rule, since=None, until=None):
    """Events matching one rule's scope, optionally windowed to (since, until] on hour_bucket --
    the same DATEADDED-derived column the rest of the app filters on (never event_day, D-014) --
    and inside the rule's own hand-picked region: every matching row's own S2 cell at
    rule['cell_level'] (s2.cell_of(), the same call api_map makes for the grid itself) has to
    be one of rule['cell_tokens']. Done in Python, not SQL, for the same reason scan_cell_tiers
    used to: there is no S2-aware index to push this into the query, and the code/country/date
    filter above already keeps the candidate set small (LIMIT 500).

    The event's own canonical source document, v2documentidentifier -- not an arbitrary
    mentionidentifier -- via LATERAL ... LIMIT 1 against filtered.filtered_table (the README's
    documented convention for touching that table: it is mention-grain, so a plain join would
    multiply each event by its mention count). v2documentidentifier is the GKG record
    Event_code_modelling.py matched via the event's own SOURCEURL, confirmed constant across
    every mention row of an event (unlike mentionidentifier, which is just whichever article
    happened to mention it) -- that's what makes it the *appropriate* URL for this event,
    not just *an* URL that happens to reference it."""
    where, params = _rule_where(rule)
    if since is not None:
        where.append("b.hour_bucket > %s")
        params.append(since)
    if until is not None:
        where.append("b.hour_bucket <= %s")
        params.append(until)
    sql = f"""
        SELECT b.globaleventid, b.dateadded_ts, b.countrycode, b.fullname, b.lat, b.lon,
               b.eventrootcode, b.eventcode, ({SEV_EXPR}) AS severity, u.url
          FROM filtered_ecv2_prod_metrics.event_base b
          LEFT JOIN LATERAL (
              SELECT ft.v2documentidentifier AS url
                FROM {FILTERED} ft
               WHERE ft.globaleventid = b.globaleventid AND ft.v2documentidentifier IS NOT NULL
               LIMIT 1
          ) u ON true
         WHERE {' AND '.join(where)}
         ORDER BY b.dateadded_ts DESC
         LIMIT 500
    """
    rows = q(sql, tuple(params))
    tokens, level = set(rule["cell_tokens"]), rule["cell_level"]
    matched = []
    for r in rows:
        token = s2.cell_of(float(r["lat"]), float(r["lon"]), level).token
        if token in tokens:
            r["cell_token"] = token
            matched.append(r)
    return matched


def _smtp_config():
    """ALERT_SMTP_* in Gdelt/.env -- same one-place-credentials-live convention resolve_dsn()
    uses, just a different key prefix so it doesn't collide with PRIMARY_POSTGRES_*. None means
    "not configured yet"; every send function below treats that as a silent no-op, since a
    missing/broken mail server must never take down the poller or the bell notification, which
    always lands regardless of this."""
    env = _read_env_file()
    host = env.get("ALERT_SMTP_HOST")
    if not host:
        return None
    return {
        "host": host,
        "port": int(env.get("ALERT_SMTP_PORT", "587")),
        "user": env.get("ALERT_SMTP_USER", ""),
        "password": env.get("ALERT_SMTP_PASSWORD", ""),
        "from": env.get("ALERT_SMTP_FROM") or env.get("ALERT_SMTP_USER", ""),
    }


def _format_alert_email(log_row):
    """Subject + plaintext body for one alerts.log row -- a tier row (tier_from set) reads as a
    colour change, an event row as a matched event, same as the bell list distinguishes them."""
    if log_row.get("tier_from"):
        subject = (f"[S2 grid] {log_row['rule_name']}: "
                   f"{log_row['tier_from']} -> {log_row['tier_to']}")
    else:
        subject = f"[S2 grid] {log_row['rule_name']}: {log_row.get('event_code') or 'event'}"
    lines = [
        f"Rule: {log_row['rule_name']}",
        f"Place: {log_row.get('place') or '?'} ({log_row.get('country') or '?'})",
        f"S2 cell: {log_row.get('cell_token') or '?'}",
    ]
    if log_row.get("tier_from"):
        lines.append(f"Colour change: {log_row['tier_from']} -> {log_row['tier_to']}")
        lines.append(f"Mean severity today: {log_row.get('severity')}")
    else:
        lines += [
            f"Event code: {log_row.get('event_code') or '?'}",
            f"Severity: {log_row.get('severity')}",
            f"Detected: {log_row.get('event_date')}",
        ]
    if log_row.get("url"):
        lines += ["", f"Source: {log_row['url']}"]
    return subject, "\n".join(lines)


def send_alert_email(rule, log_row):
    """Best-effort SMTP send for one alerts.log row, to the rule's user. Skips silently (no
    log_row mutation) when ALERT_SMTP_HOST isn't set or the user has no email on file -- the
    bell notification already covers those cases regardless."""
    cfg = _smtp_config()
    to = rule.get("user_email")
    if not cfg or not to:
        return
    subject, body = _format_alert_email(log_row)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["from"]
    msg["To"] = to
    msg.set_content(body)
    try:
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=10) as s:
            s.starttls()
            if cfg["user"]:
                s.login(cfg["user"], cfg["password"])
            s.send_message(msg)
        write_q("UPDATE alerts.log SET email_sent = true WHERE id = %s", (log_row["id"],))
    except Exception as exc:
        sys.stderr.write(f"alert email error (log id {log_row['id']}): {exc!r}\n")
        write_q("UPDATE alerts.log SET email_error = %s WHERE id = %s",
                (str(exc)[:500], log_row["id"]))


def fire_rule(rule, since=None, until=None):
    """Matches events for one rule and logs each genuinely NEW (rule, event) pair into
    alerts.log -- the bell picks up every row unconditionally; send_alert_email() on top of that
    is best-effort and never blocks or removes the in-app notification.

    "New" is enforced by alerts.log's UNIQUE (rule_id, globaleventid) via ON CONFLICT DO
    NOTHING + RETURNING: an event already logged for this rule (from an earlier poll tick or an
    earlier "test now" click) is silently skipped here, not re-logged. Without this, repeatedly
    testing the same rule -- which always re-scans the last day of data, not "since the last
    test" -- would duplicate every match on every click.
    """
    matches = match_events(rule, since, until)
    if not matches:
        return 0

    logged = 0
    for m in matches:
        rows = write_q(
            "INSERT INTO alerts.log (rule_id, rule_name, user_id, globaleventid, event_date, "
            "severity, root_code, event_code, country, place, cell_token, lat, lon, url) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (rule_id, globaleventid) DO NOTHING RETURNING *",
            (rule["id"], rule["name"], rule["user_id"], m["globaleventid"], m["dateadded_ts"],
             m["severity"], m["eventrootcode"], m["eventcode"], m["countrycode"], m["fullname"],
             m["cell_token"], m["lat"], m["lon"], m["url"]),
        )
        if rows:
            logged += 1
            send_alert_email(rule, rows[0])
    return logged


def _active_rules():
    """Every active rule, joined to its user's name/email -- send_alert_email() and the bell
    list both need the user's contact info alongside the rule itself."""
    return write_q(
        "SELECT r.*, u.name AS user_name, u.email AS user_email "
        "  FROM alerts.rules r JOIN alerts.users u ON u.id = r.user_id "
        " WHERE r.active"
    )


TIER_RANK = {"green": 0, "yellow": 1, "red": 2}


def _today_cell_tiers(level):
    """(sev_mean, n) per S2 token at `level`, over today's (the most recent data day's) point
    events -- the same window and formula api_map uses to colour a cell, so a tier rule fires
    exactly when the colour a user would see on the map worsens. One pass over a single day of
    event_base, shared by every tier rule/cell a poll tick checks, rather than a query per cell.
    """
    dmax = _data_max()
    day_start = dmax.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    rows = q(f"""SELECT b.lat, b.lon, ({SEV_EXPR}) AS sev
                   FROM filtered_ecv2_prod_metrics.event_base b
                  WHERE b.is_point_location AND b.lat IS NOT NULL AND b.lon IS NOT NULL
                    AND b.hour_bucket >= %s AND b.hour_bucket < %s""",
             (day_start, day_end))
    agg = {}
    for r in rows:
        token = s2.cell_of(float(r["lat"]), float(r["lon"]), level).token
        a = agg.setdefault(token, [0.0, 0])
        a[0] += float(r["sev"])
        a[1] += 1
    return {tok: (s / n, n) for tok, (s, n) in agg.items()}


def check_tier_rules(rule_ids=None):
    """Cell-colour-transition alerts: for each active 'tier' rule (optionally narrowed to
    rule_ids, for api_alert_test), compare each watched cell's current tier against the last
    tier alerts.cell_tier_state has on file for it, and log + email only a genuine worsening
    (green->yellow or yellow->red) -- a cell that stays red, or that improves, is silently
    tracked but never fires. Unconditional on the poller's event watermark (see check_all_rules):
    a day's aggregate can cross a tier boundary from data already seen once more events land, so
    this recomputes fresh every tick rather than looking only at "since last check". This is the
    *only* thing that fires a tier rule -- there is deliberately no manual "test now" for this
    type (see api_alert_test): a transition either happens for real, whenever it happens, hours
    or days after the rule was created, or it doesn't.

    A cell with no prior state row (rule just created, or first tick ever) only seeds the
    baseline -- it must never fire on its own creation just because "unknown" ranks below
    "green" in Python; that is what the `prev is not None` guard is for.

    Rules can watch cells at different S2 levels (whatever zoom the user was picking at, same
    as an event rule) -- _today_cell_tiers is computed once per distinct level actually in use
    among the matched rules, not once per rule, so N rules sharing a level share one pass over
    today's events.
    """
    rules = [r for r in _active_rules() if r["alert_type"] == "tier"
              and (rule_ids is None or r["id"] in rule_ids)]
    if not rules:
        return 0
    tiers_by_level = {lvl: _today_cell_tiers(lvl) for lvl in {r["cell_level"] for r in rules}}
    fired = 0
    for rule in rules:
        tiers = tiers_by_level[rule["cell_level"]]
        state = {s["cell_token"]: s["last_tier"] for s in write_q(
            "SELECT cell_token, last_tier FROM alerts.cell_tier_state WHERE rule_id = %s",
            (rule["id"],))}
        for token in rule["cell_tokens"]:
            sev, n = tiers.get(token, (0.0, 0))
            current = tier(sev)
            prev = state.get(token)
            if prev is not None and TIER_RANK[current] > TIER_RANK[prev]:
                rows = write_q(
                    "INSERT INTO alerts.log (rule_id, rule_name, user_id, severity, place, "
                    "cell_token, tier_from, tier_to) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
                    "RETURNING *",
                    (rule["id"], rule["name"], rule["user_id"], sev,
                     f"S2 cell {token} (level {rule['cell_level']})", token, prev, current))
                fired += 1
                send_alert_email(rule, rows[0])
            if prev != current:
                write_q(
                    "INSERT INTO alerts.cell_tier_state (rule_id, cell_token, last_tier) "
                    "VALUES (%s,%s,%s) ON CONFLICT (rule_id, cell_token) "
                    "DO UPDATE SET last_tier = EXCLUDED.last_tier, updated_at = now()",
                    (rule["id"], token, current))
    return fired


def check_all_rules():
    """The poller's one tick: fire every active 'event' rule against whatever is newer than the
    last check, then re-evaluate every active 'tier' rule regardless (see check_tier_rules).
    First-ever run only sets the watermark -- it does not backfill the entire history as one
    giant alert flood on first startup."""
    state = write_q("SELECT last_checked_bucket FROM alerts.poller_state WHERE id = 1")
    last = state[0]["last_checked_bucket"] if state else None
    dmax = _data_max()
    if last is None:
        write_q("UPDATE alerts.poller_state SET last_checked_bucket = %s WHERE id = 1", (dmax,))
    elif dmax > last:
        for rule in _active_rules():
            if rule["alert_type"] == "event":
                fire_rule(rule, since=last, until=dmax)
        write_q("UPDATE alerts.poller_state SET last_checked_bucket = %s WHERE id = 1", (dmax,))
    check_tier_rules()


def poller_loop(interval=300):
    while True:
        try:
            check_all_rules()
        except Exception as exc:
            sys.stderr.write(f"alert poller error: {exc!r}\n")
        time.sleep(interval)


def api_alert_users(p):
    return {"users": write_q("SELECT id, name, email FROM alerts.users ORDER BY name")}


def api_alert_rules_get(p):
    return {"rules": write_q(
        "SELECT r.*, u.name AS user_name, u.email AS user_email "
        "  FROM alerts.rules r JOIN alerts.users u ON u.id = r.user_id "
        " ORDER BY r.created_at DESC"
    )}


CELL_TOKEN_RE = re.compile(r"[0-9a-f]{1,16}")


def api_alert_rules_post(body):
    """Two rule shapes share this one table (alert_type):

    'event' (default) -- country + root code + event code, narrowed to a hand-picked region: the
    set of grid cells (cell_tokens) the user clicked on the map, all at one S2 level
    (cell_level) -- see toggleRegionCell()/regionTokens in app.js.

    'tier' -- watches the same kind of hand-picked region, at whatever S2 level the user was
    picking at (same as an event rule -- no forced level), for its day-aggregate severity
    colour worsening (green->yellow->red, see check_tier_rules()). Country/root/event codes
    don't apply to a tier rule -- the cell colour it watches is the map's own absolute
    severity, "not relative to the current filter" (README) -- so they're dropped rather than
    stored.

    The client computes `name` itself from whatever's ticked plus the cell count (scopeLabel()
    in app.js) or the region size (tier mode), so there is no separate free-text name to
    validate here.

    `bbox` (optional, {n,s,e,w}) is the union of the corners of every picked cell, as the client
    already had them in hand from drawing the picker -- stored so the rule list's "show on map"
    can pan to and highlight this region later without needing to decode cell_tokens back to
    geometry server-side (see the ALTER TABLE comment above).

    user_id has to name a real row in alerts.users -- until this UI sits inside the
    login-bearing "Mother UI" it is built for, that table is the placeholder source of truth
    for who an alert notifies. send_alert_email() silently no-ops until ALERT_SMTP_HOST is
    configured, so a user with no email on file still gets bell notifications, just no email."""
    user_id = body.get("user_id")
    if not isinstance(user_id, int) or not write_q(
            "SELECT 1 FROM alerts.users WHERE id = %s", (user_id,)):
        return {"error": "choose a valid user"}
    alert_type = body.get("alert_type") if body.get("alert_type") in ("event", "tier") else "event"
    cell_level = body.get("cell_level")
    if not isinstance(cell_level, int) or not (0 <= cell_level <= 30):
        return {"error": "invalid cell level"}
    cell_tokens = [t for t in (body.get("cell_tokens") or [])
                   if isinstance(t, str) and CELL_TOKEN_RE.fullmatch(t)]
    if not cell_tokens:
        return {"error": "select at least one grid cell on the map"}
    name = (body.get("name") or "").strip() or "unnamed rule"
    if alert_type == "tier":
        countries, root_codes, event_codes = [], [], []
    else:
        countries = [c for c in (body.get("countries") or []) if re.fullmatch(r"[A-Z]{1,2}", c)]
        root_codes = [c for c in (body.get("root_codes") or []) if re.fullmatch(r"\d{2}", c)]
        event_codes = [c for c in (body.get("event_codes") or []) if re.fullmatch(r"\d{3,4}", c)]
    bbox = body.get("bbox") or {}
    try:
        bn, bs, be, bw = (float(bbox["n"]), float(bbox["s"]), float(bbox["e"]), float(bbox["w"]))
    except (KeyError, TypeError, ValueError):
        bn = bs = be = bw = None
    rows = write_q(
        "INSERT INTO alerts.rules (user_id, name, countries, root_codes, event_codes, "
        "cell_level, cell_tokens, alert_type, bbox_n, bbox_s, bbox_e, bbox_w) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (user_id, name, countries, root_codes, event_codes, cell_level, cell_tokens, alert_type,
         bn, bs, be, bw),
    )
    return {"rule": rows[0]}


def api_alert_rules_delete(body):
    rule_id = body.get("id")
    if not isinstance(rule_id, int):
        return {"error": "id required"}
    write_q("DELETE FROM alerts.rules WHERE id = %s", (rule_id,))
    return {"ok": True}


def api_alert_log(p):
    limit = min(int((p.get("limit") or ["50"])[0]), 200)
    return {"log": write_q(
        "SELECT l.*, u.name AS user_name FROM alerts.log l "
        "  LEFT JOIN alerts.users u ON u.id = l.user_id "
        " ORDER BY l.triggered_at DESC LIMIT %s",
        (limit,))}


def api_alert_test(body):
    """Fires one 'event' rule immediately, bypassing the poller's watermark -- re-scans the
    last day of data so a newly-created rule can be verified end-to-end (matching, logging,
    the bell, the email attempt) without waiting for genuinely new data to land.

    Deliberately not offered for 'tier' rules: a colour change either happens for real,
    whenever it happens (the next poll tick after it does, could be hours or days out), or it
    doesn't -- check_tier_rules() already runs unconditionally every cycle, so there is nothing
    a manual trigger would add except a confusing false read (a rule's very first check can
    only ever seed its baseline, never demonstrate a transition, since there is by definition
    no prior tier yet to have worsened from)."""
    rules = write_q(
        "SELECT r.*, u.name AS user_name, u.email AS user_email "
        "  FROM alerts.rules r JOIN alerts.users u ON u.id = r.user_id WHERE r.id = %s",
        (body.get("id"),))
    if not rules:
        return {"error": "rule not found"}
    rule = rules[0]
    if rule["alert_type"] == "tier":
        return {"error": "colour-change alerts fire on their own when a real transition "
                          "happens -- there is no manual test for this type"}
    dmax = _data_max()
    n = fire_rule(rule, since=dmax - timedelta(days=1), until=dmax)
    return {"matched": n}


ROUTES = {
    "/api/series": api_series,
    "/api/location": api_location,
    "/api/event": api_event,
    "/api/news": api_news,
    "/api/roots": api_roots,
    "/api/codes": api_codes,
    "/api/countries": api_countries,
    "/api/map": api_map,
    "/api/grid": api_grid,
    "/api/events": api_events,
    "/api/meta": api_meta,
    "/api/alerts/users": api_alert_users,
    "/api/alerts/rules": api_alert_rules_get,
    "/api/alerts/log": api_alert_log,
}

POST_ROUTES = {
    "/api/alerts/rules": api_alert_rules_post,
    "/api/alerts/rules/delete": api_alert_rules_delete,
    "/api/alerts/test": api_alert_test,
}


# --- static asset cache ------------------------------------------------------
# The borders are millions of coordinates of JSON that never change between requests, so both
# halves of serving them are pure waste on every reload: gzipping them again (measured: 4.3 s
# of CPU for the largest file at level 6) and sending them again. Compressed bytes are held in
# process keyed by (path, mtime, size) -- the same key the ETag is built from, so a file edited
# on disk invalidates both at once and there is nothing to flush by hand. Threads share one
# dict; CPython's GIL makes the get/set atomic, and a duplicate compression under a race costs
# one wasted gzip, not a wrong answer, which is not worth a lock.
_STATIC_CACHE = {}
_STATIC_CACHE_MAX_BYTES = 64 * 1024 * 1024


def static_asset(path):
    """(etag, raw_bytes, gzipped_bytes_or_None) for a file on disk. gzipped is None when the
    file is too small to be worth compressing."""
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    hit = _STATIC_CACHE.get(key)
    if hit:
        return hit
    raw = path.read_bytes()
    # Weak: gzip is a transformation of the same entity, so both encodings share one tag.
    etag = 'W/"%x-%x"' % (st.st_mtime_ns, st.st_size)
    zipped = gzip.compress(raw, 6) if len(raw) > 4096 else None
    entry = (etag, raw, zipped)
    if st.st_size <= _STATIC_CACHE_MAX_BYTES:
        _STATIC_CACHE[key] = entry
        # Drop any older generation of this same file -- an edited basemap should not pin its
        # previous version's bytes in memory for the life of the process.
        for k in [k for k in _STATIC_CACHE if k[0] == str(path) and k != key]:
            _STATIC_CACHE.pop(k, None)
    return entry


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, body, ctype, gzippable=False, headers=(), pre_gzipped=None):
        # The state borders are 3.4 MB of JSON and compress about 3.5x. Worth the two lines.
        # pre_gzipped: already-compressed bytes from the static cache, used instead of
        # compressing here when the client accepts gzip.
        accepts_gzip = "gzip" in self.headers.get("Accept-Encoding", "")
        if pre_gzipped is not None and accepts_gzip:
            body, zipped = pre_gzipped, True
        else:
            zipped = gzippable and len(body) > 4096 and accepts_gzip
            if zipped:
                body = gzip.compress(body, 6)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_304(self, etag, headers=()):
        self.send_response(304)
        self.send_header("ETag", etag)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ROUTES:
            try:
                payload = ROUTES[u.path](parse_qs(u.query))
                body = json.dumps(payload, default=str).encode()
                return self._send(200, body, "application/json", gzippable=True)
            except (BrokenPipeError, ConnectionResetError):
                # Normal: the page aborts the in-flight request on every pan and filter change.
                # There is no socket left to send an error to, so say nothing.
                return
            except Exception as exc:  # a broken query must not take the server down
                sys.stderr.write(f"ERROR {u.path}: {exc!r}\n")
                return self._send(500, json.dumps({"error": str(exc)}).encode(),
                                  "application/json")

        rel = "index.html" if u.path == "/" else u.path.lstrip("/")
        path = (STATIC / rel).resolve()
        if not str(path).startswith(str(STATIC)) or not path.is_file():
            return self._send(404, b"not found", "text/plain")
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix == ".geojson":
            ctype = "application/json"

        # Everything under static/ is revalidated rather than blind-cached: no-cache means "ask
        # first", so an edited app.js or basemap is picked up on the next reload with no
        # hard-refresh and no cache-busting query string, while an unchanged one costs a 304
        # with an empty body instead of megabytes. The vendored files carry a real max-age on
        # top of that -- Leaflet and the Natural Earth borders only change when they are
        # rebuilt by hand, and they are the only assets big enough for the round-trip to show.
        etag, raw, zipped = static_asset(path)
        cache = "public, max-age=86400" if rel.startswith("vendor/") else "no-cache"
        extra = [("ETag", etag), ("Cache-Control", cache)]
        if etag in [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]:
            return self._send_304(etag, extra)
        return self._send(200, raw, ctype, headers=extra, pre_gzipped=zipped)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path not in POST_ROUTES:
            return self._send(404, b"not found", "text/plain")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw or b"{}")
            payload = POST_ROUTES[u.path](body)
            out = json.dumps(payload, default=str).encode()
            return self._send(200, out, "application/json")
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            sys.stderr.write(f"ERROR POST {u.path}: {exc!r}\n")
            return self._send(500, json.dumps({"error": str(exc)}).encode(),
                              "application/json")


def main():
    global DSN, NEWS_DSN
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8130)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--dsn", default=None)
    args = ap.parse_args()

    DSN = resolve_dsn(args.dsn)
    # Same server, same credentials, different database -- swap dbname= rather than re-deriving
    # host/port/user/password a second time.
    NEWS_DSN = re.sub(r"dbname=\S*", "dbname=shaktidb_news", DSN)
    load_taxonomy()
    ensure_alerts_schema()
    print(f"taxonomy: {len(ROOT_NAMES)} roots, {len(CODE_NAMES)} codes from {TAXONOMY_JSON.name}")
    print(f"{universe_count():,} mappable events in filtered_ecv2_prod_metrics.event_base")
    print("alerts: schema ready, notifications are bell-only, poller every 300s")
    threading.Thread(target=poller_loop, daemon=True).start()
    threading.Thread(target=warm_series_loop, daemon=True).start()
    print(f"series cache warmer: every {WARM_INTERVAL}s, all {len(SPANS)} spans, unfiltered view")
    print(f"S2 grid UI on http://{args.host}:{args.port}  (Ctrl-C to stop)")
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
