"""S2 grid read endpoints on taxonomy v4.1 (``tmc.*`` in shaktidb_news).

Selected with ``S2_SOURCE=v41`` (see ``main._select_routes``). ``service.py`` stays the thematic path and the
server-side rollback; this module imports only its *pure* helpers (severity cuts, tiering, bbox filters, title
matching) and never touches its cache or its mention resolver. The one read of the ``gdelt`` database is the static CAMEO
reference table (``_cameo_names``: read-only, optional, merged in Python; the two databases cannot be joined in SQL).

Rules this module keeps (each one is asserted in tests/test_s2grid_v41_unit.py):

* Reads ``tmc.*`` only, through ``q_v41``: read-only, statement_timeout 20 s, lock_timeout 3 s, TimeZone = S2_DAY_TZ (IST).
* The ``tmc.m_*`` metric tables are replaced by DROP + RENAME on every build, so a statement touches **one** swapped
  table. Merging across tables happens in Python.
* Its own cache ``cached_v41``, keyed by the build id (``m_build_log.built_at`` of the last swapped build), so a new
  build invalidates everything at once. ``service._cache`` is never touched.
* Nothing runs at import time; the taxonomy JSON is loaded on first use.
"""

from __future__ import annotations

import contextlib
import html
import json
import logging
import re
import smtplib
import struct
import threading
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import psycopg
from psycopg import errors as pg_errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import config, region, s2, service
from .service import (
    GROWING_SHARE, LEVEL_FOR_ZOOM, MAX_POINTS, SPANS, TITLE_EXPR,
    _agg_mode, _agg_thresholds, _bbox_filter, _cell_bbox_filter,
    _goldstein_bounds, _group_tier, _multi, _normalize_title, _span as _legacy_span, _tier_cuts, _titles_match,
    _weighted_bounds, tier,
)

logger = logging.getLogger("backend.s2grid_v41")

SOURCE = "v41"
CLASSIFICATION_METHOD = "taxonomy-v4.1-a0r"
UNAVAILABLE = {"error": "taxonomy data unavailable"}

CACHE_TTL = 120          # seconds, same as the thematic path
BUILD_ID_TTL = 30        # seconds; how often the latest swapped build is re-read
STALE_AFTER_HOURS = 6    # meta.stale: the horizon is older than this
EVENTS_MAX_LIMIT = service.EVENTS_MAX_LIMIT
MAX_LOCATIONS = service.MAX_LOCATIONS
MAX_CELL_LOCATIONS = service.MAX_CELL_LOCATIONS
TITLE_MAX_URLS = 2000
EVENT_ARTICLES_MAX = 20

# --- severity ---------------------------------------------------------------------------

# tmc v1.3 per-event harm weight, 0..1 (m_event_base.w). NULL is treated as 0.
SEV_EXPR_HYBRID = "coalesce(b.w, 0.0)"
SEV_EXPR_BY_MODE = {
    "goldstein": service.SEV_EXPR_GOLDSTEIN,
    "weighted": service.SEV_EXPR,
    "hybrid": SEV_EXPR_HYBRID,
}
DEFAULT_COLOR_MODE = "weighted"
HYBRID_YELLOW_DEFAULT, HYBRID_RED_DEFAULT = 0.12, 0.67   # tmc's own green/yellow/red band edges on w
HYBRID_YELLOW_KEY, HYBRID_RED_KEY = "hybrid_yellow", "hybrid_red"

# One row per EVENT (tmc.m_event_base). Location comes from this table only: each event is mapped at its OWN GDELT action
# place (loc_key, fullname, lat, lon) and nowhere else; its severity, label and time are its own. tmc.m_event_map (an article
# placed at every place of every event, with one representative event's columns) is deliberately not read: it paired
# an event with another event's place. Counts are distinct ARTICLES; where a query needs one row per article per place it
# takes the article's most severe event at that place (ARTICLE_PLACE_ORDER).
MAP_TABLE = "tmc.m_event_base"
ARTICLE_PLACE_ORDER = "b.primary_doc, b.loc_key, b.w DESC NULLS LAST, b.n_mentions DESC NULLS LAST, b.globaleventid"
# One row per article for lists and series: its most severe event in scope.
ARTICLE_ORDER = "b.primary_doc, b.w DESC NULLS LAST, b.n_mentions DESC NULLS LAST, b.globaleventid"

# Source (publisher) filter. An article's source is the host of its GDELT source URL (m_event_base.primary_doc is GDELT's
# own sourceurl for 97% of events): lower-cased, without www/www2/m/amp/mobile and without a :port. Subdomains stay separate
# (economictimes.indiatimes.com is not timesofindia.indiatimes.com). No column is stored: the expression is evaluated on the
# rows the date window already selects.
SOURCE_EXPR = ("split_part(regexp_replace(lower(split_part(split_part(b.primary_doc, '://', 2), '/', 1)), "
               "'^(www\\d*|m|amp|mobile)\\.', ''), ':', 1)")
SOURCE_SHAPE = r"[a-z0-9][a-z0-9.\-]{0,98}"
MAX_SOURCES = 400            # hosts a request may carry
MAX_SOURCE_LIST = 8000       # hosts /api/sources returns (all loaded history is about 5,300)

KNOWN_LIMITS = [
    "Each event is mapped once, at its own GDELT action place (the place name and coordinates of tmc.m_event_base). "
    "An article whose events happened at different places appears at each of them with that event's own severity and "
    "category; counts are distinct articles. GDELT's place for an event can itself be wrong.",
    "Source = the host of GDELT's source URL for the event's article (www, m, amp and ports removed); syndicated copies "
    "appear under the site that republished them. The source filter uses the event's primary article only.",
    "Coverage is only events linked to classified articles, about half the old event volume, "
    "and most event labels rest on one article.",
    "Label quality hides events from the current view only (nothing is deleted or relabelled). Location and "
    "cell scores (harm score, phase, top categories) are precomputed by the pipeline over all events and "
    "do not follow this filter.",
    "Data is the already-processed history plus hourly live updates; nothing is reclassified retroactively. A newly "
    "ingested article appears after the next successful hourly cycle (see /api/s2/pipeline).",
    "The out-of-scope (D00) filter is weak, so some irrelevant articles carry a category.",
    "Severity inputs are raw GDELT values; tmc v1.3 and the S2 formula give different tiers by design, "
    "and harm_score saturates on short windows (prefer harm_k_score).",
]


def _color_mode(p):
    v = (p.get("color_mode") or [""])[0].strip().lower()
    return v if v in SEV_EXPR_BY_MODE else DEFAULT_COLOR_MODE


def _hybrid_bound(raw, default):
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return default
    return v if 0.0 <= v <= 1.0 else default


def _hybrid_bounds(p):
    """?hybrid_yellow=/?hybrid_red= in [0,1]. Inverted or equal input falls back to the defaults wholesale
    (same convention as service._weighted_bounds)."""
    yellow = _hybrid_bound((p.get(HYBRID_YELLOW_KEY) or [None])[0], HYBRID_YELLOW_DEFAULT)
    red = _hybrid_bound((p.get(HYBRID_RED_KEY) or [None])[0], HYBRID_RED_DEFAULT)
    if yellow >= red:
        return HYBRID_YELLOW_DEFAULT, HYBRID_RED_DEFAULT
    return yellow, red


def _cuts(mode, p):
    """(t_yellow, t_red) in risk space for the active colour mode."""
    if mode == "hybrid":
        return _hybrid_bounds(p)
    return _tier_cuts(mode, p=p)


# --- database ---------------------------------------------------------------------------

_DSN = None


def _dsn():
    global _DSN
    if _DSN is None:
        _DSN = config.s2_news_dsn()
    return _DSN


class TaxonomyUnavailable(Exception):
    """A tmc relation is missing (build never ran, or a swap is mid-flight on a very old schema)."""


def q_v41(sql, params=(), *, repeatable_read=False):
    """One read-only statement against shaktidb_news. A missing relation raises TaxonomyUnavailable; a lock held
    by a swap is retried once (lock_timeout is 3 s, a swap transaction is far shorter)."""
    last = None
    for attempt in range(2):
        try:
            with psycopg.connect(_dsn(), row_factory=dict_row,
                                 options=f"-c statement_timeout=20000 -c lock_timeout=3000 -c TimeZone={config.s2_day_tz()}") as conn:
                conn.read_only = True
                if repeatable_read:
                    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    return cur.fetchall()
        except pg_errors.UndefinedTable as exc:
            raise TaxonomyUnavailable(str(exc)) from exc
        except pg_errors.LockNotAvailable as exc:
            last = exc
            time.sleep(0.5)
    raise last


def _guarded(fn):
    """Handlers return {"error": ...} instead of a 500 when the taxonomy tables are not there."""
    def wrapper(p):
        try:
            return fn(p)
        except TaxonomyUnavailable:
            return dict(UNAVAILABLE)
        except pg_errors.LockNotAvailable:
            return {"error": "taxonomy data is being refreshed, retry in a moment"}
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


# --- cache ------------------------------------------------------------------------------

_cache = {}
_cache_lock = threading.Lock()
_build_state = {"at": 0.0, "info": None}


def _build_info(force=False):
    """The latest *swapped* build: {build_id, built_at, horizon, window_start, days}. Cached BUILD_ID_TTL seconds."""
    now = time.time()
    with _cache_lock:
        if not force and _build_state["info"] is not None and now - _build_state["at"] < BUILD_ID_TTL:
            return _build_state["info"]
    rows = q_v41("SELECT built_at, horizon, window_start, days, stages FROM tmc.m_build_log "
                 "WHERE stages LIKE %s ORDER BY built_at DESC LIMIT 1", ("%swap%",))
    if not rows:
        raise TaxonomyUnavailable("no swapped build in tmc.m_build_log")
    r = rows[0]
    info = {"build_id": r["built_at"].isoformat(), "built_at": r["built_at"], "horizon": r["horizon"],
            "window_start": r["window_start"], "days": r["days"]}
    with _cache_lock:
        _build_state["info"], _build_state["at"] = info, now
    return info


def _params_key(p):
    return tuple(sorted((k, tuple(v)) for k, v in p.items() if k != "_"))


def cached_v41(endpoint, p, fn):
    key = (_build_info()["build_id"], endpoint, _params_key(p))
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


def _scalar_cached(name, fn):
    """A per-build constant (table bounds, counts): re-read only when a new build lands."""
    key = (_build_info()["build_id"], "const", name)
    with _cache_lock:
        hit = _cache.get(key)
        if hit:
            return hit[1]
    val = fn()
    with _cache_lock:
        _cache[key] = (time.time(), val)
    return val


def _bounds():
    """(min, max, n_mapped_articles) of the map table, per build."""
    def read():
        r = q_v41("SELECT min(hour_bucket) AS t0, max(hour_bucket) AS t1, "
                  "       count(DISTINCT primary_doc) FILTER (WHERE is_point_location) AS n "
                  f"  FROM {MAP_TABLE}")[0]
        return r["t0"], r["t1"], r["n"]
    return _scalar_cached("bounds", read)


def _data_max():
    return _bounds()[1]


# --- taxonomy tree ----------------------------------------------------------------------

DATA_PATH = Path(__file__).resolve().parent / "data" / "taxonomy_v41_nodes.json"
TAXA_RE = re.compile(r"^D0[1-9](\.T\d{2}(\.C\d{2})?)?$")
_tree_cache = None


def _tree():
    """{'version', 'nodes': {code: {name, tier, parent}}, 'children': {code: [codes]}, 'domains': [codes]}.
    D00 is not in the file. Loaded once, on first use."""
    global _tree_cache
    if _tree_cache is None:
        doc = json.loads(DATA_PATH.read_text())
        nodes = doc["nodes"]
        children = {c: [] for c in nodes}
        domains = []
        for code in sorted(nodes):
            parent = nodes[code].get("parent")
            if parent:
                children[parent].append(code)
            else:
                domains.append(code)
        _tree_cache = {"version": doc.get("taxonomy_version"), "nodes": nodes, "children": children,
                       "domains": domains}
    return _tree_cache


def _categories_under(code):
    t = _tree()
    node = t["nodes"][code]
    if node["tier"] == "category":
        return [code]
    out = []
    for ch in t["children"][code]:
        out += _categories_under(ch)
    return out


def _name(code):
    n = _tree()["nodes"].get(code)
    return n["name"] if n else (code or "")


def _path_names(code):
    nodes = _tree()["nodes"]
    names, cur = [], code
    while cur and cur in nodes:
        names.append(nodes[cur]["name"])
        cur = nodes[cur].get("parent")
    return " > ".join(reversed(names))


def parse_taxa(p):
    """?taxa=<code> (repeatable, comma lists accepted) -> (category_codes, ignored, given).

    Shape-validated first, then looked up in the tree; domains and topics expand to their categories. Sub-topics,
    D00 and anything unknown are dropped and reported in ``ignored``. ``given`` is true when the caller sent any
    non-empty value, so an all-invalid list can be turned into a match-nothing filter by the caller."""
    raw = ",".join(p.get("taxa") or [])
    tokens = [t.strip() for t in raw.split(",") if t.strip()]
    nodes = _tree()["nodes"]
    cats, ignored = [], []
    for tok in tokens[:400]:
        if TAXA_RE.match(tok) and tok in nodes:
            for c in _categories_under(tok):
                if c not in cats:
                    cats.append(c)
        elif tok not in ignored:
            ignored.append(tok)
    return cats, ignored, bool(tokens)


# --- filters ----------------------------------------------------------------------------

MAX_RANGE_DAYS = 92      # the longest From-To range one request may cover (the old "3 mo" span)
_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _range(p):
    """date_from= / date_to= (YYYY-MM-DD, S2 days) -> (first_day, last_day) as ``date`` objects, or None when neither is
    a valid day. One missing end means a single day; a reversed pair is swapped; a range longer than MAX_RANGE_DAYS is
    cut to the newest MAX_RANGE_DAYS days ending on ``date_to``. Takes precedence over ``all``, ``span`` and ``date``."""
    def day(key):
        raw = (p.get(key) or [""])[0].strip()
        if not _DAY_RE.fullmatch(raw):
            return None
        try:
            return datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            return None

    lo, hi = day("date_from"), day("date_to")
    if lo is None and hi is None:
        return None
    lo, hi = lo or hi, hi or lo
    if lo > hi:
        lo, hi = hi, lo
    if (hi - lo).days + 1 > MAX_RANGE_DAYS:
        lo = hi - timedelta(days=MAX_RANGE_DAYS - 1)
    return lo, hi


def _range_bucket(days):
    """(bucket interval, bucket hours) for a window of ``days`` days -- the same steps the span buttons used."""
    for max_days, bucket, hours in ((7, "1 hour", 1), (21, "3 hours", 3), (30, "6 hours", 6), (60, "12 hours", 12)):
        if days <= max_days:
            return bucket, hours
    return "1 day", 24


def _date_filter(p):
    """date_from/date_to -> that range of days; date=YYYY-MM-DD -> that day; all=1 -> everything loaded;
    span=<key> -> that many days back from date (or the latest data day). Same semantics as service._date_filter,
    anchored on this table's own max(hour_bucket); a From-To range wins over all of them."""
    rng = _range(p)
    if rng:
        return (["b.hour_bucket >= %s::date", "b.hour_bucket < %s::date + 1"], [rng[0].isoformat(), rng[1].isoformat()])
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


# --- label quality ---------------------------------------------------------------------
# ?quality= is a view filter over m_event_base's own columns: events below the bar are hidden from the current
# view, never altered or deleted. Absent / unknown values (including the retired 'strict') mean the default. "corroborated" is opt-in only.
QUALITY_MODES = ("default", "corroborated", "off")
QUALITY_DEFAULT = "default"
QUALITY_AGREEMENT = {"default": 0.8}
QUALITY_RULES = {
    "default": "label_confidence >= 0.8 (no minimum article count)",
    "corroborated": "n_articles >= 2 OR n_sources >= 3",
    "off": "no quality filter",
}


def quality_mode(p):
    v = (p.get("quality") or [""])[0].strip().lower()
    return v if v in QUALITY_MODES else QUALITY_DEFAULT


def quality_filter(p):
    """-> (sql_fragment | None, params). None means every event passes ('off'). The agreement bar is cast to
    real so the comparison is exact against the stored real column (0.8 stays 0.8, not 0.800000012 > 0.8)."""
    mode = quality_mode(p)
    if mode in QUALITY_AGREEMENT:
        return "b.label_confidence >= %s::real", [QUALITY_AGREEMENT[mode]]
    if mode == "corroborated":
        return "(b.n_articles >= 2 OR b.n_sources >= 3)", []
    return None, []


def _norm_host(v):
    """One host as SOURCE_EXPR normalises the stored URL, so a raw "www.thehindu.com:443" still matches."""
    return re.sub(r"^(www\d*|m|amp|mobile)\.", "", str(v).lower().strip()).split(":")[0]


def source_selection(p):
    """(hosts, mode) of the source filter. Hosts are lower-cased and shape-checked (anything else is dropped, never
    escaped); mode is "out" only when source_mode=out, otherwise "in"."""
    hosts = []
    for v in ",".join(p.get("sources") or []).lower().split(","):
        v = _norm_host(v)
        if v and re.fullmatch(SOURCE_SHAPE, v) and v not in hosts:
            hosts.append(v)
    mode = ((p.get("source_mode") or [""])[0]).strip().lower()
    return hosts[:MAX_SOURCES], ("out" if mode == "out" else "in")


def _source_filter(p):
    """sources= / source_mode= -> (where, params): only these hosts, or everything except them. No valid host = no filter."""
    hosts, mode = source_selection(p)
    if not hosts:
        return [], []
    frag = f"{SOURCE_EXPR} = ANY(%s)"
    return ([frag] if mode == "in" else [f"NOT ({frag})"]), [hosts]


def _filter(p, window=None, quality=True):
    """taxa= / countries= / sources= / quality= / time -> (where, params). A taxa list with nothing valid in it matches
    nothing. ``quality=False`` leaves the label-quality bar out (the tree counts hidden events separately)."""
    where, params = [], []
    if quality:
        qf, qp = quality_filter(p)
        if qf:
            where.append(qf)
            params += qp
    cats, _ignored, given = parse_taxa(p)
    if given:
        if cats:
            where.append("b.category_id = ANY(%s)")
            params.append(cats)
        else:
            where.append("false")
    countries = _multi(p, "countries", r"[A-Z]{1,2}")
    if countries:
        where.append("b.countrycode = ANY(%s)")
        params.append(countries)
    sw, sp = _source_filter(p)
    where += sw
    params += sp
    if window is not None:
        where += ["b.hour_bucket >= %s", "b.hour_bucket < %s"]
        params += [window[0], window[1]]
    else:
        dw, dp = _date_filter(p)
        where += dw
        params += dp
    return where, params


def _cell_locations(p):
    """(lats, lons) of exactly the locations inside one clicked S2 cell, under the active filters."""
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
    params = list(bp)
    cw, cp = _filter(p)
    where += cw
    params += cp
    rows = q_v41(f"SELECT DISTINCT b.lat, b.lon FROM {MAP_TABLE} b "
                 f"WHERE {' AND '.join(where)} LIMIT {MAX_CELL_LOCATIONS}", tuple(params))
    matched = [(float(r["lat"]), float(r["lon"])) for r in rows
               if s2.cell_of(float(r["lat"]), float(r["lon"]), level).token == token]
    return [la for la, _ in matched], [lo for _, lo in matched]


def _location_or_cell_filter(p):
    try:
        lat, lon = float(p["lat"][0]), float(p["lon"][0])
        return ["b.lat = %s::real", "b.lon = %s::real"], [lat, lon], "location"
    except (KeyError, ValueError):
        pass
    lats, lons = _cell_locations(p)
    if lats is None:
        return [], [], "world"
    if not lats:
        return ["false"], [], "cell"
    where = ["EXISTS (SELECT 1 FROM unnest(%s::real[], %s::real[]) AS t(lat, lon) "
             "         WHERE t.lat = b.lat AND t.lon = b.lon)"]
    return where, [lats, lons], "cell"


# --- shared SQL pieces -------------------------------------------------------------------

# The key one event collapses onto when counting distinct URLs: its primary document, or (no document) the
# place+category fallback, the analogue of service._url_key's (place, description) fallback.
URL_KEY = "coalesce(b.primary_doc, coalesce(b.fullname, '') || '␟' || b.category_id)"
# 64-bit hash of the key, so a location's distinct-URL set travels as a bigint[] rather than as strings.
URL_KEY_HASH = f"(('x' || substr(md5({URL_KEY}), 1, 16))::bit(64)::bigint)"


def _class_fields(row):
    code = row.get("category_id")
    row["class_code"] = code
    row["class_name"] = _name(code)
    row["class_path"] = _path_names(code)
    row["description"] = row["class_name"]


def _taxa_ignored(p):
    return parse_taxa(p)[1]


# --- endpoints --------------------------------------------------------------------------

@_guarded
def api_roots(_p):
    return {"error": "roots are not available in taxonomy v4.1 mode; use /api/s2/taxa"}


@_guarded
def api_codes(_p):
    return {"error": "codes are not available in taxonomy v4.1 mode; use /api/s2/taxa"}


@_guarded
def api_meta(p):
    mode = _color_mode(p)
    t_yellow, t_red = _cuts(mode, p)
    g_red, g_green = _goldstein_bounds(p)
    w_yellow, w_red = _weighted_bounds(p)
    h_yellow, h_red = _hybrid_bounds(p)
    agg_mode = _agg_mode(p)
    critical_min, elevated_min = _agg_thresholds(p)

    def build():
        info = _build_info()
        t0, t1, n = _bounds()
        horizon = info["horizon"]
        stale = bool(horizon) and (datetime.now(timezone.utc) - horizon) > timedelta(hours=STALE_AFTER_HOURS)
        return {
            "source": SOURCE,
            "taxonomy_version": _tree()["version"],
            "t0": t0.isoformat() if t0 else None,
            "t1": t1.isoformat() if t1 else None,
            "date_min": t0.date().isoformat() if t0 else None,
            "date_max": t1.date().isoformat() if t1 else None,
            "n_events": n,
            "built_at": info["built_at"].isoformat(),
            "window_start": info["window_start"].isoformat() if info["window_start"] else None,
            "horizon": horizon.isoformat() if horizon else None,
            "stale": stale,
            "alerts_v41": config.alerts_v41_enabled(),
            "known_limits": KNOWN_LIMITS,
            "quality_modes": list(QUALITY_MODES),
            "quality_default": QUALITY_DEFAULT,
            "quality_rules": QUALITY_RULES,
            "tiers": {"yellow": t_yellow, "red": t_red},
            "color_mode": mode,
            "goldstein_bounds": {"red": g_red, "green": g_green},
            "goldstein_defaults": {"red": service.GOLDSTEIN_RED_DEFAULT, "green": service.GOLDSTEIN_GREEN_DEFAULT},
            "weighted_bounds": {"yellow": w_yellow, "red": w_red},
            "weighted_defaults": {"yellow": service.WEIGHTED_YELLOW_DEFAULT, "red": service.WEIGHTED_RED_DEFAULT},
            "hybrid_bounds": {"yellow": h_yellow, "red": h_red},
            "hybrid_defaults": {"yellow": HYBRID_YELLOW_DEFAULT, "red": HYBRID_RED_DEFAULT},
            "agg_mode": agg_mode,
            "agg_thresholds": {"critical_min": critical_min, "elevated_min": elevated_min},
            "agg_defaults": {"critical_min": service.AGG_CRITICAL_MIN_DEFAULT,
                             "elevated_min": service.AGG_ELEVATED_MIN_DEFAULT},
        }
    return cached_v41("meta", p, build)


@_guarded
def api_taxa(p):
    """The taxonomy tree with per-node event counts for the selected date + countries (taxa itself is ignored:
    the tree must show what *could* be ticked)."""
    q_params = {k: v for k, v in p.items() if k != "taxa"}

    def build():
        where, params = ["b.is_point_location"], []
        cw, cp = _filter(q_params, quality=False)
        where += cw
        params += cp
        # n_all = every event in the date + countries scope; n = the ones that pass the quality bar.
        qf, qp = quality_filter(q_params)
        rows = q_v41(f"SELECT b.category_id AS code, count(DISTINCT b.primary_doc) AS n_all, "
                     f"count(DISTINCT b.primary_doc) FILTER (WHERE {qf or 'true'}) AS n "
                     f"FROM {MAP_TABLE} b WHERE {' AND '.join(where)} GROUP BY 1", tuple(qp + params))
        by_cat = {r["code"]: (int(r["n"]), int(r["n_all"])) for r in rows}
        t = _tree()
        domains, total, total_all = [], 0, 0
        for d in t["domains"]:
            topics, d_n, d_all = [], 0, 0
            for tp in t["children"][d]:
                cats = []
                for c in t["children"][tp]:
                    n, n_all = by_cat.get(c, (0, 0))
                    cats.append({"code": c, "name": _name(c), "n_events": n, "n_hidden": n_all - n})
                tp_n = sum(c["n_events"] for c in cats)
                tp_h = sum(c["n_hidden"] for c in cats)
                topics.append({"code": tp, "name": _name(tp), "n_events": tp_n, "n_hidden": tp_h, "categories": cats})
                d_n += tp_n
                d_all += tp_n + tp_h
            domains.append({"code": d, "name": _name(d), "n_events": d_n, "n_hidden": d_all - d_n, "topics": topics})
            total += d_n
            total_all += d_all
        return {"source": SOURCE, "taxonomy_version": t["version"], "n_events": total,
                "n_eligible": total_all, "n_hidden": total_all - total,
                "quality": quality_mode(q_params), "quality_rule": QUALITY_RULES[quality_mode(q_params)],
                "domains": domains}
    return cached_v41("taxa", q_params, build)


@_guarded
def _country_list_mode(p):
    """?country_list= -> "all" (every country, with counts), "names" (every country, names only) or "events" (default)."""
    v = ((p.get("country_list") or [""])[0]).strip().lower()
    return v if v in ("all", "names") else "events"


def _country_list_all(p):
    """?country_list=all -> the Country picker lists EVERY known country, not only those with mappable articles."""
    return _country_list_mode(p) == "all"


def api_countries(p):
    """The Country picker. Default: countries with at least one article on a point place in scope (what the map can draw).
    country_list=all: every country in tmc.m_geo_metrics (all countries GDELT placed an event in), with n_events = mappable
    articles in scope (0 when none) and n_unmapped = articles in scope whose place for that country is country level only
    (GDELT gave the country but no city/atoll), which the map never draws. Same scope as the map: date, quality, sources.
    country_list=names: every country, code and name only. No date, quality or source scope and no event scan: it is the list
    an alert rule is built from, where a country must be pickable on any day (a rule watches future events)."""
    if _country_list_mode(p) == "names":
        names = {r["geo_key"]: r["name"] for r in q_v41(
            "SELECT geo_key, name FROM tmc.m_geo_metrics WHERE grain = 'country' AND geo_key <> ''")}
        out = [{"code": c, "description": n or c} for c, n in names.items()]
        out.sort(key=lambda r: (str(r["description"]).lower(), r["code"]))
        return {"countries": out, "list": "names"}
    if _country_list_all(p):
        where, params = ["b.countrycode <> ''"], []
    else:
        where, params = ["b.is_point_location", "b.countrycode <> ''"], []
    qf, qp = quality_filter(p)
    if qf:
        where.append(qf)
        params += qp
    sw, sp = _source_filter(p)
    where += sw
    params += sp
    dw, dp = _date_filter(p)
    where += dw
    params += dp
    show_all = _country_list_all(p)
    rows = q_v41(f"SELECT b.countrycode AS code, "
                 f"count(DISTINCT b.primary_doc) FILTER (WHERE b.is_point_location) AS n_events, "
                 f"count(DISTINCT b.primary_doc) FILTER (WHERE NOT b.is_point_location) AS n_unmapped "
                 f"FROM {MAP_TABLE} b WHERE {' AND '.join(where)} GROUP BY 1", tuple(params))
    names = {r["geo_key"]: r["name"] for r in q_v41(
        "SELECT geo_key, name FROM tmc.m_geo_metrics WHERE grain = 'country'")}
    seen = {}
    for r in rows:
        seen[r["code"]] = {"code": r["code"], "description": names.get(r["code"]) or r["code"],
                           "n_events": int(r["n_events"] or 0)}
        if show_all:
            seen[r["code"]]["n_unmapped"] = int(r["n_unmapped"] or 0)
    if show_all:
        for code, name in names.items():          # countries with nothing in scope are still listed (0)
            seen.setdefault(code, {"code": code, "description": name or code, "n_events": 0, "n_unmapped": 0})
    out = [c for c in seen.values() if show_all or c["n_events"] > 0]
    out.sort(key=lambda r: (str(r["description"]).lower(), r["code"]))
    return {"countries": out, **({"list": "all"} if show_all else {})}


def api_sources(p):
    """The Source picker: the hosts of the articles in scope with distinct-article counts, most articles first. Scope is
    the selected day (or all dates), countries, taxa and quality, i.e. what the map would show; the source filter itself is
    not applied, so the list does not shrink to what is already ticked."""
    q_params = {k: v for k, v in p.items() if k not in ("sources", "source_mode")}

    def build():
        where, params = ["b.is_point_location", "b.primary_doc <> ''", f"{SOURCE_EXPR} <> ''"], []
        fw, fp = _filter(q_params)
        where += fw
        params += fp
        rows = q_v41(f"SELECT {SOURCE_EXPR} AS code, count(DISTINCT b.primary_doc) AS n_events FROM {MAP_TABLE} b "
                     f"WHERE {' AND '.join(where)} GROUP BY 1 ORDER BY n_events DESC, code LIMIT {MAX_SOURCE_LIST + 1}",
                     tuple(params))
        truncated = len(rows) > MAX_SOURCE_LIST
        out = [{"code": r["code"], "description": r["code"], "n_events": int(r["n_events"])}
               for r in rows[:MAX_SOURCE_LIST]]
        return {"sources": out, "n_sources": len(out), "truncated": truncated}
    return cached_v41("sources", q_params, build)


def _locations(p):
    """One row per distinct coordinate in the viewport (see service._locations). The distinct-URL set per
    location is computed in SQL as hashed bigints, so there is no second resolver pass."""
    mode = _color_mode(p)
    sev_expr = SEV_EXPR_BY_MODE[mode]
    t_yellow, t_red = _cuts(mode, p)
    where = ["b.is_point_location", "b.lat IS NOT NULL", "b.lon IS NOT NULL"]
    params = []
    for frag, prm in (_filter(p), _bbox_filter(p)):
        where += frag
        params += prm
    sql = f"""
        WITH raw_ev AS (
            SELECT DISTINCT ON (b.primary_doc, b.loc_key)
            b.lat, b.lon, b.globaleventid, b.dateadded_ts, b.hour_bucket,
            b.n_mentions, b.tone_mean, b.fullname,
            {sev_expr} AS sev,
            b.cas_kill, b.cas_wound, b.cas_arrest, b.cas_affect,
            b.decay_state,
            {URL_KEY_HASH} AS url_hash
            FROM {MAP_TABLE} b
           WHERE {' AND '.join(where)}
           ORDER BY {ARTICLE_PLACE_ORDER}
        )
        SELECT r.lat, r.lon,
               count(*)                                           AS n_events,
               avg(r.sev)                                         AS sev_mean,
               max(r.sev)                                         AS sev_max,
               sum(r.n_mentions)                                  AS n_mentions,
               avg(r.tone_mean)                                    AS tone_mean,
               count(*) FILTER (WHERE r.decay_state = 'growing')  AS n_growing,
               count(*) FILTER (WHERE r.decay_state IS NOT NULL)  AS n_fitted,
               max(r.dateadded_ts)                                AS last_seen,
               max(r.fullname)                                    AS place,
               count(*) FILTER (WHERE r.sev >= {t_red})                          AS critical_count,
               count(*) FILTER (WHERE r.sev >= {t_yellow}
                                  AND r.sev < {t_red})                           AS elevated_count,
               bool_or(r.cas_kill IS NOT NULL OR r.cas_wound IS NOT NULL
                       OR r.cas_arrest IS NOT NULL OR r.cas_affect IS NOT NULL)   AS casualty_flag,
               array_agg(r.url_hash)                              AS url_hashes
          FROM raw_ev r
         GROUP BY r.lat, r.lon
         ORDER BY count(*) DESC
         LIMIT {MAX_LOCATIONS}
    """
    rows = q_v41(sql, tuple(params))
    for r in rows:
        keys = set(r.pop("url_hashes", None) or [])
        r["n_raw"] = r["n_events"]
        r["url_keys"] = keys
        r["n_events"] = len(keys)
    return rows


_CELL_CACHE = {}


def _cell(lat, lon, level):
    """s2.cell_of memoised per (coordinate, level): a world view folds ~36k locations, and the same places come back on
    every request (the response cache is keyed by the filters, this one is not)."""
    key = (lat, lon, level)
    c = _CELL_CACHE.get(key)
    if c is None:
        if len(_CELL_CACHE) > 600_000:
            _CELL_CACHE.clear()
        c = _CELL_CACHE[key] = s2.cell_of(lat, lon, level)
    return c


def fold_map(rows, p, level):
    """Locations -> {cells, points} exactly as service.api_map folds them (same tiering, same distinct-URL union
    per cell, same MAX_POINTS cut). Kept separate from the SQL so a test can feed both implementations the same
    rows."""
    strict = config.tier_strict_enabled()
    agg_mode = _agg_mode(p)
    mode = _color_mode(p)
    t_yellow, t_red = _cuts(mode, p)
    critical_min, elevated_min = _agg_thresholds(p)

    cells, points = {}, []
    for r in rows:
        lat, lon = float(r["lat"]), float(r["lon"])
        n = r["n_events"]
        url_keys = r.get("url_keys")
        sev = float(r["sev_mean"] or 0)
        critical, elevated = r["critical_count"] or 0, r["elevated_count"] or 0
        casualty = bool(r["casualty_flag"])
        fitted, growing = r["n_fitted"] or 0, r["n_growing"] or 0
        is_growing = fitted > 0 and growing / fitted >= GROWING_SHARE
        points.append({
            "lat": lat, "lon": lon, "n": n,
            "sev": round(sev, 3), "sev_max": round(float(r["sev_max"] or 0), 3),
            "tier": _group_tier(agg_mode, sev, t_yellow, t_red, critical, elevated,
                                casualty, strict, critical_min, elevated_min),
            "critical_count": critical, "elevated_count": elevated,
            "casualty_flag": casualty,
            "growing": is_growing,
            "growth": round(growing / fitted, 2) if fitted else None,
            "mentions": r["n_mentions"], "tone": round(float(r["tone_mean"] or 0), 2),
            "place": r["place"] or "(unnamed)",
            "last": r["last_seen"].isoformat() if r["last_seen"] else None,
        })
        cell = _cell(lat, lon, level)
        c = cells.get(cell.token)
        if c is None:
            c = cells[cell.token] = {
                "token": cell.token, "poly": [[round(a, 5), round(b, 5)] for a, b in cell.corners()],
                "n": 0, "url_keys": set() if url_keys is not None else None,
                "sev_sum": 0.0, "sev_n": 0, "sev_max": 0.0, "n_growing": 0, "n_fitted": 0, "n_loc": 0,
                "critical_count": 0, "elevated_count": 0, "casualty_flag": False,
            }
        if url_keys is not None and c["url_keys"] is not None:
            c["url_keys"] |= url_keys
        else:
            c["n"] += n
        raw = r.get("n_raw", n)
        c["sev_sum"] += sev * raw
        c["sev_n"] += raw
        c["sev_max"] = max(c["sev_max"], float(r["sev_max"] or 0))
        c["critical_count"] += critical
        c["elevated_count"] += elevated
        c["casualty_flag"] = c["casualty_flag"] or casualty
        c["n_growing"] += growing
        c["n_fitted"] += fitted
        c["n_loc"] += 1

    out_cells = []
    for c in cells.values():
        if c["url_keys"] is not None:
            c["n"] = len(c["url_keys"])
        sev = c["sev_sum"] / c["sev_n"] if c["sev_n"] else 0.0
        grow = c["n_growing"] / c["n_fitted"] if c["n_fitted"] else 0.0
        out_cells.append({
            "token": c["token"], "poly": c["poly"], "n": c["n"], "n_loc": c["n_loc"],
            "sev": round(sev, 3), "sev_max": round(c["sev_max"], 3),
            "tier": _group_tier(agg_mode, sev, t_yellow, t_red, c["critical_count"],
                                c["elevated_count"], c["casualty_flag"], strict,
                                critical_min, elevated_min),
            "critical_count": c["critical_count"], "elevated_count": c["elevated_count"],
            "casualty_flag": c["casualty_flag"],
            "growth": round(grow, 2),
            "growing": c["n_fitted"] > 0 and grow >= GROWING_SHARE,
        })
    points.sort(key=lambda d: (d["sev"] * 3 + 1) * d["n"], reverse=True)
    return out_cells, points


@_guarded
def api_map(p):
    try:
        zoom = int(float((p.get("zoom") or ["2"])[0]))
    except ValueError:
        zoom = 2
    level = LEVEL_FOR_ZOOM.get(max(0, min(15, zoom)), 13)

    def build():
        t0 = time.time()
        rows = _locations(p)
        out_cells, points = fold_map(rows, p, level)
        distinct_articles = set().union(*(r["url_keys"] for r in rows)) if rows else set()
        out = {
            "level": level, "zoom": zoom,
            "cell_km": round(s2.cell_edge_km(level), 1),
            "cells": out_cells,
            "points": points[:MAX_POINTS],
            "n_locations": len(points), "truncated": len(points) > MAX_POINTS,
            "n_events": len(distinct_articles),          # each article once, however many cells / places it spans
            "ms": int((time.time() - t0) * 1000),
        }
        out["quality"] = quality_mode(p)
        ignored = _taxa_ignored(p)
        if ignored:
            out["taxa_ignored"] = ignored
        return out
    return cached_v41("map", p, build)


def _limit(p):
    try:
        limit = int((p.get("limit") or ["1000"])[0])
    except ValueError:
        limit = 1000
    return max(1, min(EVENTS_MAX_LIMIT, limit))


def _fetch_titles(urls):
    """{url: title} for up to TITLE_MAX_URLS urls from raw.gdelt_gkg. Any failure -> {} (titles are optional)."""
    urls = [u for u in dict.fromkeys(urls) if u][:TITLE_MAX_URLS]
    if not urls:
        return {}
    try:
        rows = []
        for i in range(0, len(urls), 400):
            rows += q_v41(f"SELECT g.v2documentidentifier AS url, {TITLE_EXPR} AS title "
                          f"  FROM raw.gdelt_gkg g WHERE g.v2documentidentifier = ANY(%s)", (urls[i:i + 400],))
    except Exception as exc:  # noqa: BLE001 -- titles are best-effort
        logger.warning("v41 title lookup failed: %r", exc)
        return {}
    out = {}
    for r in rows:
        t = html.unescape(r["title"] or "").strip()
        if t and r["url"] not in out:
            out[r["url"]] = t
    return out


@_guarded
def api_events(p):
    """The events behind one dot or one clicked cell. One statement: the capped display rows plus the totals over
    the whole deduped set (so total_events / distinct_url_count never depend on ``limit``)."""
    mode = _color_mode(p)
    sev_expr = SEV_EXPR_BY_MODE[mode]
    t_yellow, t_red = _cuts(mode, p)
    frag, prm, scope = _location_or_cell_filter(p)
    if scope == "world":
        return {"scope": scope, "events": [], "total_events": 0, "distinct_url_count": 0}
    where = ["b.is_point_location"] + frag
    params = list(prm)
    cfrag, cprm = _filter(p)
    where += cfrag
    params += cprm
    limit = _limit(p)

    sql = f"""
        WITH raw_ev AS (
            SELECT DISTINCT ON (b.primary_doc)
            b.globaleventid, b.dateadded_ts, b.fullname, b.lat, b.lon,
            b.actor1code, b.actor2code, b.quadclass, b.goldsteinscale, b.n_mentions,
            b.tone_mean, b.cas_kill, b.cas_wound, b.cas_arrest, b.cas_affect,
            {sev_expr} AS sev, b.decay_state, b.half_life_hours,
            b.eventcode, b.eventrootcode,
            b.category_id, b.topic_id, b.domain_id, b.label_confidence, b.n_articles,
            b.primary_doc AS url, b.w AS hybrid_w, b.severity_band AS hybrid_band,
            b.severity_tier AS evidence_tier,
            {URL_KEY} AS url_key
            FROM {MAP_TABLE} b
           WHERE {' AND '.join(where)}
           ORDER BY {ARTICLE_ORDER}
        ),
        capped AS (
            SELECT * FROM raw_ev ORDER BY sev DESC NULLS LAST, n_mentions DESC NULLS LAST LIMIT {limit}
        )
        SELECT capped.*,
               (SELECT count(*) FROM raw_ev)                AS total_events,
               (SELECT count(DISTINCT url_key) FROM raw_ev) AS distinct_url_count
          FROM capped
         ORDER BY capped.sev DESC NULLS LAST, capped.n_mentions DESC NULLS LAST
    """
    rows = q_v41(sql, tuple(params))
    total = rows[0]["total_events"] if rows else 0
    distinct = rows[0]["distinct_url_count"] if rows else 0
    titles = _fetch_titles([r["url"] for r in rows])
    cameo = _cameo_names([r.get("eventcode") for r in rows])
    actors = _actor_names([a for r in rows for a in (r.get("actor1code"), r.get("actor2code"))])
    for r in rows:
        r.pop("total_events", None)
        r.pop("distinct_url_count", None)
        r.pop("url_key", None)
        r["dateadded_ts"] = r["dateadded_ts"].isoformat() if r["dateadded_ts"] else None
        r["sev"] = round(float(r["sev"] or 0), 3)
        r["tier"] = tier(r["sev"], t_yellow, t_red)
        _class_fields(r)
        r["title"] = titles.get(r["url"])
        r["cameo_event_name"] = cameo.get(str(r.get("eventcode"))) if r.get("eventcode") else None
        r["actor1_name"] = actors.get(str(r.get("actor1code")))
        r["actor2_name"] = actors.get(str(r.get("actor2code")))
        r["classification_method"] = CLASSIFICATION_METHOD
    out = {"scope": scope, "events": rows, "total_events": total, "distinct_url_count": distinct}
    out["quality"] = quality_mode(p)
    ignored = _taxa_ignored(p)
    if ignored:
        out["taxa_ignored"] = ignored
    return out


# --- series -----------------------------------------------------------------------------

def _window(p):
    """The graph window as concrete timestamps (see service._window), plus the data start: t0 is clamped to it so
    a 30-day span over 14 days of data does not average over 16 empty days."""
    dmin, dmax = _bounds()[0], _data_max()
    rng = _range(p)
    if rng:
        # A From-To range: its own length and bucket width, key "range" (not one of the span buttons).
        key = "range"
        days = (rng[1] - rng[0]).days + 1
        bucket, hours = _range_bucket(days)
        end = datetime(rng[1].year, rng[1].month, rng[1].day, tzinfo=dmax.tzinfo) + timedelta(days=1)
    else:
        key = _legacy_span(p)
        days, bucket, hours = SPANS[key]
        day = (p.get("date") or [""])[0].strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            anchor = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dmax.tzinfo)
        else:
            anchor = dmax.replace(hour=0, minute=0, second=0, microsecond=0)
        end = anchor + timedelta(days=1)
    t1 = min(end, dmax + timedelta(hours=1))
    t0_req = end - timedelta(days=days)
    t0 = max(t0_req, dmin.replace(minute=0, second=0, microsecond=0))
    clamped = t0 > t0_req or t1 < end
    return key, days, bucket, hours, t0, t1, clamped


@_guarded
def api_series(p):
    mode = _color_mode(p)
    sev_expr = SEV_EXPR_BY_MODE[mode]
    t_yellow, t_red = _cuts(mode, p)
    key, days, bucket, hours, t0, t1, clamped = _window(p)
    where = ["b.is_point_location"]
    params = []
    cw, cp = _filter({k: v for k, v in p.items() if k not in ("date", "all", "date_from", "date_to")}, window=(t0, t1))
    where += cw
    params += cp
    frag, prm, scope = _location_or_cell_filter(p)
    where += frag
    params += prm
    lats, lons = prm if scope == "cell" and frag != ["false"] else ([], [])

    # Grid start aligned to the bucket width on the clock (the same alignment `ev` buckets use), so a window that
    # starts mid-day still lines up.
    g0 = t0.replace(minute=0, second=0, microsecond=0)
    g0 -= timedelta(hours=g0.hour % hours)
    domain_cols = ", ".join(
        f"count(*) FILTER (WHERE r.domain_id = 'D0{i}') AS d{i}" for i in range(1, 10))
    domain_sel = ", ".join(f"coalesce(ev.d{i}, 0) AS d{i}" for i in range(1, 10))

    def build():
        sql = f"""
        WITH grid AS (
            SELECT generate_series(%s::timestamptz, %s::timestamptz - interval '1 second',
                                   interval '{bucket}') AS t
        ),
        raw_ev AS (
            SELECT DISTINCT ON (b.primary_doc)
            b.hour_bucket, b.quadclass, b.n_mentions, b.tone_mean, b.domain_id,
            b.cas_kill, b.cas_wound, b.cas_arrest, b.cas_affect,
            {sev_expr} AS sev
            FROM {MAP_TABLE} b
           WHERE {' AND '.join(where)}
             AND b.hour_bucket >= %s AND b.hour_bucket < %s
           ORDER BY {ARTICLE_ORDER}
        ),
        ev AS (
            SELECT date_trunc('hour', r.hour_bucket)
                     - make_interval(hours => (extract(hour FROM r.hour_bucket)::int %% {hours})) AS t,
                   count(*) AS n,
                   sum(r.n_mentions) AS n_mentions,
                   avg(r.sev) AS sev_mean,
                   count(*) FILTER (WHERE r.sev >= {t_red}) AS n_red,
                   count(*) FILTER (WHERE r.sev >= {t_yellow} AND r.sev < {t_red}) AS n_yellow,
                   count(*) FILTER (WHERE r.sev < {t_yellow}) AS n_green,
                   avg(r.tone_mean) AS tone_mean,
                   count(*) FILTER (WHERE r.quadclass = 1) AS n1,
                   count(*) FILTER (WHERE r.quadclass = 2) AS n2,
                   count(*) FILTER (WHERE r.quadclass = 3) AS n3,
                   count(*) FILTER (WHERE r.quadclass = 4) AS n4,
                   count(*) FILTER (WHERE r.cas_kill IS NOT NULL OR r.cas_wound IS NOT NULL
                                       OR r.cas_arrest IS NOT NULL
                                       OR r.cas_affect IS NOT NULL) AS n_cas,
                   {domain_cols}
              FROM raw_ev r
             GROUP BY 1
        )
        SELECT g.t, coalesce(ev.n, 0) AS n, coalesce(ev.n_mentions, 0) AS n_mentions,
               ev.sev_mean, coalesce(ev.n_red, 0) AS n_red,
               coalesce(ev.n_yellow, 0) AS n_yellow, coalesce(ev.n_green, 0) AS n_green,
               ev.tone_mean,
               coalesce(ev.n1, 0) AS n1, coalesce(ev.n2, 0) AS n2,
               coalesce(ev.n3, 0) AS n3, coalesce(ev.n4, 0) AS n4,
               coalesce(ev.n_cas, 0) AS n_cas, {domain_sel}
          FROM grid g LEFT JOIN ev ON ev.t = g.t
         ORDER BY g.t
        """
        rows = q_v41(sql, tuple([g0, t1] + params + [t0, t1]))

        tot = sum(r["n"] for r in rows)
        total_mentions = sum(r["n_mentions"] for r in rows)
        sev_num = sum((float(r["sev_mean"]) if r["sev_mean"] is not None else 0) * r["n"] for r in rows)
        total_green = sum(r["n_green"] for r in rows)
        total_yellow = sum(r["n_yellow"] for r in rows)
        total_red = sum(r["n_red"] for r in rows)
        total_q = [sum(r[f"n{i}"] for r in rows) for i in (1, 2, 3, 4)]
        total_cas = sum(r["n_cas"] for r in rows)
        q_tot = sum(total_q)
        domain_counts = {f"D0{i}": sum(r[f"d{i}"] for r in rows) for i in range(1, 10)}

        data_max = _data_max()
        while rows and (rows[-1]["t"] + timedelta(hours=hours)) > data_max + timedelta(hours=1):
            rows.pop()

        out, prev_v = [], None
        for r in rows:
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

        days_effective = max((t1 - t0).total_seconds() / 86400.0, 1.0 / 24)
        summary = {
            "n_events": tot,
            "n_mentions": total_mentions,
            "n_buckets": len(out),
            "n_quiet_buckets": sum(1 for b in out if b["n"] == 0),
            "sev_mean": round(sev_num / tot, 3) if tot else None,
            "green": total_green, "yellow": total_yellow, "red": total_red,
            "vel_mean": round(tot / (days_effective * 24), 3),
            "vel_peak": round(max((b["vel"] for b in out), default=0), 3),
            "acc_peak": round(max((b["acc"] for b in out), default=0), 3),
            "acc_trough": round(min((b["acc"] for b in out), default=0), 3),
            "conflict_share": round((total_q[2] + total_q[3]) / q_tot, 4) if q_tot else None,
            "material_conflict_share": round(total_q[3] / q_tot, 4) if q_tot else None,
            "n_cas": total_cas,
            "peak_bucket": max(out, key=lambda b: b["n"])["t"] if out else None,
            "domain_counts": domain_counts,
        }
        payload = {"span": key, "days": days, "days_effective": round(days_effective, 2),
                   "window_clamped": clamped, "bucket_hours": hours, "bucket": bucket,
                   "scope": scope, "buckets": out, "summary": summary}
        if scope == "cell":
            payload["cell_locs"] = list(zip(lats, lons))
        payload["quality"] = quality_mode(p)
        ignored = _taxa_ignored(p)
        if ignored:
            payload["taxa_ignored"] = ignored
        return payload

    return cached_v41("series", p, build)


# --- location / event / news -------------------------------------------------------------

@_guarded
def api_location(p):
    """What tmc knows about the clicked coordinate. One statement per swapped table, merged here."""
    try:
        lat, lon = float(p["lat"][0]), float(p["lon"][0])
    except (KeyError, ValueError):
        return {"location": None}
    row = q_v41(f"""SELECT b.loc_key, b.countrycode, b.adm1code, max(b.fullname) AS fullname
                     FROM {MAP_TABLE} b
                    WHERE b.is_point_location AND b.lat = %s::real AND b.lon = %s::real
                    GROUP BY 1, 2, 3 ORDER BY count(*) DESC LIMIT 1""", (lat, lon))
    if not row:
        return {"location": None}
    loc = row[0]
    met = q_v41("SELECT * FROM tmc.m_geo_metrics WHERE grain = 'loc' AND geo_key = %s", (loc["loc_key"],))
    situation = q_v41("SELECT * FROM tmc.m_situation_metrics WHERE grain = 'loc' AND geo_key = %s",
                      (loc["loc_key"],))
    top = q_v41("""SELECT taxon_id, share, n_stories FROM tmc.m_geo_taxonomy_metrics
                    WHERE grain = 'loc' AND geo_key = %s AND level = 'category'
                    ORDER BY share DESC NULLS LAST, n_stories DESC LIMIT 5""", (loc["loc_key"],))
    parents = q_v41("""SELECT grain, geo_key, n_events, harm_score, severity_tier, velocity_mean,
                              conflict_share, half_life_hours
                         FROM tmc.m_geo_metrics
                        WHERE (grain, geo_key) IN (('adm1', %s), ('country', %s))""",
                    (loc["adm1code"], loc["countrycode"]))
    m = met[0] if met else None
    dim = {}
    if m:
        dim = {k: m.get(k) for k in ("name", "full_name", "country_name", "adm1_name", "n_events")}
    return {
        "source": SOURCE,
        "location": {"loc_key": loc["loc_key"], "lat": lat, "lon": lon, "fullname": loc["fullname"], **dim},
        "metrics": m,
        "situation": situation[0] if situation else None,
        "top_categories": [{"code": r["taxon_id"], "name": _name(r["taxon_id"]), "share": r["share"],
                            "n_stories": r["n_stories"]} for r in top],
        "parents": parents,
    }


EVENT_COLUMNS = """b.globaleventid, b.dateadded_ts, b.hour_bucket, b.event_day, b.countrycode, b.adm1code,
       b.loc_key, b.fullname, b.lat, b.lon, b.is_point_location, b.geo_type, b.actor1code, b.actor2code,
       b.eventcode, b.eventrootcode, b.quadclass, b.goldsteinscale,
       b.domain_id, b.topic_id, b.category_id, b.label_agreement, b.label_support_articles, b.label_confidence, b.n_articles,
       b.labelled_at, b.n_mentions, b.n_sources,
       b.tone_mean, b.primary_doc, b.cas_kill, b.cas_wound, b.cas_arrest, b.cas_affect,
       b.w AS hybrid_w, b.severity_band AS hybrid_band, b.severity_tier AS evidence_tier"""

# explanation of the label fields, returned with every event detail so the UI never presents them as classifier output
LABEL_FIELDS_NOTE = (
    "label_agreement is the winning category's share of the confidence-weighted vote of the event's in-scope articles (0..1); "
    "label_support_articles is how many articles voted for it. Neither is a classifier probability or classifier provenance. "
    "labelled_at is when the event first received a label (pipeline processing time, UTC), not when the event happened."
)


_cameo_cache = {}


def _cameo_names(codes):
    """{CAMEO code: description} from ``ref.cameo_event_code`` in the *gdelt* database (second database: it cannot be joined to tmc in
    SQL, so it is queried separately, read-only, and merged here). The reference table is static, so answers are kept for the
    process lifetime. Any failure -> {} and the caller reports ``cameo_source: unavailable``: the tmc data never depends on it."""
    codes = sorted({str(c) for c in codes if c})
    if not codes:
        return {}
    todo = [c for c in codes if c not in _cameo_cache]
    if todo:
        try:
            for r in service.q("SELECT code, description FROM ref.cameo_event_code WHERE code = ANY(%s)", (todo,)):
                _cameo_cache[str(r["code"])] = r["description"]
        except Exception as exc:  # noqa: BLE001 -- optional enrichment
            logger.warning("v41 CAMEO lookup failed: %r", exc)
            return {c: _cameo_cache[c] for c in codes if c in _cameo_cache}
    return {c: _cameo_cache[c] for c in codes if c in _cameo_cache}


# CAMEO actor codes are one or more 3-letter components: a country (IND), a known group (UNO), a type (GOV, COP, EDU), a
# religion (HIN) or an ethnic group, e.g. EDU, USAGOV, INDCOP. The names live in the static ``ref.cameo_*`` tables of the
# gdelt database; they are read once per process and an unknown component means "no name" (the code is shown as-is).
_ACTOR_TABLES = (("country", "cameo_country"), ("type", "cameo_type"), ("religion", "cameo_religion"),
                 ("ethnic", "cameo_ethnic"), ("knowngroup", "cameo_knowngroup"))
_actor_ref = {}


def _load_actor_ref():
    """{kind: {code: label}} or {} when the reference tables cannot be read (names are optional)."""
    if _actor_ref:
        return _actor_ref
    try:
        loaded = {kind: {str(r["code"]).upper(): r["label"] for r in service.q(f"SELECT code, label FROM ref.{table}")}
                  for kind, table in _ACTOR_TABLES}
    except Exception as exc:  # noqa: BLE001 -- optional enrichment
        logger.warning("v41 actor-name lookup failed: %r", exc)
        return {}
    _actor_ref.update(loaded)
    return _actor_ref


def decode_actor(code, ref):
    """'USAGOV' -> 'United States · Government'; 'EDU' -> 'Education'. None when the code (or any component of it) is
    unknown: a name is never guessed."""
    if not code or not ref:
        return None
    code = str(code).strip().upper()
    if code in ref.get("knowngroup", {}):
        return ref["knowngroup"][code]
    if len(code) % 3:
        return None
    parts = []
    for i in range(0, len(code), 3):
        chunk = code[i:i + 3]
        label = next((ref[k][chunk] for k in ("country", "type", "religion", "ethnic", "knowngroup") if chunk in ref.get(k, {})), None)
        if label is None:
            return None
        parts.append(label)
    return " · ".join(parts)


def _actor_names(codes):
    """{code: full name} for the codes that can be decoded."""
    ref = _load_actor_ref()
    out = {}
    for c in {str(c) for c in codes if c}:
        name = decode_actor(c, ref)
        if name:
            out[c] = name
    return out


def _mention_hour(s):
    try:
        return datetime.strptime(str(s)[:10], "%Y%m%d%H").replace(tzinfo=timezone.utc).isoformat()
    except ValueError:
        return None


@_guarded
def api_event(p):
    gid = (p.get("gid") or [""])[0].strip()
    if not gid.isdigit():
        return {"event": None}
    mode = _color_mode(p)
    sev_expr = SEV_EXPR_BY_MODE[mode]
    t_yellow, t_red = _cuts(mode, p)
    ev = q_v41(f"SELECT {EVENT_COLUMNS}, {sev_expr} AS sev FROM tmc.m_event_base b WHERE b.globaleventid = %s",
               (int(gid),))
    if not ev:
        return {"event": None}
    e = ev[0]
    decay = q_v41("""SELECT lambda, half_life_hours, fit_r2, n_buckets, mention_count, decay_state
                       FROM tmc.m_event_metrics WHERE globaleventid = %s""", (int(gid),))
    e.update(decay[0] if decay else {"lambda": None, "half_life_hours": None, "fit_r2": None,
                                     "n_buckets": None, "mention_count": None, "decay_state": None})
    # articles the label was computed from: latest model version recorded on the event's own label row
    articles = q_v41(f"""SELECT s.url, s.category_id, s.category_confidence, s.in_scope, s.published_at
                           FROM tmc.article_event_map a
                           JOIN tmc.v_article_scoped s
                             ON s.source_table = a.source_table AND s.article_id = a.article_id
                          WHERE a.globaleventid = %s
                            AND s.model_version = (SELECT el.model_version FROM tmc.event_label el
                                                    WHERE el.globaleventid = %s)
                          ORDER BY s.published_at DESC NULLS LAST
                          LIMIT {EVENT_ARTICLES_MAX}""", (int(gid), int(gid)))
    curve = q_v41("""SELECT substr(m.mentiontimedate, 1, 10) AS h, count(*) AS n
                       FROM raw.gdelt_mentions m
                      WHERE m.globaleventid = %s AND m.mentiontimedate IS NOT NULL
                      GROUP BY 1 ORDER BY 1""", (str(gid),))
    e["sev"] = round(float(e["sev"] or 0), 3)
    e["tier"] = tier(e["sev"], t_yellow, t_red)
    _class_fields(e)
    e["root_description"] = _name(e.get("domain_id"))
    e["url"] = e.get("primary_doc")
    e["classification_method"] = CLASSIFICATION_METHOD
    e["labelled_at"] = e["labelled_at"].isoformat() if e.get("labelled_at") else None
    e["label_fields_note"] = LABEL_FIELDS_NOTE
    # second database (gdelt): raw CAMEO names for the event's own code; titles from the GKG copy in shaktidb_news
    cameo = _cameo_names([e.get("eventcode"), e.get("eventrootcode")])
    e["cameo_event_name"] = cameo.get(str(e.get("eventcode"))) if e.get("eventcode") else None
    e["cameo_root_name"] = cameo.get(str(e.get("eventrootcode"))) if e.get("eventrootcode") else None
    e["cameo_source"] = "ok" if cameo else "unavailable"
    actors = _actor_names([e.get("actor1code"), e.get("actor2code")])
    e["actor1_name"] = actors.get(str(e.get("actor1code")))
    e["actor2_name"] = actors.get(str(e.get("actor2code")))
    titles = _fetch_titles([e["url"]] + [r["url"] for r in articles])
    e["title"] = titles.get(e["url"])
    for r in articles:
        r["title"] = titles.get(r["url"])
    return {
        "source": SOURCE,
        "event": e,
        "articles": [dict(r) for r in articles],
        "curve": [{"t": t, "n": r["n"]} for r in curve if (t := _mention_hour(r["h"]))],
    }


def _resolve_news(gids):
    """Headlines for a list of globaleventids: the mention + GKG lookup of service._resolve_news's last tier
    (shaktidb_news raw.gdelt_mentions/gdelt_gkg), falling back to the event's own SOURCEURL."""
    if not gids:
        return []
    gids = [str(g) for g in gids]
    rows = q_v41(
        f"""SELECT m.globaleventid, m.mentionidentifier AS url, m.mentiontimedate,
                   m.mentiondoctone, {TITLE_EXPR} AS title
              FROM raw.gdelt_mentions m
              LEFT JOIN raw.gdelt_gkg g ON g.v2documentidentifier = m.mentionidentifier
             WHERE m.globaleventid = ANY(%s) AND m.mentionidentifier IS NOT NULL
             ORDER BY m.mentiontimedate
             LIMIT 120""", (gids,))
    if not rows:
        rows = [{"globaleventid": r["globaleventid"], "url": r["sourceurl"], "mentiontimedate": r["dateadded"],
                 "mentiondoctone": None, "title": None}
                for r in q_v41("SELECT globaleventid, sourceurl, dateadded FROM raw.gdelt_events "
                               "WHERE globaleventid = ANY(%s) AND sourceurl IS NOT NULL", (gids,))]
    news = []
    for r in rows:
        t = html.unescape(r["title"] or "").strip()
        norm = _normalize_title(t)
        match = next((it for it in news if _titles_match(norm, it["_norm"], r["url"], it["url"])), None)
        if match is not None:
            match["n_copies"] += 1
            continue
        news.append({
            "title": t or None, "url": r["url"], "source": service._host(r["url"]),
            "gid": r["globaleventid"], "when": service._mention_when(r["mentiontimedate"]),
            "tone": round(float(r["mentiondoctone"]), 1) if r["mentiondoctone"] not in (None, "") else None,
            "n_copies": 1, "_norm": norm,
        })
    for item in news:
        del item["_norm"]
    return news[:25]


@_guarded
def api_news(p):
    gid = (p.get("gid") or [""])[0].strip()
    if gid.isdigit():
        gids = [gid]
    else:
        frag, prm, scope = _location_or_cell_filter(p)
        if scope == "world":
            return {"news": []}
        where = ["b.is_point_location"] + frag
        params = list(prm)
        cfrag, cprm = _filter(p)
        where += cfrag
        params += cprm
        rows = q_v41(f"SELECT x.globaleventid FROM (SELECT DISTINCT ON (b.primary_doc) b.globaleventid, b.n_mentions "
                     f"FROM {MAP_TABLE} b WHERE {' AND '.join(where)} ORDER BY {ARTICLE_ORDER}) x "
                     f"ORDER BY x.n_mentions DESC NULLS LAST LIMIT 12", tuple(params))
        gids = [str(r["globaleventid"]) for r in rows]
        if not gids:
            return {"news": []}
    return {"news": _resolve_news(gids), "gids": gids}


# --- pipeline status ---------------------------------------------------------------------

PIPELINE_SCHEDULE_MINUTE = 35    # UTC minute of the hourly cron slot (crontab "5 * * * *" on an IST host = :35 UTC); only used for next_run
_WM_KEYS = ("cycle_halt", "cycle_consecutive_failures", "cycle_last_error", "cycle_ingested_until", "cycle_metrics_due")
PIPELINE_HEALTHY_MINUTES = 90    # last successful cycle older than this -> status "late"


def _next_run(now, minute=PIPELINE_SCHEDULE_MINUTE):
    t = now.replace(minute=minute % 60, second=0, microsecond=0)
    return t if t > now else t + timedelta(hours=1)


def _minutes_ago(now, t):
    return None if t is None else round((now - t).total_seconds() / 60, 1)


@_guarded
def api_pipeline(p):
    """Is the hourly live pipeline running and how fresh is what this UI shows? Reads the pipeline's own bookkeeping
    (tmc.run_log, tmc.pipeline_watermark, tmc.m_build_log -- none of them swapped tables). Never cached: it is the
    freshness signal. Errors are truncated; nothing here exposes a connection string or a path."""
    now = datetime.now(timezone.utc)
    last = q_v41("SELECT run_id, status, started_at, finished_at, counts, note FROM tmc.run_log "
                 "WHERE stage = 'cycle' ORDER BY run_id DESC LIMIT 1")
    ok = q_v41("SELECT run_id, started_at, finished_at, counts FROM tmc.run_log "
               "WHERE stage = 'cycle' AND status = 'ok' ORDER BY run_id DESC LIMIT 1")
    day = q_v41("SELECT count(*) FILTER (WHERE status = 'ok') AS ok_cycles, count(*) FILTER (WHERE status = 'failed') AS failed_cycles, "
                "       coalesce(sum((counts->>'new_articles')::int) FILTER (WHERE status = 'ok'), 0) AS new_articles "
                "  FROM tmc.run_log WHERE stage = 'cycle' AND started_at > now() - interval '24 hours'")[0]
    wm = {r["stage"]: r["value"] for r in q_v41("SELECT stage, value FROM tmc.pipeline_watermark WHERE stage = ANY(%s)", (list(_WM_KEYS),))}
    build = q_v41("SELECT built_at, horizon, window_start, days FROM tmc.m_build_log WHERE stages LIKE %s "
                  "ORDER BY built_at DESC LIMIT 1", ("%swap%",))
    build = build[0] if build else None
    last, ok = (last[0] if last else None), (ok[0] if ok else None)
    halted = bool(wm.get("cycle_halt"))
    since_ok = _minutes_ago(now, ok["finished_at"]) if ok else None
    status = ("halted" if halted else "never run" if last is None else
              "late" if since_ok is None or since_ok > PIPELINE_HEALTHY_MINUTES else "ok")
    horizon = build["horizon"] if build else None
    return {
        "source": SOURCE,
        "status": status,
        "halted": halted,
        "halt_reason": (wm.get("cycle_halt") or None) and wm["cycle_halt"][:300],
        "schedule": f"hourly at :{PIPELINE_SCHEDULE_MINUTE:02d} UTC",
        "next_run": _next_run(now).isoformat(),
        "last_success": {"run_id": ok["run_id"], "finished_at": ok["finished_at"].isoformat(), "minutes_ago": since_ok,
                         "new_articles": (ok["counts"] or {}).get("new_articles")} if ok else None,
        "last_attempt": {"run_id": last["run_id"], "status": last["status"], "started_at": last["started_at"].isoformat(),
                         "finished_at": last["finished_at"].isoformat() if last["finished_at"] else None} if last else None,
        "consecutive_failures": int(wm.get("cycle_consecutive_failures") or 0),
        "last_error": (wm.get("cycle_last_error") or None) and wm["cycle_last_error"][:300],
        "last_24h": {k: int(v) for k, v in day.items()},
        "watermark_ingested_until": wm.get("cycle_ingested_until"),
        "metrics_rebuild_pending": bool(wm.get("cycle_metrics_due")),
        "data_freshness": {
            "metrics_built_at": build["built_at"].isoformat() if build else None,
            "metrics_built_minutes_ago": _minutes_ago(now, build["built_at"]) if build else None,
            "newest_event_in_metrics": horizon.isoformat() if horizon else None,
            "newest_event_minutes_ago": _minutes_ago(now, horizon),
            "window_start": build["window_start"].isoformat() if build and build["window_start"] else None,
            "window_days": build["days"] if build else None,
        },
    }


# GET routes served by this module when S2_SOURCE=v41. /api/grid is pure geometry and stays on service.api_grid.
ROUTES = {
    "/api/meta": api_meta,
    "/api/taxa": api_taxa,
    "/api/roots": api_roots,
    "/api/codes": api_codes,
    "/api/countries": api_countries,
    "/api/sources": api_sources,
    "/api/map": api_map,
    "/api/events": api_events,
    "/api/series": api_series,
    "/api/location": api_location,
    "/api/event": api_event,
    "/api/news": api_news,
    "/api/pipeline": api_pipeline,
}


# =============================================================================================
# Alerts on taxonomy v4.1  (OFF unless S2_ALERTS_V41=true; see config.alerts_v41_enabled)
# =============================================================================================
# Isolation rules (asserted in tests/test_s2grid_v41_alerts_unit.py):
#
# * All v4.1 alert STATE lives in its own schema (config.alerts_v41_schema(), default ``alerts_v41``) in the ``gdelt``
#   database. Nothing here writes to, or shares a row/sequence/constraint with, the legacy ``alerts`` schema, and
#   service.py is not touched. The only legacy object read is ``alerts.users`` (the e-mail directory), SELECT only.
# * Event data is read from tmc.* through q_v41, one swapped table per statement (map rows first, then the base rows
#   for those events), so a build swap between the two statements cannot corrupt a join.
# * An alert is "something the v4.1 map also shows, that is new, severe enough and well agreed":
#     scope      taxonomy nodes (parse_taxa) AND the region: whole countries UNION hand-picked S2 cells (region.py)
#     when       whenever a NEW build of the map data is published (tmc.m_build_log), i.e. when the news is reflected in
#                the UI -- not on a timer. The poller only looks for a new build every ALERT_TICK_SECONDS.
#     quality    label_agreement >= rule.min_agreement (never below the map default 0.8)
#                label_agreement is the vote-agreement share. m_event_base.label_confidence is its LEGACY NAME (same
#                value, column comment says so; verified equal on every row). It is not a classifier probability.
#     severity   w >= the rule's band cut (tmc's own yellow 0.12 / red 0.67 edges by default)
#     new        newly LABELLED (m_event_base.labelled_at), not newly dated: events are labelled hours after they are
#                dated, so a dateadded/hour_bucket watermark would skip them. labelled_at > the rule's creation time
#                and > its watermark minus an overlap (swap lag); dedup by (rule, event) makes the overlap harmless.
#     fresh      dateadded_ts within MAX_EVENT_AGE, so a backfill/relabel of old articles never alerts.
# * One digest row per rule per tick, a per-cell cooldown, a rolling-24h per-rule cap, and no alerts at all while the
#   feed is stale (one "feed stalled" notice per stall).
# * Per rule, everything (digest, dedup rows, cooldowns, watermark) commits in ONE transaction; a failed tick advances
#   nothing, so no event can be skipped silently.

BAND_RANK = {"green": 0, "yellow": 1, "red": 2}
RULE_BANDS = ("green", "yellow", "red")      # the lowest severity an event alert reports: Normal (everything), Elevated, Critical
MIN_INTERVAL_MINUTES = 1             # "every N hours / minutes": at least a minute, at most a day (shared with the EVG alerts)
MAX_INTERVAL_MINUTES = 24 * 60
TIER_FLOORS = ("yellow", "red")              # the lowest colour a grid-instability alert reports: a cell turning Elevated or worse, or Critical only
RULE_MIN_AGREEMENT_FLOOR = QUALITY_AGREEMENT["default"]    # an alert is never looser than what the map shows by default
RULE_DEFAULTS = {"min_band": "red", "min_agreement": RULE_MIN_AGREEMENT_FLOOR, "cooldown_minutes": 360,
                 "daily_cap": 50, "hybrid_yellow": HYBRID_YELLOW_DEFAULT, "hybrid_red": HYBRID_RED_DEFAULT}
DIGEST_MAX_ITEMS = 500        # the largest possible digest (daily_cap is at most 500), so nothing an alert covers is left out
ALERT_ARTICLES_PER_EVENT = 20  # linked articles listed per event (the event's own total is always stated)
ALERT_CANDIDATE_LIMIT = 50_000
ALERT_TICK_SECONDS = 60      # how often the poller LOOKS for a new build (a one-row read); rules only run when one landed
ALERT_RETRY_MINUTES = 5      # after a failed evaluation of a build, wait this long before trying that build again
ALERT_LOCK = (7303, 2)        # (namespace shared with the legacy poller's (7303, 1), slot 2) -- a different lock
MAX_RULE_CELLS = 500
MAX_EXTRA_EMAILS = 25

ALERT_SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS @S;

CREATE TABLE IF NOT EXISTS @S.rules (
    id               SERIAL PRIMARY KEY,
    name             TEXT        NOT NULL,
    active           BOOLEAN     NOT NULL DEFAULT true,
    alert_type       TEXT        NOT NULL DEFAULT 'event' CHECK (alert_type IN ('event', 'tier')),
    taxa             TEXT[]      NOT NULL DEFAULT '{}',
    countries        TEXT[]      NOT NULL DEFAULT '{}',
    cell_level       INTEGER     NOT NULL CHECK (cell_level BETWEEN 0 AND 30),
    cell_tokens      TEXT[]      NOT NULL,
    bbox_n REAL, bbox_s REAL, bbox_e REAL, bbox_w REAL,
    min_band         TEXT        NOT NULL DEFAULT 'red' CHECK (min_band IN ('yellow', 'red')),
    min_agreement    REAL        NOT NULL DEFAULT 0.8 CHECK (min_agreement >= 0.8 AND min_agreement <= 1),
    hybrid_yellow    REAL        NOT NULL DEFAULT 0.12,
    hybrid_red       REAL        NOT NULL DEFAULT 0.67,
    cooldown_minutes INTEGER     NOT NULL DEFAULT 360 CHECK (cooldown_minutes >= 0),
    daily_cap        INTEGER     NOT NULL DEFAULT 50 CHECK (daily_cap >= 1),
    recipient_user_id INTEGER,
    extra_emails     TEXT[]      NOT NULL DEFAULT '{}',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    watermark        TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_run_at      TIMESTAMPTZ,
    last_error       TEXT,
    owner_id         INTEGER,
    owner_name       TEXT,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Additive upgrades for a schema created by an earlier build (ownership: who set the alert).
-- Two alert types: 'event' (taxonomy: new events in the picked cells) and 'tier' (colour change of the picked cells).
-- A schema made by an earlier build only allowed 'event'; replace that constraint (idempotent).
ALTER TABLE @S.rules DROP CONSTRAINT IF EXISTS rules_alert_type_check;
ALTER TABLE @S.rules ADD CONSTRAINT rules_alert_type_check CHECK (alert_type IN ('event', 'tier'));
-- Tier rules colour their cells the way the map does: aggregation mode + the count thresholds frozen at creation.
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS agg_mode TEXT NOT NULL DEFAULT 'mean';
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS agg_critical_min INTEGER NOT NULL DEFAULT 1;
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS agg_elevated_min INTEGER NOT NULL DEFAULT 1;
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS owner_id INTEGER;
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS owner_name TEXT;
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
CREATE INDEX IF NOT EXISTS rules_owner_idx ON @S.rules (owner_id);

-- One row per (rule, tick) that had something to say: a DIGEST. kind='feed_stalled' rows have no rule.
CREATE TABLE IF NOT EXISTS @S.log (
    id            BIGSERIAL PRIMARY KEY,
    kind          TEXT        NOT NULL DEFAULT 'digest' CHECK (kind IN ('digest', 'feed_stalled')),
    rule_id       INTEGER     REFERENCES @S.rules(id) ON DELETE SET NULL,
    rule_name     TEXT,
    triggered_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    tick_at       TIMESTAMPTZ,
    n_events      INTEGER     NOT NULL DEFAULT 0,
    n_suppressed  INTEGER     NOT NULL DEFAULT 0,
    top_band      TEXT,
    items         JSONB       NOT NULL DEFAULT '[]',
    build_horizon TIMESTAMPTZ,
    email_status  TEXT        NOT NULL DEFAULT 'disabled',
    email_error   TEXT,
    owner_id      INTEGER,
    owner_name    TEXT,
    run_kind      TEXT        NOT NULL DEFAULT 'scheduled',
    alert_type    TEXT        NOT NULL DEFAULT 'event',
    UNIQUE (rule_id, tick_at)
);
ALTER TABLE @S.log ADD COLUMN IF NOT EXISTS owner_id INTEGER;
ALTER TABLE @S.log ADD COLUMN IF NOT EXISTS owner_name TEXT;
ALTER TABLE @S.log ADD COLUMN IF NOT EXISTS run_kind TEXT NOT NULL DEFAULT 'scheduled';
ALTER TABLE @S.log ADD COLUMN IF NOT EXISTS alert_type TEXT NOT NULL DEFAULT 'event';
CREATE INDEX IF NOT EXISTS log_triggered_idx ON @S.log (triggered_at DESC);
CREATE INDEX IF NOT EXISTS log_owner_idx ON @S.log (owner_id, id);

-- Dedup: an event is handled once per rule, whatever happens to its label afterwards.
CREATE TABLE IF NOT EXISTS @S.seen_events (
    rule_id       INTEGER     NOT NULL REFERENCES @S.rules(id) ON DELETE CASCADE,
    globaleventid BIGINT      NOT NULL,
    outcome       TEXT        NOT NULL CHECK (outcome IN ('alerted', 'cooldown', 'cap')),
    labelled_at   TIMESTAMPTZ,
    log_id        BIGINT,
    seen_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (rule_id, globaleventid)
);
CREATE INDEX IF NOT EXISTS seen_events_recent_idx ON @S.seen_events (rule_id, seen_at DESC);

-- Content never repeats: an ARTICLE (normalised URL) is notified once per rule, however many events it produces or
-- however often the representative event of its story changes between builds.
CREATE TABLE IF NOT EXISTS @S.seen_articles (
    rule_id     INTEGER     NOT NULL REFERENCES @S.rules(id) ON DELETE CASCADE,
    article_key TEXT        NOT NULL,
    log_id      BIGINT,
    seen_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (rule_id, article_key)
);
ALTER TABLE @S.seen_events DROP CONSTRAINT IF EXISTS seen_events_outcome_check;
ALTER TABLE @S.seen_events ADD CONSTRAINT seen_events_outcome_check
    CHECK (outcome IN ('alerted', 'cooldown', 'cap', 'merged', 'duplicate'));

CREATE TABLE IF NOT EXISTS @S.cooldown (
    rule_id       INTEGER     NOT NULL REFERENCES @S.rules(id) ON DELETE CASCADE,
    cell_token    TEXT        NOT NULL,
    last_alert_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (rule_id, cell_token)
);

-- Colour-change rules: the last colour seen per watched cell. A change fires only when the new colour is WORSE.
CREATE TABLE IF NOT EXISTS @S.cell_tier_state (
    rule_id       INTEGER     NOT NULL REFERENCES @S.rules(id) ON DELETE CASCADE,
    cell_token    TEXT        NOT NULL,
    last_tier     TEXT        NOT NULL CHECK (last_tier IN ('green', 'yellow', 'red')),
    data_day      DATE,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (rule_id, cell_token)
);

CREATE TABLE IF NOT EXISTS @S.state (
    id               INTEGER PRIMARY KEY CHECK (id = 1),
    stalled_since    TIMESTAMPTZ,
    last_tick_at     TIMESTAMPTZ,
    last_tick_status TEXT
);
INSERT INTO @S.state (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
-- Alerts are created when new data is PUBLISHED (a new swapped build), not on a timer: the build the rules last ran on,
-- and when to retry it after a failure.
ALTER TABLE @S.state ADD COLUMN IF NOT EXISTS last_build_at TIMESTAMPTZ;
ALTER TABLE @S.state ADD COLUMN IF NOT EXISTS retry_after TIMESTAMPTZ;

-- Which notifications each account has SEEN (so seen / unseen follow the account, not one browser). A notification is
-- unseen until its owner opens it or marks it; the one-time seeding below marks everything that existed before as seen.
CREATE TABLE IF NOT EXISTS @S.log_reads (
    user_id  INTEGER     NOT NULL,
    log_id   BIGINT      NOT NULL REFERENCES @S.log(id) ON DELETE CASCADE,
    seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, log_id)
);
CREATE INDEX IF NOT EXISTS log_reads_user_idx ON @S.log_reads (user_id);
ALTER TABLE @S.state ADD COLUMN IF NOT EXISTS reads_seeded BOOLEAN NOT NULL DEFAULT false;

-- Severity wording: an event alert may report everything ('green' = Normal and up), Elevated and up ('yellow'), or Critical only ('red').
ALTER TABLE @S.rules DROP CONSTRAINT IF EXISTS rules_min_band_check;
ALTER TABLE @S.rules ADD CONSTRAINT rules_min_band_check CHECK (min_band IN ('green', 'yellow', 'red'));
-- A grid-instability (colour change) alert reports a cell turning at least this colour. Existing rules keep reporting every worsening ('yellow').
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS min_tier TEXT NOT NULL DEFAULT 'yellow';
ALTER TABLE @S.rules DROP CONSTRAINT IF EXISTS rules_min_tier_check;
ALTER TABLE @S.rules ADD CONSTRAINT rules_min_tier_check CHECK (min_tier IN ('yellow', 'red'));
-- EVG alerts (the "All sources" view, the EVG alert module of this package): a rule or a notification belongs to one data source. Existing rows are 'v41'.
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'v41';
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS min_level SMALLINT;
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS lanes TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE @S.log ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'v41';
-- An EVG event (text id) is alerted once per rule, and again only when its level goes up.
CREATE TABLE IF NOT EXISTS @S.seen_evg_events (
    rule_id   INTEGER     NOT NULL REFERENCES @S.rules(id) ON DELETE CASCADE,
    event_id  TEXT        NOT NULL,
    level     SMALLINT    NOT NULL,
    outcome   TEXT        NOT NULL,
    log_id    BIGINT,
    seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (rule_id, event_id)
);
CREATE INDEX IF NOT EXISTS seen_evg_events_recent_idx ON @S.seen_evg_events (rule_id, seen_at DESC);
-- EVG rules: the ticked severities (red = Critical, yellow = Elevated, green = Normal; empty = the older lowest-level setting) and how alerts are delivered:
-- 'instant' = when the pipeline finishes a run, 'interval' = collected and delivered every interval_minutes.
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS severities TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS delivery_mode TEXT NOT NULL DEFAULT 'instant';
ALTER TABLE @S.rules ADD COLUMN IF NOT EXISTS interval_minutes INTEGER;
ALTER TABLE @S.rules DROP CONSTRAINT IF EXISTS rules_delivery_mode_check;
ALTER TABLE @S.rules ADD CONSTRAINT rules_delivery_mode_check CHECK (delivery_mode IN ('instant', 'interval'));
CREATE TABLE IF NOT EXISTS @S.evg_state (
    id               INTEGER PRIMARY KEY CHECK (id = 1),
    last_run_id      BIGINT,
    last_tick_at     TIMESTAMPTZ,
    last_tick_status TEXT,
    retry_after      TIMESTAMPTZ
);
INSERT INTO @S.evg_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING;
"""


# --- per-account priority sources ----------------------------------------------------------
# One row per signed-in account: the site hosts that account wants the Source filter to start as. The account comes
# ONLY from the bearer token (the route handlers receive it from get_current_user); no request field can name another
# account. No foreign key to app_users, like article_validation: a deleted account must not break this table.
PREFS_SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS @S;
CREATE TABLE IF NOT EXISTS @S.user_source_priority (
    user_id    INTEGER     PRIMARY KEY,
    sources    TEXT[]      NOT NULL DEFAULT '{}',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""
MAX_PRIORITY_SOURCES = MAX_SOURCES


def ensure_prefs_schema():
    with psycopg.connect(service._dsn(), autocommit=True) as conn:
        conn.execute(_S(PREFS_SCHEMA_SQL))


def normalise_priority(values):
    """A list of hosts typed or ticked by a user -> (clean hosts, ignored). Same normalisation as the request filter;
    invalid shapes are dropped and reported, duplicates collapse, and the list is capped."""
    hosts, ignored = [], []
    if isinstance(values, str):
        values = values.split(",")
    for raw in (values if isinstance(values, (list, tuple)) else []):
        if not isinstance(raw, str) or not raw.strip():
            continue
        h = _norm_host(raw)
        if h and re.fullmatch(SOURCE_SHAPE, h):
            if h not in hosts:
                hosts.append(h)
        elif raw not in ignored:
            ignored.append(raw)
    return hosts[:MAX_PRIORITY_SOURCES], ignored


def api_source_priority_get(_p, user):
    """The caller's own priority sources ([] when they have none)."""
    uid = _uid(user)
    if uid is None:
        return {"error": "no account id on this session"}
    rows = aq("SELECT sources, updated_at FROM @S.user_source_priority WHERE user_id = %s", (uid,))
    if not rows:
        return {"sources": [], "updated_at": None}
    return {"sources": list(rows[0]["sources"] or []), "updated_at": rows[0]["updated_at"]}


def api_source_priority_post(body, user):
    """Replace the caller's priority sources with ``{"sources": [...]}``; an empty list clears them."""
    uid = _uid(user)
    if uid is None:
        return {"error": "no account id on this session"}
    hosts, ignored = normalise_priority((body or {}).get("sources"))
    if not hosts:
        aq("DELETE FROM @S.user_source_priority WHERE user_id = %s", (uid,))
        return {"sources": [], "updated_at": None, **({"ignored": ignored} if ignored else {})}
    rows = aq("INSERT INTO @S.user_source_priority (user_id, sources, updated_at) VALUES (%s, %s, now()) "
              "ON CONFLICT (user_id) DO UPDATE SET sources = EXCLUDED.sources, updated_at = now() "
              "RETURNING sources, updated_at", (uid, hosts))
    return {"sources": list(rows[0]["sources"]), "updated_at": rows[0]["updated_at"],
            **({"ignored": ignored} if ignored else {})}


PREF_ROUTES = {"/api/prefs/source-priority": api_source_priority_get}
PREF_POST_ROUTES = {"/api/prefs/source-priority": api_source_priority_post}


def _S(sql):
    """Substitute the (validated) schema name. Every alert statement goes through this, so the schema is one place."""
    return sql.replace("@S", config.alerts_v41_schema())


_POOL_MAX = 5
_POOL_WAIT_S = 10.0
_pool_idle = []                       # idle connections (LIFO)
_pool_cv = threading.Condition()
_pool_out = 0                         # connections currently handed out
_pool_closed = False


def _new_alert_conn():
    return psycopg.connect(service._dsn(), row_factory=dict_row,
                           options="-c statement_timeout=30000 -c lock_timeout=3000 -c TimeZone=UTC")


def _pool_acquire():
    """A healthy connection from the small lazy pool (nothing connects at import). Waits up to _POOL_WAIT_S when
    _POOL_MAX are out; a dead idle connection is discarded and replaced."""
    global _pool_out, _pool_closed
    deadline = time.monotonic() + _POOL_WAIT_S
    with _pool_cv:
        _pool_closed = False
        while True:
            while _pool_idle:
                conn = _pool_idle.pop()
                if not conn.closed and conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE:
                    _pool_out += 1
                    return conn
                try:
                    conn.close()
                except Exception:
                    pass
            if _pool_out < _POOL_MAX:
                _pool_out += 1
                break
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("v4.1 alert connection pool exhausted")
            _pool_cv.wait(left)
    try:
        return _new_alert_conn()
    except BaseException:
        with _pool_cv:
            _pool_out -= 1
            _pool_cv.notify()
        raise


def _pool_release(conn, ok):
    global _pool_out
    keep = False
    try:
        if ok and not conn.closed and not _pool_closed:
            if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                conn.rollback()
            conn.autocommit = False
            keep = True
    except Exception:
        keep = False
    if not keep:
        try:
            conn.close()
        except Exception:
            pass
    with _pool_cv:
        _pool_out -= 1
        if keep:
            _pool_idle.append(conn)
        _pool_cv.notify()


def close_alert_pool():
    """Close idle pooled connections (lifespan shutdown); connections still out are closed when released."""
    global _pool_closed
    with _pool_cv:
        _pool_closed = True
        idle = list(_pool_idle)
        _pool_idle.clear()
    for c in idle:
        try:
            c.close()
        except Exception:
            pass


@contextlib.contextmanager
def _alert_conn():
    """A pooled connection for one transaction: commits on a clean exit, rolls back on an exception (same as
    ``with psycopg.connect()``), then goes back to the pool. A connection that failed at the driver level is dropped."""
    conn = _pool_acquire()
    ok = False
    try:
        yield conn
        if not conn.autocommit:
            conn.commit()
        ok = True
    except BaseException:
        try:
            conn.rollback()
            ok = not conn.closed
        except Exception:
            ok = False
        raise
    finally:
        _pool_release(conn, ok)


def aq(sql, params=()):
    """One autocommit statement against the v4.1 alert schema (writes included)."""
    with _alert_conn() as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(_S(sql), params or None)       # no params -> no '%' parsing (a LIKE 'x%' literal stays legal)
            return cur.fetchall() if cur.description else []


def ensure_alerts_v41_schema():
    with psycopg.connect(service._dsn(), autocommit=True) as conn:
        conn.execute(_S(ALERT_SCHEMA_SQL))
        # once: everything that existed before read marks were introduced counts as seen (no flood of "unseen" on upgrade)
        conn.execute(_S("INSERT INTO @S.log_reads (user_id, log_id) SELECT l.owner_id, l.id FROM @S.log l "
                        "WHERE l.kind = 'digest' AND l.owner_id IS NOT NULL "
                        "AND NOT EXISTS (SELECT 1 FROM @S.state s WHERE s.id = 1 AND s.reads_seeded) ON CONFLICT DO NOTHING"))
        conn.execute(_S("UPDATE @S.state SET reads_seeded = true WHERE id = 1"))


def _f32(x):
    """A Python float as the PostgreSQL ``real`` it would be stored/compared as (0.8 -> 0.800000011920929), so the
    alert's >= tests agree with the map's ``::real`` SQL comparisons at the boundary."""
    return struct.unpack("f", struct.pack("f", float(x)))[0]


def event_band(w, yellow=HYBRID_YELLOW_DEFAULT, red=HYBRID_RED_DEFAULT):
    w = _f32(w or 0.0)
    return "red" if w >= _f32(red) else ("yellow" if w >= _f32(yellow) else "green")


# --- pure decision logic (no I/O; unit-tested exhaustively) ----------------------------------

def rule_scope(rule):
    """-> (category set | None, country set, cell-token set). None for categories means 'any category'; an empty set
    (taxa given but none valid) matches nothing, like the map. The region is countries UNION cells (see in_region)."""
    taxa = list(rule.get("taxa") or [])
    cats = set(parse_taxa({"taxa": taxa})[0]) if taxa else None
    return cats, set(rule.get("countries") or []), set(rule.get("cell_tokens") or [])


def in_region(countrycode, token, countries, tokens):
    """The alert region is a UNION: a whole country (every event whose country code is one of ``countries``, wherever it
    lies) OR a picked cell. A cell inside a selected country therefore adds nothing; one outside it adds its own area."""
    return bool(countrycode) and countrycode in countries or token in tokens


def match_rule(rule, cands, now, *, seen=(), max_age_hours=None, overlap_hours=None, manual=False, age_from=None):
    """The candidate events one rule would alert on, one per event, most severe first.

    ``cands`` are merged map+base rows (see _alert_candidates). ``seen`` is the set of event ids this rule has already
    handled. Pure: the caller supplies ``now`` and the config numbers.

    ``manual`` is the instant run: the rule's creation time and watermark do not limit it (the owner asked to see what
    is there now), and ``age_from`` replaces the 'not older than MAX_EVENT_AGE' bound with an explicit start of the
    window. Scope, quality, severity and dedup are exactly the same as for a scheduled check."""
    max_age = timedelta(hours=config.alerts_v41_max_event_age_hours() if max_age_hours is None else max_age_hours)
    overlap = timedelta(hours=config.alerts_v41_overlap_hours() if overlap_hours is None else overlap_hours)
    cats, countries, tokens = rule_scope(rule)
    yellow = _f32(rule.get("hybrid_yellow", HYBRID_YELLOW_DEFAULT))
    red = _f32(rule.get("hybrid_red", HYBRID_RED_DEFAULT))
    ticked = set(rule.get("severities") or [])
    band_floor = rule.get("min_band", "red")
    cut = 0.0 if band_floor == "green" else red if band_floor == "red" else yellow
    agree_bar = _f32(max(float(rule.get("min_agreement", RULE_MIN_AGREEMENT_FLOOR)), RULE_MIN_AGREEMENT_FLOOR))
    since = rule["created_at"]
    floor = rule["watermark"] - overlap
    level = rule["cell_level"]
    best = {}
    for c in cands:
        gid = c["globaleventid"]
        lab = c.get("labelled_at")
        if lab is None or gid in seen:
            continue
        if lab > now or (not manual and (lab <= since or lab <= floor)):
            continue
        if c.get("dateadded_ts") is None or c["dateadded_ts"] < (age_from if age_from is not None else now - max_age):
            continue
        if cats is not None and c["category_id"] not in cats:
            continue
        if c.get("label_agreement") is None or _f32(c["label_agreement"]) < agree_bar:
            continue
        if _f32(c.get("w") or 0.0) < cut:
            continue
        band = event_band(c.get("w"), yellow, red)
        if ticked and band not in ticked:                 # the ticked severities (Critical / Elevated / Normal); none stored = the older "this severity and above"
            continue
        token = _cell(float(c["lat"]), float(c["lon"]), level).token
        if gid in best or not in_region(c.get("countrycode"), token, countries, tokens):
            continue
        best[gid] = {**c, "cell_token": token, "band": band}
    return sorted(best.values(), key=lambda e: (-_f32(e.get("w") or 0.0), -e["labelled_at"].timestamp(),
                                                e["globaleventid"]))


def dedupe_articles(matches, seen_keys):
    """Content never repeats. ``matches`` are severity-ordered events. -> (kept, merged, repeats):

    * kept    one event per ARTICLE (the most severe); ``merged_events`` on it counts the other events of the same article,
    * merged  {kept globaleventid: [the other events of that article]} (they are part of the same alert),
    * repeats events whose article was already notified by this rule earlier (``seen_keys``): never alerted again.

    An event without a URL is its own article."""
    kept, merged, repeats, first = [], {}, [], {}
    for e in matches:
        key = article_key(e.get("primary_doc"))
        if key and key in seen_keys:
            repeats.append(e)
        elif key and key in first:
            merged.setdefault(first[key]["globaleventid"], []).append(e)
        else:
            if key:
                first[key] = e
            kept.append(e)
    for e in kept:
        e["merged_events"] = len(merged.get(e["globaleventid"], []))
    return kept, merged, repeats


def plan_digest(rule, matches, cooldowns, n_alerted_24h, now):
    """Apply the per-cell cooldown, then the rolling-24h cap, to severity-ordered matches.

    -> (included, suppressed [(event, 'cooldown'|'cap')], cells that start/refresh a cooldown). The first event in a
    cell whose cooldown has expired (or that never had one) opens it, and the rest of that cell's events in the same
    tick ride in the same digest; a cell still cooling down is suppressed entirely."""
    cool = timedelta(minutes=int(rule.get("cooldown_minutes", RULE_DEFAULTS["cooldown_minutes"])))
    cap_left = max(0, int(rule.get("daily_cap", RULE_DEFAULTS["daily_cap"])) - n_alerted_24h)
    included, suppressed, opened = [], [], []
    for e in matches:
        cell = e["cell_token"]
        last = cooldowns.get(cell)
        if cell not in opened and last is not None and now - last < cool:
            suppressed.append((e, "cooldown"))
        elif cap_left <= 0:
            suppressed.append((e, "cap"))
        else:
            included.append(e)
            cap_left -= 1
            if cell not in opened:
                opened.append(cell)
    return included, suppressed, opened


def article_key(url):
    """The identity of an article for 'notified once': the URL without scheme, 'www.', fragment, trailing slash and
    tracking parameters, lower-cased. '' for no URL."""
    if not url:
        return ""
    u = str(url).strip().split("#", 1)[0]
    u = u.split("://", 1)[-1]
    host, _, rest = u.partition("/")
    path, _, query = rest.partition("?")
    keep = "&".join(q for q in query.split("&") if q and not q.lower().startswith(("utm_", "fbclid", "gclid", "ocid", "cmpid")))
    host = host.lower()
    host = host[4:] if host.startswith("www.") else host
    return (host + "/" + path.rstrip("/")).rstrip("/") + (("?" + keep) if keep else "")


def _domain_of(category_id):
    """'D09.T01.C01' -> ('D09', 'Terrorism, Insurgency & Internal Security'): notifications show the domain only."""
    dom = str(category_id or "").split(".", 1)[0]
    return dom, _name(dom) if dom else ""


def _linked_articles(gids):
    """{globaleventid: [{url, source, mentioned_at}, ...] newest first} for every article linked to the events
    (tmc.article_event_map), best effort: any failure -> {} and an alert then lists the event's own article only."""
    gids = sorted({int(g) for g in gids})
    out = {}
    try:
        for i in range(0, len(gids), 300):
            for r in q_v41("SELECT globaleventid, mentionidentifier AS url, mentiontimedate "
                           "  FROM tmc.article_event_map WHERE globaleventid = ANY(%s) AND mentionidentifier IS NOT NULL",
                           (gids[i:i + 300],)):
                out.setdefault(r["globaleventid"], {}).setdefault(article_key(r["url"]) or r["url"], r)
    except Exception as exc:  # noqa: BLE001 -- enrichment only
        logger.warning("v41 linked-article lookup failed: %r", exc)
        return {}
    return {g: sorted(d.values(), key=lambda r: (r["mentiontimedate"] is None, -(r["mentiontimedate"].timestamp() if r["mentiontimedate"] else 0)))
            for g, d in out.items()}


def digest_context(events):
    """Everything an alert shows beyond the event row: (titles, linked articles, CAMEO names, actor names). Each part is
    best effort; the alert is still sent without a part that could not be read."""
    events = list(events)
    linked = _linked_articles([e["globaleventid"] for e in events])
    urls = [e.get("primary_doc") for e in events]
    for e in events:
        urls += [r["url"] for r in linked.get(e["globaleventid"], [])[:ALERT_ARTICLES_PER_EVENT]]
    titles = _fetch_titles(urls)
    cameo = _cameo_names([e.get("eventcode") for e in events])
    actors = _actor_names([c for e in events for c in (e.get("actor1code"), e.get("actor2code"))])
    return {"titles": titles, "linked": linked, "cameo": cameo, "actors": actors}


def digest_items(events, ctx=None):
    """The JSON stored on the log row and rendered in the bell and the e-mail: EVERY event the alert covers (at most
    DIGEST_MAX_ITEMS, which no alert can exceed), most severe first. Each carries all that contributed to it: the headline,
    the domain (never topic/category), what happened (CAMEO type) and who (actors), the harm figures, the place, the event
    and labelling times, the evidence counts, and every linked article with its publisher and link."""
    ctx = ctx or {}
    titles, linked = ctx.get("titles") or {}, ctx.get("linked") or {}
    cameo, actors = ctx.get("cameo") or {}, ctx.get("actors") or {}
    items = []
    for e in events[:DIGEST_MAX_ITEMS]:
        url = e.get("primary_doc")
        dom_id, dom = _domain_of(e.get("category_id"))
        arts = linked.get(e["globaleventid"]) or []
        listed = [{"url": r["url"], "source": service._host(r["url"]), "title": titles.get(r["url"]),
                   "mentioned_at": r["mentiontimedate"].isoformat() if r.get("mentiontimedate") else None}
                  for r in arts[:ALERT_ARTICLES_PER_EVENT]]
        if url and not any(a["url"] == url for a in listed):                   # the article the map shows is always listed
            listed.insert(0, {"url": url, "source": service._host(url), "title": titles.get(url), "mentioned_at": None})
        harm = {"killed": e.get("cas_kill"), "wounded": e.get("cas_wound"), "arrested": e.get("cas_arrest"), "affected": e.get("cas_affect")}
        items.append({
            "globaleventid": e["globaleventid"], "url": url, "source": service._host(url), "title": titles.get(url),
            "place": e.get("fullname"), "country": e.get("countrycode"),
            "domain_id": dom_id, "domain": dom,
            "event_type": cameo.get(str(e.get("eventcode"))) if e.get("eventcode") else None,
            "actor1": actors.get(str(e.get("actor1code"))) or e.get("actor1code") or None,
            "actor2": actors.get(str(e.get("actor2code"))) or e.get("actor2code") or None,
            "goldstein": round(float(e["goldsteinscale"]), 1) if e.get("goldsteinscale") is not None else None,
            "harm": {k: int(v) for k, v in harm.items() if v is not None},
            "band": e["band"], "w": round(float(e.get("w") or 0.0), 3),
            "agreement": round(float(e["label_agreement"]), 3) if e.get("label_agreement") is not None else None,
            "n_articles": e.get("n_articles"), "n_sources": e.get("n_sources"), "n_mentions": e.get("n_mentions"),
            "articles": listed, "n_linked": max(len(arts), len(listed)),
            "also_events": int(e.get("merged_events") or 0),
            "tone": round(float(e["tone_mean"]), 2) if e.get("tone_mean") is not None else None,
            "cell_token": e["cell_token"], "lat": float(e["lat"]), "lon": float(e["lon"]),
            "labelled_at": e["labelled_at"].isoformat() if e.get("labelled_at") else None,
            "event_time": e["dateadded_ts"].isoformat(),
        })
    return items


def next_watermark(rule, cands, now):
    """Advance only over events this tick actually evaluated (resolved, labelled, not in the future); never backwards."""
    seen_up_to = [c["labelled_at"] for c in cands if c.get("labelled_at") is not None and c["labelled_at"] <= now]
    return max([rule["watermark"]] + seen_up_to)


# --- reading the candidate events ------------------------------------------------------------

class AlertTruncated(Exception):
    """More candidate rows than ALERT_CANDIDATE_LIMIT: the tick refuses to advance rather than skip some."""


def _alert_candidates(floor):
    """Map rows (point places, hour_bucket >= floor) merged with the base columns the alert needs. Two statements, one
    swapped table each; events whose base row is missing (a swap landed in between) are dropped for this tick and
    picked up by the next one through the watermark overlap."""
    rows = q_v41(
        "SELECT * FROM (SELECT DISTINCT ON (b.primary_doc, b.loc_key) "
        "       b.globaleventid, b.hour_bucket, b.dateadded_ts, b.countrycode, b.fullname, b.lat, b.lon, b.category_id, b.w, "
        "       b.label_confidence AS map_agreement, b.primary_doc, b.n_articles, b.n_sources, b.n_mentions, b.tone_mean, "
        "       b.eventcode, b.actor1code, b.actor2code, b.goldsteinscale, b.cas_kill, b.cas_wound, b.cas_arrest, b.cas_affect "
        f"  FROM {MAP_TABLE} b "
        " WHERE b.is_point_location AND b.lat IS NOT NULL AND b.lon IS NOT NULL AND b.hour_bucket >= %s "
        f" ORDER BY {ARTICLE_PLACE_ORDER}) x "
        " ORDER BY hour_bucket, globaleventid LIMIT %s", (floor, ALERT_CANDIDATE_LIMIT + 1))
    if len(rows) > ALERT_CANDIDATE_LIMIT:
        raise AlertTruncated(f"more than {ALERT_CANDIDATE_LIMIT} map rows since {floor.isoformat()}")
    gids = sorted({r["globaleventid"] for r in rows})
    base = {}
    for i in range(0, len(gids), 10_000):
        for b in q_v41("SELECT globaleventid, labelled_at, label_agreement FROM tmc.m_event_base "
                       "WHERE globaleventid = ANY(%s)", (gids[i:i + 10_000],)):
            base[b["globaleventid"]] = b
    out = []
    for r in rows:
        b = base.get(r["globaleventid"])
        if b is None:
            continue
        out.append({**r, "labelled_at": b["labelled_at"], "label_agreement": b["label_agreement"]})
    return out


# --- ticking ----------------------------------------------------------------------------------

def _active_rules41(conn=None):
    sql = _S("SELECT r.*, u.name AS user_name, u.email AS user_email FROM @S.rules r "
             "LEFT JOIN alerts.users u ON u.id = r.recipient_user_id WHERE r.active AND r.source = 'v41' ORDER BY r.id")
    if conn is not None:
        return conn.execute(sql).fetchall()
    with _alert_conn() as c:
        return c.execute(sql).fetchall()


def _recipients(rule):
    out, seen = [], set()
    for e in ([rule.get("user_email")] if rule.get("user_email") else []) + list(rule.get("extra_emails") or []):
        if e and e.lower() not in seen:
            seen.add(e.lower())
            out.append(e)
    return out


def _note_stall(now, horizon):
    """Record the start of a stall and write ONE system notice for it (not one per tick)."""
    with _alert_conn() as conn:
        started = conn.execute(_S("UPDATE @S.state SET stalled_since = %s, last_tick_at = %s, "
                                  "last_tick_status = 'stale feed' WHERE id = 1 AND stalled_since IS NULL "
                                  "RETURNING 1"), (now, now)).fetchall()
        if started:
            conn.execute(_S("INSERT INTO @S.log (kind, rule_name, build_horizon, items) "
                            "VALUES ('feed_stalled', 'taxonomy feed stalled', %s, '[]')"), (horizon,))
        else:
            conn.execute(_S("UPDATE @S.state SET last_tick_at = %s, last_tick_status = 'stale feed' WHERE id = 1"),
                         (now,))


def _record_tick(now, status):
    aq("UPDATE @S.state SET last_tick_at = %s, last_tick_status = %s, stalled_since = NULL WHERE id = 1",
       (now, status))


RULE_LOCK_NS = 7304    # per-rule transaction lock: a scheduled check and an instant run of one rule never interleave


def _run_rule(rule, cands, now, horizon, *, dry_run, manual=False, age_from=None):
    """Evaluate one rule and (unless dry_run) commit its whole outcome in one transaction.

    ``manual`` = the owner's instant run: same filters, dedup and cap as a scheduled check, but not limited by the
    rule's creation time or watermark, the cooldown is not applied (it still starts afterwards), and the watermark does
    not move. The digest is a real one (bell notification, e-mail when enabled), marked run_kind='manual'."""
    prefilter = match_rule(rule, cands, now, manual=manual, age_from=age_from)   # `seen` needs the matched ids
    with _alert_conn() as conn:
        if not dry_run:
            conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (RULE_LOCK_NS, rule["id"]))
        gids = [e["globaleventid"] for e in prefilter]
        seen = {r["globaleventid"] for r in conn.execute(
            _S("SELECT globaleventid FROM @S.seen_events WHERE rule_id = %s AND globaleventid = ANY(%s)"),
            (rule["id"], gids)).fetchall()} if gids else set()
        matches = [e for e in prefilter if e["globaleventid"] not in seen]
        keys = sorted({article_key(e.get("primary_doc")) for e in matches} - {""})
        seen_art = {r["article_key"] for r in conn.execute(
            _S("SELECT article_key FROM @S.seen_articles WHERE rule_id = %s AND article_key = ANY(%s)"),
            (rule["id"], keys)).fetchall()} if keys else set()
        matches, merged, repeats = dedupe_articles(matches, seen_art)      # one event per article, none notified before
        cooldowns = {} if manual else {r["cell_token"]: r["last_alert_at"] for r in conn.execute(
            _S("SELECT cell_token, last_alert_at FROM @S.cooldown WHERE rule_id = %s"), (rule["id"],)).fetchall()}
        n24 = conn.execute(
            _S("SELECT count(*) AS n FROM @S.seen_events WHERE rule_id = %s AND outcome = 'alerted' AND seen_at > %s"),
            (rule["id"], now - timedelta(hours=24))).fetchone()["n"]
        included, suppressed, opened = plan_digest(rule, matches, cooldowns, n24, now)
        result = {"rule_id": rule["id"], "matched": len(matches), "included": len(included),
                  "suppressed": {"cooldown": sum(1 for _, r in suppressed if r == "cooldown"),
                                 "cap": sum(1 for _, r in suppressed if r == "cap")},
                  "event_ids": [e["globaleventid"] for e in included],
                  "merged": sum(len(v) for v in merged.values()), "repeats": len(repeats),
                  "watermark_to": next_watermark(rule, cands, now), "log_id": None, "committed": False,
                  "manual": manual}
        if dry_run:
            return result
        log_id, items = None, []
        if included:
            email_status = "pending" if (config.alerts_v41_email_enabled() and _recipients(rule)) else "disabled"
            items = digest_items(included[:DIGEST_MAX_ITEMS], digest_context(included[:DIGEST_MAX_ITEMS]))
            row = conn.execute(
                _S("INSERT INTO @S.log (kind, rule_id, rule_name, tick_at, n_events, n_suppressed, top_band, items, "
                   "build_horizon, email_status, owner_id, owner_name, run_kind) "
                   "VALUES ('digest', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                   "ON CONFLICT (rule_id, tick_at) DO NOTHING RETURNING id"),
                (rule["id"], rule["name"], now, len(included), len(suppressed),
                 max((e["band"] for e in included), key=BAND_RANK.get), Jsonb(items),
                 horizon, email_status, rule.get("owner_id"), rule.get("owner_name"),
                 "manual" if manual else "scheduled")).fetchone()
            if row is None:                       # this exact tick already ran: nothing to add
                conn.rollback()
                result["included"] = 0
                return result
            log_id = row["id"]
        reason_of = {e["globaleventid"]: reason for e, reason in suppressed}
        rows = ([(rule["id"], e["globaleventid"], "alerted", e["labelled_at"], log_id) for e in included]
                + [(rule["id"], e["globaleventid"], reason, e["labelled_at"], log_id) for e, reason in suppressed]
                # the other events of an alerted article ride in the same alert; those of a held-back one are held too
                + [(rule["id"], d["globaleventid"], "merged" if k in {x["globaleventid"] for x in included} else reason_of.get(k, "cap"),
                    d["labelled_at"], log_id) for k, ds in merged.items() for d in ds]
                + [(rule["id"], e["globaleventid"], "duplicate", e["labelled_at"], log_id) for e in repeats])
        art_rows = [(rule["id"], k, log_id) for k in sorted({article_key(e.get("primary_doc")) for e in included} - {""})]
        if art_rows:
            with conn.cursor() as cur:
                cur.executemany(_S("INSERT INTO @S.seen_articles (rule_id, article_key, log_id) VALUES (%s, %s, %s) "
                                   "ON CONFLICT (rule_id, article_key) DO NOTHING"), art_rows)
        if rows:
            with conn.cursor() as cur:
                cur.executemany(_S("INSERT INTO @S.seen_events (rule_id, globaleventid, outcome, labelled_at, log_id) "
                                   "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (rule_id, globaleventid) DO NOTHING"), rows)
        for cell in opened:
            conn.execute(_S("INSERT INTO @S.cooldown (rule_id, cell_token, last_alert_at) VALUES (%s, %s, %s) "
                            "ON CONFLICT (rule_id, cell_token) DO UPDATE SET last_alert_at = EXCLUDED.last_alert_at"),
                         (rule["id"], cell, now))
        if manual:
            conn.execute(_S("UPDATE @S.rules SET last_run_at = %s, last_error = NULL WHERE id = %s"), (now, rule["id"]))
        else:
            conn.execute(_S("UPDATE @S.rules SET watermark = GREATEST(watermark, %s), last_run_at = %s, "
                            "last_error = NULL WHERE id = %s"), (result["watermark_to"], now, rule["id"]))
        conn.commit()
        result.update(log_id=log_id, committed=True)
    if log_id and included:
        result["email"] = _deliver_digest(rule, log_id, items, len(included), len(suppressed), horizon=horizon, manual=manual)
    return result


# --- colour-change ("tier") alerts -----------------------------------------------------------------------------
# A tier rule watches the picked cells' COLOUR exactly as the map draws it: the same query and the same fold the map
# endpoints use (_locations + fold_map: hybrid severity, default label quality, the latest data day, the rule's own
# yellow/red cuts and aggregation mode), so the alert fires exactly when the colour a user sees gets WORSE. No taxonomy
# scope applies (cell colour is never filtered by category). The watched region is the same union as a taxonomy alert's:
# the picked cells PLUS every cell (at the rule's level) that holds an event of a selected country on the data day, so a
# whole country is watched, including cells that only get their first event later (a cell not seen before is taken to
# have been green, once the rule has had its first look). The first look at the region only records its colours (no alert
# on creation); improvements are recorded silently; a worsening fires once per cell, subject to the same per-cell
# cooldown and daily cap as taxonomy alerts, and one digest per rule per run lists the changed cells.

TIER_RANK = {"green": 0, "yellow": 1, "red": 2}
TIER_EVIDENCE_PER_CELL = 100
TIER_EVIDENCE_LIMIT = 60_000


def tier_params(rule, day_iso):
    """The query-parameter dict the map code reads, built from a stored rule (so alert and map cannot drift). A rule with
    selected countries colours the whole world view (a country's cells can straddle any box); a cells-only rule keeps
    the box around its picked cells."""
    p = {"date": [day_iso], "color_mode": ["hybrid"],
         "hybrid_yellow": [str(rule.get("hybrid_yellow", HYBRID_YELLOW_DEFAULT))],
         "hybrid_red": [str(rule.get("hybrid_red", HYBRID_RED_DEFAULT))],
         "agg_mode": [rule.get("agg_mode") or "mean"],
         "agg_critical_min": [str(rule.get("agg_critical_min", 1))],
         "agg_elevated_min": [str(rule.get("agg_elevated_min", 1))]}
    if rule.get("countries"):
        return p
    box = [rule.get(k) for k in ("bbox_n", "bbox_s", "bbox_e", "bbox_w")]
    if any(b is None for b in box):
        box = region.bbox_of_tokens(rule.get("cell_tokens") or [])
    if not box:
        raise ValueError("colour-change rule has no area (re-pick its cells or choose a country)")
    p.update({"n": [str(box[0])], "s": [str(box[1])], "e": [str(box[2])], "w": [str(box[3])]})
    return p


def watched_cells(rule, p):
    """The cell tokens a colour rule watches now: its picked cells UNION every cell (at the rule's level) holding an
    event of a selected country under the same date and quality filters as the map."""
    tokens = set(rule.get("cell_tokens") or [])
    countries = list(rule.get("countries") or [])
    if countries:
        where = ["b.is_point_location", "b.lat IS NOT NULL", "b.lon IS NOT NULL"]
        params = []
        frag, prm = _filter({**p, "countries": countries})
        where += frag
        params += prm
        rows = q_v41(f"SELECT DISTINCT b.lat, b.lon FROM {MAP_TABLE} b WHERE {' AND '.join(where)}", tuple(params))
        level = rule["cell_level"]
        tokens |= {_cell(float(r["lat"]), float(r["lon"]), level).token for r in rows}
    return tokens


def tier_snapshot(rule, day_iso):
    """-> (current {token: tier}, cells {token: map cell}, p). Cells with no events are green, as on the map."""
    p = tier_params(rule, day_iso)
    watched = watched_cells(rule, p)
    rows = _locations(p)
    cells, _points = fold_map(rows, p, rule["cell_level"])
    by_tok = {c["token"]: c for c in cells}
    return {t: (by_tok[t]["tier"] if t in by_tok else "green") for t in sorted(watched)}, by_tok, p


def plan_tier(rule, current, state, cooldowns, n24, now, *, manual=False, baseline=False):
    """Decide what a colour check does. ``current`` {token: tier now}, ``state`` {token: last recorded tier}.
    ``baseline`` = the rule has already had its first look: a cell it has no colour for yet (a country cell that got
    its first event since) was green before, so its first colour can be a worsening.

    -> {"seeds": tokens with no recorded colour yet (baseline only, never an alert),
        "changes": every worsening (token, from, to), worst first,
        "included": the changes that alert, "suppressed": [(token, from, to, 'cooldown'|'cap')],
        "opened": tokens whose cooldown (re)starts}"""
    cool = timedelta(minutes=0 if manual else int(rule.get("cooldown_minutes", RULE_DEFAULTS["cooldown_minutes"])))
    cap_left = max(0, int(rule.get("daily_cap", RULE_DEFAULTS["daily_cap"])) - n24)
    ticked = set(rule.get("severities") or []) & {"yellow", "red"}
    if ticked:          # a cell turning a colour that is not ticked counts as unchanged for this decision (its colour is still recorded by the caller)
        current = {t: (c if (c in ticked or t not in state) else state[t]) for t, c in current.items()}
    seeds, changes = [], []
    for tok in sorted(current):
        prev = state.get(tok)
        if prev is None and baseline:
            prev = "green"
        if prev is None:
            seeds.append(tok)
        elif TIER_RANK[current[tok]] > TIER_RANK[prev]:
            changes.append((tok, prev, current[tok]))
    floor = TIER_RANK[rule.get("min_tier") or "yellow"]            # "Critical only" skips a cell turning merely Elevated (its colour is still recorded)
    changes = [c for c in changes if TIER_RANK[c[2]] >= floor]
    changes.sort(key=lambda c: (-TIER_RANK[c[2]], c[0]))
    included, suppressed, opened = [], [], []
    for tok, prev, cur in changes:
        last = cooldowns.get(tok)
        if not manual and last is not None and now - last < cool:
            suppressed.append((tok, prev, cur, "cooldown"))
        elif cap_left <= 0:
            suppressed.append((tok, prev, cur, "cap"))
        else:
            included.append((tok, prev, cur))
            opened.append(tok)
            cap_left -= 1
    return {"seeds": seeds, "changes": changes, "included": included, "suppressed": suppressed, "opened": opened}


def pick_evidence(rows, rule, targets, per_cell=TIER_EVIDENCE_PER_CELL):
    """The events behind a colour change: for each changed cell the highest-severity map events AT OR ABOVE the colour it
    just reached (red: critical events, yellow: elevated and critical). ``targets`` {token: new tier}."""
    yellow = _f32(rule.get("hybrid_yellow", HYBRID_YELLOW_DEFAULT))
    red = _f32(rule.get("hybrid_red", HYBRID_RED_DEFAULT))
    level = rule["cell_level"]
    by_cell = {}
    for r in rows:
        tok = _cell(float(r["lat"]), float(r["lon"]), level).token
        want = targets.get(tok)
        if want is None or _f32(r.get("w") or 0.0) < (red if want == "red" else yellow):
            continue
        by_cell.setdefault(tok, {})
        by_cell[tok].setdefault(r["globaleventid"], {**r, "cell_token": tok, "band": event_band(r.get("w"), yellow, red)})
    return {tok: sorted(evs.values(), key=lambda e: (-_f32(e.get("w") or 0.0), e["globaleventid"]))[:per_cell]
            for tok, evs in by_cell.items()}


def _tier_evidence(rule, p, targets):
    if not targets:
        return {}
    where = ["b.is_point_location", "b.lat IS NOT NULL", "b.lon IS NOT NULL"]
    params = []
    for frag, prm in (_filter(p), _bbox_filter(p)):
        where += frag
        params += prm
    rows = q_v41("SELECT DISTINCT ON (b.primary_doc, b.loc_key) "
                 "       b.globaleventid, b.dateadded_ts, b.countrycode, b.fullname, b.lat, b.lon, b.category_id, b.w, "
                 "       b.label_confidence AS label_agreement, b.primary_doc, b.n_articles, b.n_sources, "
                 "       b.n_mentions, b.tone_mean, b.eventcode, b.actor1code, b.actor2code, b.goldsteinscale, "
                 "       b.cas_kill, b.cas_wound, b.cas_arrest, b.cas_affect "
                 f"  FROM {MAP_TABLE} b WHERE {' AND '.join(where)} ORDER BY {ARTICLE_PLACE_ORDER} LIMIT {TIER_EVIDENCE_LIMIT}", tuple(params))
    return pick_evidence(rows, rule, targets)


def fresh_evidence(included, evidence, seen_keys):
    """Content never repeats in a colour alert either. ``included`` [(token, from, to)] worst first, ``evidence``
    {token: [events]}, ``seen_keys`` the articles this rule already notified. Each article is listed once (under the
    worst cell that has it) and never again after it was notified. -> (evidence with only new articles,
    [(token, from, to)] of the cells left with NO new article: a colour change nobody has new content for is held back,
    and its colour is not recorded, so it fires when a new article arrives)."""
    used, fresh, stale = set(), {}, []
    for tok, prev, cur in included:
        keep = []
        for e in evidence.get(tok, []):
            key = article_key(e.get("primary_doc")) or f"gid:{e['globaleventid']}"
            if key in seen_keys or key in used:
                continue
            used.add(key)
            keep.append(e)
        if keep:
            fresh[tok] = keep
        else:
            stale.append((tok, prev, cur))
    return fresh, stale


def tier_items(included, by_tok, evidence, ctx):
    """One entry per changed cell (the log row's ``items``): the colour change, the cell's size, a map position and ALL the
    new events behind it with their source details."""
    out = []
    for tok, prev, cur in included:
        c = by_tok.get(tok) or {}
        poly = c.get("poly") or []
        lat = round(sum(a for a, _ in poly) / len(poly), 4) if poly else None
        lon = round(sum(b for _, b in poly) / len(poly), 4) if poly else None
        out.append({"kind": "cell", "cell_token": tok, "tier_from": prev, "tier_to": cur,
                    "n_events": c.get("n"), "sev": c.get("sev"), "critical_count": c.get("critical_count"),
                    "elevated_count": c.get("elevated_count"), "lat": lat, "lon": lon,
                    "events": digest_items(evidence.get(tok, []), ctx)})
    return out


def _run_tier_rule(rule, now, horizon, *, dry_run, manual=False):
    """One colour check of one rule; commits (unless dry_run) the digest, the new recorded colours, the cooldowns."""
    day = _data_max().date().isoformat()
    current, by_tok, p = tier_snapshot(rule, day)
    colours = {t: sum(1 for x in current.values() if x == t) for t in ("red", "yellow", "green")}
    with _alert_conn() as conn:
        if not dry_run:
            conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (RULE_LOCK_NS, rule["id"]))
        state = {r["cell_token"]: r["last_tier"] for r in conn.execute(
            _S("SELECT cell_token, last_tier FROM @S.cell_tier_state WHERE rule_id = %s"), (rule["id"],)).fetchall()}
        cooldowns = {} if manual else {r["cell_token"]: r["last_alert_at"] for r in conn.execute(
            _S("SELECT cell_token, last_alert_at FROM @S.cooldown WHERE rule_id = %s"), (rule["id"],)).fetchall()}
        n24 = int(conn.execute(
            _S("SELECT coalesce(sum(n_events), 0) AS n FROM @S.log WHERE rule_id = %s AND kind = 'digest' "
               "AND alert_type = 'tier' AND triggered_at > %s"), (rule["id"], now - timedelta(hours=24))).fetchone()["n"])
        plan = plan_tier(rule, current, state, cooldowns, n24, now, manual=manual,
                         baseline=rule.get("last_run_at") is not None)
        evidence, held = {}, set()
        if plan["included"]:
            evidence = _tier_evidence(rule, p, {t: b for t, _a, b in plan["included"]})
            keys = sorted({article_key(e.get("primary_doc")) for evs in evidence.values() for e in evs} - {""})
            seen_art = {r["article_key"] for r in conn.execute(
                _S("SELECT article_key FROM @S.seen_articles WHERE rule_id = %s AND article_key = ANY(%s)"),
                (rule["id"], keys)).fetchall()} if keys else set()
            evidence, stale = fresh_evidence(plan["included"], evidence, seen_art)
            if stale:
                held = {t for t, _a, _b in stale}
                plan["included"] = [c for c in plan["included"] if c[0] not in held]
                plan["opened"] = [t for t in plan["opened"] if t not in held]
                plan["suppressed"] = plan["suppressed"] + [(t, a, b, "no_new_articles") for t, a, b in stale]
        result = {"rule_id": rule["id"], "alert_type": "tier", "matched": len(plan["changes"]),
                  "included": len(plan["included"]),
                  "suppressed": {"cooldown": sum(1 for *_, r in plan["suppressed"] if r == "cooldown"),
                                 "cap": sum(1 for *_, r in plan["suppressed"] if r == "cap"),
                                 "no_new_articles": sum(1 for *_, r in plan["suppressed"] if r == "no_new_articles")},
                  "seeded": len(plan["seeds"]), "cells": len(current), "colours": colours, "data_day": day,
                  "changes": [{"cell_token": t, "from": a, "to": b} for t, a, b in plan["included"]],
                  "log_id": None, "committed": False, "manual": manual}
        if dry_run:
            return result
        log_id, items = None, []
        if plan["included"]:
            ctx = digest_context([e for evs in evidence.values() for e in evs])
            items = tier_items(plan["included"], by_tok, evidence, ctx)
            email_status = "pending" if (config.alerts_v41_email_enabled() and _recipients(rule)) else "disabled"
            row = conn.execute(
                _S("INSERT INTO @S.log (kind, rule_id, rule_name, tick_at, n_events, n_suppressed, top_band, items, "
                   "build_horizon, email_status, owner_id, owner_name, run_kind, alert_type) "
                   "VALUES ('digest', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'tier') "
                   "ON CONFLICT (rule_id, tick_at) DO NOTHING RETURNING id"),
                (rule["id"], rule["name"], now, len(plan["included"]), len(plan["suppressed"]),
                 max((b for _t, _a, b in plan["included"]), key=TIER_RANK.get), Jsonb(items), horizon, email_status,
                 rule.get("owner_id"), rule.get("owner_name"), "manual" if manual else "scheduled")).fetchone()
            if row is None:                       # this exact run already happened
                conn.rollback()
                result["included"] = 0
                return result
            log_id = row["id"]
        with conn.cursor() as cur:
            cur.executemany(_S("INSERT INTO @S.cell_tier_state (rule_id, cell_token, last_tier, data_day) "
                               "VALUES (%s, %s, %s, %s) ON CONFLICT (rule_id, cell_token) DO UPDATE SET "
                               "last_tier = EXCLUDED.last_tier, data_day = EXCLUDED.data_day, updated_at = now()"),
                            [(rule["id"], t, c, day) for t, c in current.items() if t not in held])   # a held change keeps its old colour
        art_rows = [(rule["id"], k, log_id) for k in sorted({article_key(e.get("primary_doc")) for evs in evidence.values() for e in evs} - {""})]
        if log_id and art_rows:
            with conn.cursor() as cur:
                cur.executemany(_S("INSERT INTO @S.seen_articles (rule_id, article_key, log_id) VALUES (%s, %s, %s) "
                                   "ON CONFLICT (rule_id, article_key) DO NOTHING"), art_rows)
        for tok in plan["opened"]:
            conn.execute(_S("INSERT INTO @S.cooldown (rule_id, cell_token, last_alert_at) VALUES (%s, %s, %s) "
                            "ON CONFLICT (rule_id, cell_token) DO UPDATE SET last_alert_at = EXCLUDED.last_alert_at"),
                         (rule["id"], tok, now))
        conn.execute(_S("UPDATE @S.rules SET last_run_at = %s, last_error = NULL WHERE id = %s"), (now, rule["id"]))
        conn.commit()
        result.update(log_id=log_id, committed=True)
    if log_id and items:
        result["email"] = _deliver_digest(rule, log_id, items, len(items), len(plan["suppressed"]), horizon=horizon,
                                          manual=manual)
    return result


def alert_tick(now=None, *, dry_run=False, rules=None):
    """One poll tick over every active rule. ``dry_run`` evaluates exactly the same way but writes nothing."""
    now = now or datetime.now(timezone.utc)
    out = {"at": now.isoformat(), "dry_run": dry_run, "skipped": None, "rules": {}, "errors": {}}
    rules = _active_rules41() if rules is None else rules
    if not rules:
        out["skipped"] = "no active rules"
        return out
    try:
        info = _build_info(force=True)
    except TaxonomyUnavailable:
        out["skipped"] = "taxonomy data unavailable"
        return out
    horizon = info["horizon"]
    if horizon is None or now - horizon > timedelta(hours=STALE_AFTER_HOURS):
        out["skipped"] = "stale feed"
        if not dry_run:
            _note_stall(now, horizon)
        return out
    cands = []
    if any(r.get("alert_type", "event") != "tier" for r in rules):          # tier rules read the map themselves
        floor = (now - timedelta(hours=config.alerts_v41_max_event_age_hours())).replace(minute=0, second=0, microsecond=0)
        try:
            cands = _alert_candidates(floor)
        except AlertTruncated as exc:
            out["skipped"] = f"truncated: {exc}"
            return out
    for rule in rules:
        try:
            if rule.get("alert_type") == "tier":
                out["rules"][rule["id"]] = _run_tier_rule(rule, now, horizon, dry_run=dry_run)
            else:
                out["rules"][rule["id"]] = _run_rule(rule, cands, now, horizon, dry_run=dry_run)
        except Exception as exc:                    # one broken rule must not stop the others; nothing advanced for it
            logger.warning("v41 alert rule %s failed: %r", rule.get("id"), exc)
            out["errors"][rule.get("id")] = repr(exc)[:300]
            if not dry_run:
                try:
                    aq("UPDATE @S.rules SET last_error = %s, last_run_at = %s WHERE id = %s",
                       (repr(exc)[:500], now, rule["id"]))
                except Exception:
                    logger.exception("v41 alert: could not record the error for rule %s", rule.get("id"))
    if not dry_run:
        _record_tick(now, "ok" if not out["errors"] else "errors")
    return out


def interval_due(rule, now):
    """A time-interval rule is evaluated (and its digest delivered) when its interval has passed since its last evaluation."""
    if rule.get("delivery_mode") != "interval":
        return False
    last = rule.get("last_run_at")
    return last is None or now - last >= timedelta(minutes=int(rule.get("interval_minutes") or MAX_INTERVAL_MINUTES))


def tick_if_new_data(now=None):
    """The poller's decision: alerts are created when NEW DATA IS PUBLISHED, not on a timer.

    A build of the map data (tmc.m_build_log, swapped in atomically) is what the UI shows, so the rules are evaluated
    once per build, right after it lands (the poller only has to notice it: a one-row read). Rules that never ran (just
    created, or just edited) are evaluated at once so their first look is taken before the next build changes things.
    A build that could not be evaluated is retried after ALERT_RETRY_MINUTES; a stale feed is retried every poll."""
    now = now or datetime.now(timezone.utc)
    try:
        info = _build_info(force=True)
    except TaxonomyUnavailable:
        return {"skipped": "taxonomy data unavailable"}
    built = info["built_at"]
    st = aq("SELECT last_build_at, retry_after FROM @S.state WHERE id = 1")[0]
    if st["last_build_at"] is not None and built <= st["last_build_at"]:
        # no new data: only rules that never ran (a first look) and time-interval rules whose interval is up
        fresh = [r for r in _active_rules41() if r.get("last_run_at") is None or interval_due(r, now)]
        if not fresh:
            return {"skipped": "no new data", "build": built.isoformat()}
        logger.info("v41 alerts: first look / interval due for %d rule(s)", len(fresh))
        out = alert_tick(now, rules=fresh)
        out["build"] = built.isoformat()
        return out
    if st["retry_after"] is not None and now < st["retry_after"]:
        return {"skipped": "retry later", "build": built.isoformat(), "retry_after": st["retry_after"].isoformat()}
    logger.info("v41 alerts: new data published (build %s): evaluating the rules", built.isoformat())
    # new data: instant rules run; a time-interval rule runs only when its interval is up (what is found in between waits for it)
    out = alert_tick(now, rules=[r for r in _active_rules41() if r.get("delivery_mode") != "interval" or r.get("last_run_at") is None or interval_due(r, now)])
    out["build"] = built.isoformat()
    if out["skipped"] in (None, "no active rules") and not out["errors"]:
        aq("UPDATE @S.state SET last_build_at = %s, retry_after = NULL WHERE id = 1", (built,))
    elif out["skipped"] != "stale feed":
        aq("UPDATE @S.state SET retry_after = %s WHERE id = 1", (now + timedelta(minutes=ALERT_RETRY_MINUTES),))
    return out


def check_all_v41():
    """The poller's tick under its own advisory lock; a second process (or a second poller) skips."""
    with psycopg.connect(service._dsn(), autocommit=True) as lock_conn:
        if not lock_conn.execute("SELECT pg_try_advisory_lock(%s, %s)", ALERT_LOCK).fetchone()[0]:
            logger.debug("v41 alert poller: another process holds the lock; skipping this tick")
            return None
        return tick_if_new_data()


def poller_v41_loop(interval=ALERT_TICK_SECONDS):
    while True:
        try:
            check_all_v41()
        except Exception as exc:
            logger.warning("v41 alert poller error: %r", exc)
        time.sleep(interval)


# --- delivery ----------------------------------------------------------------------------------

def _ist(iso):
    """'2026-10-10T06:00:00+00:00' -> '10/10/2026 11:30 IST' (platform format: dd/mm/yyyy, 24-hour, zone label); '' when unknown."""
    try:
        return service._to_ist(service._parse_iso(iso)) or ""
    except (TypeError, ValueError):
        return ""


def _evidence(i):
    bits = [f"severity {i['band']} (w {i['w']})"]
    if i.get("agreement") is not None:
        bits.append(f"label agreement {i['agreement']}")
    if i.get("n_articles") is not None:
        bits.append(f"{i['n_articles']} article{'s' if i['n_articles'] != 1 else ''}")
    if i.get("n_sources") is not None:
        bits.append(f"{i['n_sources']} source{'s' if i['n_sources'] != 1 else ''}")
    if i.get("n_mentions") is not None:
        bits.append(f"{i['n_mentions']} mention{'s' if i['n_mentions'] != 1 else ''}")
    return " · ".join(bits)


def _domain_line(i):
    """The domain only (never topic / sub-topic / category). Older log rows only carry a category id: its domain prefix."""
    dom_id, dom = i.get("domain_id"), i.get("domain")
    if not dom_id and i.get("category_id"):
        dom_id, dom = _domain_of(i["category_id"])
    return " · ".join(x for x in (dom_id, dom) if x) or "unknown"


def _what_line(i):
    who = " → ".join(x for x in (i.get("actor1"), i.get("actor2")) if x)
    return " · ".join(x for x in (i.get("event_type"), who) if x)


def _harm_line(i):
    h = i.get("harm") or {}
    return " · ".join(f"{k} {v}" for k, v in h.items())


def _extra_line(i):
    bits = []
    if i.get("goldstein") is not None:
        bits.append(f"Goldstein {i['goldstein']}")
    if i.get("tone") is not None:
        bits.append(f"tone {i['tone']}")
    return " · ".join(bits)


def _articles_of(i):
    """The articles linked to the event, each {url, source, title, mentioned_at}; the event's own article at least."""
    arts = list(i.get("articles") or [])
    if not arts and i.get("url"):
        arts = [{"url": i["url"], "source": i.get("source"), "title": i.get("title"), "mentioned_at": None}]
    return arts


def _event_title(i):
    return i.get("title") or i.get("event_type") or _domain_line(i)


def _event_plain(i, indent="   "):
    """Plain-text block with EVERYTHING that contributed to one event (shared by taxonomy and colour-change e-mails)."""
    where = ", ".join(x for x in (i.get("place"), i.get("country")) if x)
    L = []
    if i.get("title"):
        L.append(f"Headline: {i['title']}")
    L.append(f"Domain:   {_domain_line(i)}")
    if _what_line(i):
        L.append(f"What:     {_what_line(i)}")
    L.append(f"Where:    {where or 'unknown'}")
    when = f"event {_ist(i['event_time'])}" + (f" · labelled {_ist(i['labelled_at'])}" if i.get("labelled_at") else "")
    L.append(f"When:     {when}")
    if _harm_line(i):
        L.append(f"Harm:     {_harm_line(i)}")
    if _extra_line(i):
        L.append(f"Context:  {_extra_line(i)}")
    L.append(f"Evidence: {_evidence(i)}")
    arts = _articles_of(i)
    total = max(int(i.get("n_linked") or 0), len(arts))
    L.append(f"Articles: {total} linked" + (f" ({len(arts)} listed)" if total > len(arts) else ""))
    for a in arts:
        t = f" — {a['title']}" if a.get("title") else ""
        L.append(f"  - {a.get('source') or 'unknown'}{t}\n    {a.get('url') or 'no link'}"
                 + (f"  [{_ist(a['mentioned_at'])}]" if a.get("mentioned_at") else ""))
    if i.get("also_events"):
        L.append(f"Also: {i['also_events']} other event{'s' if i['also_events'] != 1 else ''} from the same article are part of this alert")
    return [indent + ln for x in L for ln in x.split("\n")]


def _event_html(i):
    where = ", ".join(x for x in (i.get("place"), i.get("country")) if x)
    esc = html.escape
    rows = [("Domain", esc(_domain_line(i)))]
    if _what_line(i):
        rows.append(("What", esc(_what_line(i))))
    rows.append(("Where", esc(where or "unknown")))
    rows.append(("When", esc(f"event {_ist(i['event_time'])}" + (f" · labelled {_ist(i['labelled_at'])}" if i.get("labelled_at") else ""))))
    if _harm_line(i):
        rows.append(("Harm", esc(_harm_line(i))))
    if _extra_line(i):
        rows.append(("Context", esc(_extra_line(i))))
    rows.append(("Evidence", esc(_evidence(i))))
    arts = _articles_of(i)
    total = max(int(i.get("n_linked") or 0), len(arts))
    lis = "".join(
        "<li>" + (f"<b>{esc(a['title'])}</b> — " if a.get("title") else "")
        + (f'<a href="{esc(a["url"], quote=True)}">{esc(a.get("source") or a["url"])}</a>' if a.get("url") else esc(a.get("source") or "unknown"))
        + (f" <span style='color:#777'>{esc(_ist(a['mentioned_at']))}</span>" if a.get("mentioned_at") else "") + "</li>"
        for a in arts)
    rows.append((f"Articles ({total} linked" + (f", {len(arts)} listed" if total > len(arts) else "") + ")", f"<ul style='margin:2px 0 0 16px;padding:0'>{lis}</ul>"))
    if i.get("also_events"):
        rows.append(("Also", esc(f"{i['also_events']} other event{'s' if i['also_events'] != 1 else ''} from the same article are part of this alert")))
    cells = "".join(f"<tr><td style='padding:1px 10px 1px 0;color:#555;vertical-align:top;white-space:nowrap'>{k}</td><td>{v}</td></tr>" for k, v in rows)
    return f"<table style='font:13px sans-serif;border-collapse:collapse'>{cells}</table>"


def region_text(rule, names=None):
    """'India (whole country) + 3 grid cells outside' -- the same wording as the alert form."""
    names = names or {}
    countries = list(rule.get("countries") or [])
    cells = len(rule.get("cell_tokens") or [])
    parts = []
    if countries:
        label = " + ".join(names.get(c, c) for c in countries) if len(countries) <= 2 else f"{len(countries)} countries"
        parts.append(f"{label} (whole {'country' if len(countries) == 1 else 'countries'})")
    if cells:
        parts.append(f"{cells} grid cell{'s' if cells != 1 else ''}{' outside' if countries else ''}")
    return " + ".join(parts) or "no region"


def _rule_facts(rule, horizon, manual, log_id, names):
    """The lines every alert mail starts with: who set it, what it watches, how it decides, which data it saw."""
    who = rule.get("owner_name") or rule.get("user_name") or ""
    tier = rule.get("alert_type") == "tier"
    if rule.get("source") == "evg":
        lanes = ", ".join(rule.get("lanes") or []) or "GDELT, Trusted, SATP"
        sevs = [x for x in ("red", "yellow", "green") if x in (rule.get("severities") or [])]
        names = {"red": "Critical", "yellow": "Elevated", "green": "Normal"}
        if tier:
            floor = ", ".join(names[x] for x in sevs if x != "green") or ("Critical" if rule.get("min_tier") == "red" else "Elevated, Critical")
            kind = [("Type", "Grid instability (all sources): a grid cell of the region turned a worse colour (Normal -> Elevated -> Critical)"),
                    ("Alerts when", f"a cell turns {floor}")]
        else:
            sev = ", ".join(names[x] for x in sevs) or {1: "Normal, Elevated, Critical", 3: "Elevated, Critical"}.get(rule.get("min_level") or 4, "Critical")
            kind = [("Type", "Taxonomy (all sources): new events, and events that became more severe"), ("Severity", sev)]
        mins = rule.get("interval_minutes") or 0
        delivery = f"every {mins // 60} h {mins % 60} min" if rule.get("delivery_mode") == "interval" and mins else "instant (as soon as the pipeline finds them)"
        kind.append(("Delivery", delivery))
        return [("Alert", rule["name"] + (f" (set by {who})" if who else "")), *kind, ("Region", region_text(rule, names)),
                ("Sources", lanes), ("Data as of", _ist(horizon.isoformat()) if horizon else "unknown"),
                ("Run", ("instant run (requested by the owner)" if manual else "scheduled: the pipeline finished a new run") + (f" · notification #{log_id}" if log_id else ""))]
    facts = [("Alert", rule["name"] + (f" (set by {who})" if who else "")),
             ("Type", "Grid instability: a grid cell of the region turned a worse colour (Normal -> Elevated -> Critical)" if tier
              else "Taxonomy: new events in the region"),
             ("Region", region_text(rule, names))]
    names = {"red": "Critical", "yellow": "Elevated", "green": "Normal"}
    ticked = ", ".join(names[x] for x in ("red", "yellow", "green") if x in (rule.get("severities") or []))
    if not tier:
        facts.append(("Severity", f"{ticked or {'green': 'normal, elevated and critical (every event)', 'yellow': 'elevated and critical'}.get(rule.get('min_band'), 'critical only') }; label agreement "
                                   f">= {rule.get('min_agreement', RULE_MIN_AGREEMENT_FLOOR)}"))
    else:
        facts.append(("Alerts when", f"a cell turns {ticked}" if ticked else ("a cell turns Critical" if rule.get("min_tier") == "red" else "a cell turns Elevated or Critical")))
    mins = rule.get("interval_minutes") or 0
    facts.append(("Delivery", f"every {mins // 60} h {mins % 60} min" if rule.get("delivery_mode") == "interval" and mins else "instant (as soon as new data is published)"))
    facts.append(("Data as of", _ist(horizon.isoformat()) if horizon else "unknown"))
    facts.append(("Run", ("instant run (requested by the owner)" if manual else "scheduled: new data was published")
                  + (f" · notification #{log_id}" if log_id else "")))
    return facts


def _held_text(n_suppressed):
    return f"{n_suppressed} more held back by the cooldown / daily cap" if n_suppressed else ""


def _tier_email(rule, items, n_cells, n_suppressed, *, horizon=None, manual=False, log_id=None, names=None):
    """(subject, plain, html) for a colour-change digest: each changed cell, its old and new colour, and ALL the new events
    behind the new colour with everything that contributed to them."""
    facts = _rule_facts(rule, horizon, manual, log_id, names)
    n_events = sum(len(c.get("events", [])) for c in items)
    headline = (f"{n_cells} cell{'s' if n_cells != 1 else ''} got worse, {n_events} new event{'s' if n_events != 1 else ''} behind"
                + (f"; {_held_text(n_suppressed)}" if n_suppressed else ""))
    plain = [f"Colour-change alert: {headline}", ""] + [f"{k + ':':<11}{v}" for k, v in facts] + [""]
    rows = []
    for n, c in enumerate(items, 1):
        size = f"{c['n_events']} events in the cell today" if c.get("n_events") is not None else ""
        plain.append(f"{n}. Cell {c['cell_token']} (S2 level {rule['cell_level']}): {c['tier_from']} -> {c['tier_to'].upper()}"
                     + (f"   [{size}]" if size else ""))
        body = []
        for k, e in enumerate(c.get("events", []), 1):
            plain.append(f"   {n}.{k} [{e['band'].upper()}] {_event_title(e)}")
            plain += _event_plain(e, "       ")
            plain.append("")
            body.append(f"<div style='margin:8px 0;padding-left:8px;border-left:3px solid "
                        f"{'#c0392b' if e['band'] == 'red' else '#b7791f'}'><b>{html.escape(_event_title(e))}</b>{_event_html(e)}</div>")
        rows.append(f"<h4 style='margin:14px 0 2px'>{n}. Cell {html.escape(c['cell_token'])}: {html.escape(c['tier_from'])} → "
                    f"<span style='color:{'#c0392b' if c['tier_to'] == 'red' else '#b7791f'}'>{html.escape(c['tier_to'].upper())}</span>"
                    f"{f' ({html.escape(size)})' if size else ''}</h4>{''.join(body)}")
    plain.append("Sent by the Fortress S2 Grid alerts.")
    fact_html = "".join(f"<tr><td style='padding:1px 10px 1px 0;color:#555'>{html.escape(k)}</td><td>{html.escape(v)}</td></tr>" for k, v in facts)
    body_html = (f"<p><b>Colour-change alert:</b> {html.escape(headline)}</p><table style='font:13px sans-serif'>{fact_html}</table>"
                 + "".join(rows))
    return f"[S2 colour change] {n_cells} cell{'s' if n_cells != 1 else ''} got worse: {rule['name']}", "\n".join(plain), body_html


def _digest_email(rule, items, n_events, n_suppressed, *, horizon=None, manual=False, log_id=None, names=None):
    """(subject, plain text, html) for one digest. EVERY event the alert covers is listed with all that contributed to it:
    headline, domain, what/who, place, event and labelling time (IST), harm figures, evidence, and every linked article
    with its publisher and link. Content already notified is never listed again (see dedupe_articles)."""
    if rule.get("alert_type") == "tier":
        return _tier_email(rule, items, n_events, n_suppressed, horizon=horizon, manual=manual, log_id=log_id, names=names)
    facts = _rule_facts(rule, horizon, manual, log_id, names)
    headline = f"{n_events} new event{'s' if n_events != 1 else ''}" + (f"; {_held_text(n_suppressed)}" if n_suppressed else "")
    plain = [f"Alert: {headline}", ""] + [f"{k + ':':<11}{v}" for k, v in facts] + [""]
    rows = []
    for n, i in enumerate(items, 1):
        plain.append(f"{n}. [{i['band'].upper()}] {_event_title(i)}")
        plain += _event_plain(i)
        plain.append("")
        rows.append(f"<div style='margin:10px 0;padding-left:8px;border-left:3px solid "
                    f"{'#c0392b' if i['band'] == 'red' else '#b7791f'}'><b style='color:{'#c0392b' if i['band'] == 'red' else '#b7791f'}'>"
                    f"{n}. {i['band'].upper()}</b> <b>{html.escape(_event_title(i))}</b>{_event_html(i)}</div>")
    if n_events > len(items):
        plain.append(f"(+{n_events - len(items)} more not listed)")
    plain.append("Sent by the Fortress S2 Grid alerts.")
    fact_html = "".join(f"<tr><td style='padding:1px 10px 1px 0;color:#555'>{html.escape(k)}</td><td>{html.escape(v)}</td></tr>" for k, v in facts)
    body_html = (f"<p><b>Alert:</b> {html.escape(headline)}</p><table style='font:13px sans-serif'>{fact_html}</table>"
                 + "".join(rows)
                 + (f"<p>(+{n_events - len(items)} more not listed)</p>" if n_events > len(items) else ""))
    return f"[S2 alert] {n_events} new event{'s' if n_events != 1 else ''}: {rule['name']}", "\n".join(plain), body_html


def _deliver_digest(rule, log_id, items, n_events, n_suppressed, *, horizon=None, manual=False):
    """One e-mail per rule per run, after the commit. Best effort: the bell row exists either way. No retry here --
    delivery failures (and the legacy SMTP's own problems) are handled separately, by design."""
    status, error = "disabled", None
    to = _recipients(rule)
    if config.alerts_v41_email_enabled() and to:
        try:
            cfg = config.smtp_config()
            if cfg is None:
                status = "no_smtp"
            else:
                subject, plain, body_html = _digest_email(rule, items, n_events, n_suppressed, horizon=horizon,
                                                          manual=manual, log_id=log_id, names=({} if rule.get("source") == "evg" else _country_names()))
                msg = EmailMessage()
                msg["Subject"], msg["From"], msg["To"] = subject, cfg["from"], ", ".join(to)
                msg.set_content(plain)
                msg.add_alternative(body_html, subtype="html")
                with smtplib.SMTP(cfg["host"], cfg["port"], timeout=10) as s:
                    s.starttls()
                    if cfg["user"]:
                        s.login(cfg["user"], cfg["password"])
                    s.send_message(msg)
                status = "sent"
        except Exception as exc:
            status, error = "failed", str(exc)[:500]
    elif config.alerts_v41_email_enabled():
        status = "no_recipient"
    aq("UPDATE @S.log SET email_status = %s, email_error = %s WHERE id = %s", (status, error, log_id))
    return {"status": status, "error": error, "recipients": len(to)}


# --- API (all under /api/alerts41/*, registered only when S2_ALERTS_V41=true) -------------------
# Every handler receives the signed-in user (main.py passes it). Ownership: a rule belongs to the account that set it.
# A normal user sees, edits, runs and deletes only their own rules and gets notifications only for them; an admin sees
# everybody's (and can switch to "mine only"). Notifications are the log rows whose owner is the viewer.

DISABLED = {"error": "taxonomy alerts are disabled (S2_ALERTS_V41 is not true)"}
MANUAL_WINDOW_HOURS = 24      # an instant run looks at the latest 24 h of AVAILABLE data (relative to the feed horizon)


def _alerts_only(fn):
    def wrapper(arg, user=None):
        if not config.alerts_v41_enabled():
            return dict(DISABLED)
        return fn(arg, user)
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _is_admin(user):
    return (user or {}).get("role") == "admin"


def _uid(user):
    raw = (user or {}).get("id")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _display_name(user):
    return (((user or {}).get("full_name") or (user or {}).get("username") or "").strip()) or None


def _view_scope(p, user):
    """'all' only for an admin who has not asked for 'mine'; everyone else is always 'mine'."""
    asked = ((p or {}).get("scope") or [""])[0] if isinstance((p or {}).get("scope"), list) else (p or {}).get("scope")
    return "all" if _is_admin(user) and asked != "mine" else "mine"


def _can_touch(rule, user):
    return _is_admin(user) or (rule.get("owner_id") is not None and rule.get("owner_id") == _uid(user))


def _load_rule(rid):
    rows = aq("SELECT r.*, u.name AS user_name, u.email AS user_email FROM @S.rules r "
              "LEFT JOIN alerts.users u ON u.id = r.recipient_user_id WHERE r.id = %s", (rid,))
    return rows[0] if rows else None


def _rule_for(body, user):
    """(rule, None) when the rule exists and the caller may act on it, else (None, error)."""
    rid = (body or {}).get("id")
    if not isinstance(rid, int) or isinstance(rid, bool):
        return None, "rule id required"
    rule = _load_rule(rid)
    if rule is None:
        return None, "rule not found"
    if not _can_touch(rule, user):
        return None, "this alert belongs to another user"
    return rule, None


def _num(raw, default, lo, hi, cast=float):
    if raw is None or raw == "":
        return default
    try:
        v = cast(raw)
    except (TypeError, ValueError):
        return None
    return v if lo <= v <= hi else None


def _country_names():
    """{country code: the pipeline's name for it} (tmc.m_geo_metrics), per build; empty when it cannot be read."""
    try:
        return _scalar_cached("country_names", lambda: {r["geo_key"]: r["name"] for r in q_v41(
            "SELECT geo_key, name FROM tmc.m_geo_metrics WHERE grain = 'country'")})
    except Exception:                                     # normalising is an optimisation: never block saving a rule
        logger.warning("v41 alerts: country names unavailable; cells are not matched against country outlines")
        return {}


def validate_rule(body, force_type=None, country_names=None):
    """-> (clean dict, None) or (None, error message). Pure apart from the tree lookup.

    ``alert_type`` 'event' = taxonomy alert (taxa / severity apply); 'tier' = colour change (carries the map's
    aggregation settings, no taxonomy). BOTH watch the same region: whole ``countries`` UNION the picked ``cell_tokens``
    (at least one of the two). Picked cells that lie entirely inside a selected country are dropped (the country covers
    them): ``country_names`` {code: pipeline name} lets the outlines be matched; ``clean['dropped_cells']`` says how many.
    The area box of the kept cells is computed here, never taken from the client.
    ``force_type`` is used by an edit: a rule's type never changes."""
    atype = force_type or (body.get("alert_type") if body.get("alert_type") in ("event", "tier") else "event")
    nodes = _tree()["nodes"]
    taxa = [str(t).strip() for t in (body.get("taxa") or [])] if atype == "event" else []
    bad = [t for t in taxa if not (TAXA_RE.match(t) and t in nodes)]
    if bad:
        return None, f"unknown taxonomy code(s): {', '.join(bad[:5])}"
    countries = list(dict.fromkeys(c for c in (body.get("countries") or []) if isinstance(c, str) and re.fullmatch(r"[A-Z]{1,2}", c)))
    level = body.get("cell_level")
    if not isinstance(level, int) or isinstance(level, bool) or not 0 <= level <= 30:
        return None, "invalid cell level"
    tokens = list(dict.fromkeys(t for t in (body.get("cell_tokens") or []) if isinstance(t, str) and service.CELL_TOKEN_RE.fullmatch(t)))
    if not tokens and not countries:
        return None, "choose at least one country or select at least one grid cell on the map"
    if len(tokens) > MAX_RULE_CELLS:
        return None, f"too many cells (max {MAX_RULE_CELLS})"
    for t in tokens:                    # real S2 cells, all at the rule's level (the geometry below needs both)
        try:
            if s2.cell_from_token(t).level != level:
                return None, f"every cell must be at S2 level {level}"
        except ValueError:
            return None, "invalid grid cell"
    kept, dropped = region.normalise_region(countries, tokens, country_names)
    tokens = kept
    sev_in = body.get("severities")
    severities = []
    if sev_in is not None:                                  # the ticked severities (Critical = red, Elevated = yellow, Normal = green)
        allowed = ("red", "yellow") if atype == "tier" else ("red", "yellow", "green")
        severities = [x for x in allowed if x in (sev_in or [])]
        if not severities or any(x not in ("red", "yellow", "green") for x in (sev_in or [])):
            return None, "tick at least one severity (Critical, Elevated" + ("" if atype == "tier" else ", Normal") + ")"
        body = {**body, "min_band": "green" if "green" in severities else "yellow" if "yellow" in severities else "red",
                "min_tier": "yellow" if "yellow" in severities else "red"}
    mode = body.get("delivery_mode") or "instant"
    if mode not in ("instant", "interval"):
        return None, "delivery_mode must be 'instant' or 'interval'"
    interval = None
    if mode == "interval":
        interval = body.get("interval_minutes")
        if not isinstance(interval, int) or isinstance(interval, bool) or not MIN_INTERVAL_MINUTES <= interval <= MAX_INTERVAL_MINUTES:
            return None, f"choose how often to be told: {MIN_INTERVAL_MINUTES} minute to {MAX_INTERVAL_MINUTES // 60} hours"
    band = body.get("min_band") or RULE_DEFAULTS["min_band"]
    if band not in RULE_BANDS:
        return None, "min_band must be 'green' (all), 'yellow' (elevated and up) or 'red' (critical only)"
    tier_floor = body.get("min_tier") or "yellow"
    if tier_floor not in TIER_FLOORS:
        return None, "min_tier must be 'yellow' (elevated and critical) or 'red' (critical only)"
    agreement = _num(body.get("min_agreement"), RULE_DEFAULTS["min_agreement"], RULE_MIN_AGREEMENT_FLOOR, 1.0)
    cooldown = _num(body.get("cooldown_minutes"), RULE_DEFAULTS["cooldown_minutes"], 0, 10080, int)
    cap = _num(body.get("daily_cap"), RULE_DEFAULTS["daily_cap"], 1, 500, int)
    if None in (agreement, cooldown, cap):
        return None, (f"min_agreement must be {RULE_MIN_AGREEMENT_FLOOR}-1, cooldown_minutes 0-10080, daily_cap 1-500")
    yellow = _hybrid_bound(body.get("hybrid_yellow"), HYBRID_YELLOW_DEFAULT)
    red = _hybrid_bound(body.get("hybrid_red"), HYBRID_RED_DEFAULT)
    if yellow >= red:
        yellow, red = HYBRID_YELLOW_DEFAULT, HYBRID_RED_DEFAULT
    extra, seen = [], set()
    for item in (body.get("extra_emails") or [])[:MAX_EXTRA_EMAILS]:
        e = str(item or "").strip().lower()
        if not e or e in seen:
            continue
        if not service.EMAIL_RE.fullmatch(e):
            return None, f"{e!r} is not a valid email address"
        seen.add(e)
        extra.append(e)
    user_id = body.get("recipient_user_id")
    if user_id is not None and (not isinstance(user_id, int) or isinstance(user_id, bool)):
        return None, "choose a valid user"
    if user_id is None and not extra:
        return None, "choose a recipient"
    bn, bs, be, bw = region.bbox_of_tokens(tokens) or (None, None, None, None)
    agg_mode = body.get("agg_mode") if body.get("agg_mode") in service.AGG_MODES else service.DEFAULT_AGG_MODE
    agg_critical = service._agg_count_bound(body.get("agg_critical_min"), service.AGG_CRITICAL_MIN_DEFAULT)
    agg_elevated = service._agg_count_bound(body.get("agg_elevated_min"), service.AGG_ELEVATED_MIN_DEFAULT)
    name = (str(body.get("name") or "").strip() or ("colour-change alert" if atype == "tier" else "taxonomy alert"))[:200]
    return {"alert_type": atype, "agg_mode": agg_mode, "agg_critical_min": agg_critical, "agg_elevated_min": agg_elevated,
            "name": name, "taxa": taxa, "countries": countries, "cell_level": level, "cell_tokens": tokens,
            "min_band": band, "min_tier": tier_floor, "severities": severities, "delivery_mode": mode, "interval_minutes": interval, "min_agreement": agreement, "cooldown_minutes": cooldown, "daily_cap": cap,
            "hybrid_yellow": yellow, "hybrid_red": red, "recipient_user_id": user_id, "extra_emails": extra,
            "bbox": (bn, bs, be, bw), "dropped_cells": len(dropped)}, None


def _check_recipient(clean):
    if clean["recipient_user_id"] is not None and not aq(
            "SELECT 1 FROM alerts.users WHERE id = %s", (clean["recipient_user_id"],)):
        return "choose a valid user"
    return None


def scope_changed(rule, clean):
    """True when an edit changes WHAT the rule watches (not just who is told or how often). Such an edit restarts the
    rule from now, exactly like a new rule, so it never floods with events labelled before the edit."""
    return (set(rule["taxa"] or []) != set(clean["taxa"]) or set(rule["countries"] or []) != set(clean["countries"])
            or set(rule["cell_tokens"] or []) != set(clean["cell_tokens"]) or rule["cell_level"] != clean["cell_level"]
            or rule["min_band"] != clean["min_band"]
            or (rule.get("alert_type") == "tier" and (rule.get("min_tier") or "yellow") != clean["min_tier"])
            or set(rule.get("severities") or []) != set(clean.get("severities") or [])
            or abs(float(rule["min_agreement"]) - float(clean["min_agreement"])) > 1e-6
            # a colour-change rule's colours depend on the cuts and the aggregation rule
            or (rule.get("alert_type") == "tier" and (
                abs(float(rule["hybrid_yellow"]) - float(clean["hybrid_yellow"])) > 1e-6
                or abs(float(rule["hybrid_red"]) - float(clean["hybrid_red"])) > 1e-6
                or (rule.get("agg_mode"), rule.get("agg_critical_min"), rule.get("agg_elevated_min"))
                != (clean["agg_mode"], clean["agg_critical_min"], clean["agg_elevated_min"]))))


@_alerts_only
def api_alerts41_rules_get(p, user):
    scope = _view_scope(p, user)
    src = (p.get("source") or ["v41"])[0] if isinstance(p.get("source"), list) else (p.get("source") or "v41")
    src = "evg" if src == "evg" else "v41"
    where, params = ("r.source = %s", (src,)) if scope == "all" else ("r.source = %s AND r.owner_id = %s", (src, _uid(user)))
    rows = aq("SELECT r.*, u.name AS user_name, u.email AS user_email FROM @S.rules r "
              f"LEFT JOIN alerts.users u ON u.id = r.recipient_user_id WHERE {where} ORDER BY r.id", params)
    for r in rows:
        r["mine"] = r.get("owner_id") is not None and r["owner_id"] == _uid(user)
        r["can_edit"] = _can_touch(r, user)
    return {"rules": rows, "scope": scope, "is_admin": _is_admin(user), "email_enabled": config.alerts_v41_email_enabled()}


@_alerts_only
def api_alerts41_rules_post(body, user):
    if _uid(user) is None:
        return {"error": "sign in to set an alert"}
    if (body or {}).get("source") == "evg":
        from . import evg_alerts
        return evg_alerts.rules_post(body, user)
    clean, err = validate_rule(body or {}, country_names=_country_names())
    err = err or (clean and _check_recipient(clean))
    if err:
        return {"error": err}
    dropped = clean.pop("dropped_cells")
    bn, bs, be, bw = clean.pop("bbox")
    rows = aq("INSERT INTO @S.rules (name, taxa, countries, cell_level, cell_tokens, bbox_n, bbox_s, bbox_e, bbox_w, "
              "min_band, min_agreement, hybrid_yellow, hybrid_red, cooldown_minutes, daily_cap, recipient_user_id, "
              "extra_emails, owner_id, owner_name, alert_type, agg_mode, agg_critical_min, agg_elevated_min, min_tier, severities, delivery_mode, interval_minutes) "
              "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
              (clean["name"], clean["taxa"], clean["countries"], clean["cell_level"], clean["cell_tokens"],
               bn, bs, be, bw, clean["min_band"], clean["min_agreement"], clean["hybrid_yellow"], clean["hybrid_red"],
               clean["cooldown_minutes"], clean["daily_cap"], clean["recipient_user_id"], clean["extra_emails"],
               _uid(user), _display_name(user), clean["alert_type"], clean["agg_mode"], clean["agg_critical_min"],
               clean["agg_elevated_min"], clean["min_tier"], clean["severities"], clean["delivery_mode"], clean["interval_minutes"]))
    return {"rule": rows[0], "normalised": {"dropped_cells": dropped, "kept_cells": len(clean["cell_tokens"])}}


@_alerts_only
def api_alerts41_rules_update(body, user):
    """Edit a rule the caller owns (any rule for an admin): the full form again, plus ``active`` to pause / resume."""
    rule, err = _rule_for(body, user)
    if err:
        return {"error": err}
    if rule.get("source") == "evg":
        from . import evg_alerts
        return evg_alerts.rules_update(rule, body, user)
    clean, err = validate_rule(body, force_type=rule.get("alert_type", "event"), country_names=_country_names())
    err = err or (clean and _check_recipient(clean))
    if err:
        return {"error": err}
    active = body.get("active", rule["active"])
    if not isinstance(active, bool):
        return {"error": "active must be true or false"}
    dropped = clean.pop("dropped_cells")
    bn, bs, be, bw = clean.pop("bbox")
    restart = scope_changed(rule, clean)
    rows = aq("UPDATE @S.rules SET name=%s, taxa=%s, countries=%s, cell_level=%s, cell_tokens=%s, bbox_n=%s, bbox_s=%s, "
              "bbox_e=%s, bbox_w=%s, min_band=%s, min_agreement=%s, hybrid_yellow=%s, hybrid_red=%s, "
              "cooldown_minutes=%s, daily_cap=%s, recipient_user_id=%s, extra_emails=%s, active=%s, updated_at=now(), "
              "agg_mode=%s, agg_critical_min=%s, agg_elevated_min=%s, min_tier=%s, severities=%s, delivery_mode=%s, interval_minutes=%s, "
              "last_error = NULL, owner_id = COALESCE(owner_id, %s), owner_name = COALESCE(owner_name, %s)"
              + (", created_at=now(), watermark=now(), last_run_at=NULL" if restart else "") + " WHERE id=%s RETURNING *",
              (clean["name"], clean["taxa"], clean["countries"], clean["cell_level"], clean["cell_tokens"],
               bn, bs, be, bw, clean["min_band"], clean["min_agreement"], clean["hybrid_yellow"], clean["hybrid_red"],
               clean["cooldown_minutes"], clean["daily_cap"], clean["recipient_user_id"], clean["extra_emails"],
               active, clean["agg_mode"], clean["agg_critical_min"], clean["agg_elevated_min"], clean["min_tier"],
               clean["severities"], clean["delivery_mode"], clean["interval_minutes"], _uid(user), _display_name(user), rule["id"]))      # an ownerless (pre-ownership) rule is claimed by its editor
    if restart:             # a new scope starts from a clean first look: no colours recorded for the old one
        aq("DELETE FROM @S.cell_tier_state WHERE rule_id = %s", (rule["id"],))
    return {"rule": rows[0], "restarted": restart,
            "normalised": {"dropped_cells": dropped, "kept_cells": len(clean["cell_tokens"])}}


@_alerts_only
def api_alerts41_rules_delete(body, user):
    rule, err = _rule_for(body, user)
    if err:
        return {"error": err}
    return {"deleted": len(aq("DELETE FROM @S.rules WHERE id = %s RETURNING id", (rule["id"],)))}


DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _day_tz():
    return config.s2_day_tz()


@_alerts_only
def api_alerts41_log(p, user):
    """The notifications the caller may see: their own alerts' digests (+ the system 'feed stalled' notice); an admin
    also sees everybody's unless scope=mine. Each row says whether the caller has ``seen`` it.

    ``status`` = all | unseen | seen (unseen / seen are the caller's own digests only), ``date`` = YYYY-MM-DD (a day in the
    S2 day zone, IST by default), ``before_id`` pages backwards, ``after_id`` / ``limit`` as before; ``has_more`` says
    whether older rows exist."""
    try:
        limit = max(1, min(200, int((p.get("limit") or ["50"])[0])))
        after = max(0, int((p.get("after_id") or ["0"])[0]))
        before = int((p.get("before_id") or ["0"])[0])
    except ValueError:
        return {"error": "invalid limit/after_id/before_id"}
    status = (p.get("status") or ["all"])[0]
    day = (p.get("date") or [""])[0]
    if status not in ("all", "unseen", "seen"):
        return {"error": "status must be all, unseen or seen"}
    if day and not DAY_RE.match(day):
        return {"error": "date must be YYYY-MM-DD"}
    uid = _uid(user)
    scope = "mine" if status != "all" else _view_scope(p, user)
    where, wparams = ["l.id > %s"], [after]
    if scope != "all":
        where.append("(l.kind = 'feed_stalled' OR l.owner_id = %s)")
        wparams.append(uid)
    if status == "unseen":
        where.append("l.kind = 'digest' AND l.owner_id = %s AND r.log_id IS NULL")
        wparams.append(uid)
    elif status == "seen":
        where.append("l.kind = 'digest' AND l.owner_id = %s AND r.log_id IS NOT NULL")
        wparams.append(uid)
    if day:
        where.append("(l.triggered_at AT TIME ZONE %s)::date = %s::date")
        wparams += [_day_tz(), day]
    if before > 0:
        where.append("l.id < %s")
        wparams.append(before)
    rows = aq("SELECT l.*, (r.log_id IS NOT NULL) AS seen FROM @S.log l LEFT JOIN @S.log_reads r ON r.log_id = l.id AND r.user_id = %s "
              f"WHERE {' AND '.join(where)} ORDER BY l.id DESC LIMIT %s", (uid, *wparams, limit + 1))
    more = len(rows) > limit
    rows = rows[:limit]
    for r in rows:
        r["mine"] = r.get("owner_id") is not None and r["owner_id"] == uid
        if not r["mine"]:
            r["seen"] = None                      # read marks exist only for the owner's own notifications
    return {"log": rows, "max_id": max([r["id"] for r in rows], default=after), "scope": scope, "has_more": more}


@_alerts_only
def api_alerts41_log_days(p, user):
    """Per day (S2 day zone) the caller's own notifications: how many, and how many are still unseen. Newest day first."""
    try:
        days = max(1, min(120, int((p.get("days") or ["30"])[0])))
    except ValueError:
        return {"error": "invalid days"}
    uid, tz = _uid(user), _day_tz()
    rows = aq("SELECT (l.triggered_at AT TIME ZONE %s)::date AS day, count(*)::int AS total, "
              "       count(*) FILTER (WHERE r.log_id IS NULL)::int AS unseen "
              "  FROM @S.log l LEFT JOIN @S.log_reads r ON r.log_id = l.id AND r.user_id = %s "
              " WHERE l.kind = 'digest' AND l.owner_id = %s "
              "   AND (l.triggered_at AT TIME ZONE %s)::date > ((now() AT TIME ZONE %s)::date - %s) "
              " GROUP BY 1 ORDER BY 1 DESC", (tz, uid, uid, tz, tz, days))
    return {"days": [{"day": r["day"].isoformat(), "total": r["total"], "unseen": r["unseen"]} for r in rows], "tz": tz}


@_alerts_only
def api_alerts41_seen(body, user):
    """Mark notifications as seen for the caller: ``{"ids": [...]}`` (their own digests only) or ``{"all": true}``."""
    uid = _uid(user)
    if uid is None:
        return {"error": "sign in to mark alerts as seen"}
    body = body or {}
    if body.get("all") is True:
        day = body.get("date")
        if day is not None and not (isinstance(day, str) and DAY_RE.match(day)):
            return {"error": "date must be YYYY-MM-DD"}
        if day:                                   # "mark all as seen" for one day (the centre's Unseen tab is today's)
            rows = aq("INSERT INTO @S.log_reads (user_id, log_id) SELECT %s, l.id FROM @S.log l WHERE l.kind = 'digest' AND l.owner_id = %s "
                      "AND (l.triggered_at AT TIME ZONE %s)::date = %s::date ON CONFLICT DO NOTHING RETURNING log_id", (uid, uid, _day_tz(), day))
        else:
            rows = aq("INSERT INTO @S.log_reads (user_id, log_id) SELECT %s, l.id FROM @S.log l WHERE l.kind = 'digest' AND l.owner_id = %s "
                      "ON CONFLICT DO NOTHING RETURNING log_id", (uid, uid))
        return {"marked": len(rows)}
    ids = body.get("ids")
    if (not isinstance(ids, list) or not ids or len(ids) > 500
            or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids)):
        return {"error": "send ids (1-500 integers) or all: true"}
    rows = aq("INSERT INTO @S.log_reads (user_id, log_id) SELECT %s, l.id FROM @S.log l WHERE l.kind = 'digest' AND l.owner_id = %s "
              "AND l.id = ANY(%s) ON CONFLICT DO NOTHING RETURNING log_id", (uid, uid, ids))
    return {"marked": len(rows)}


@_alerts_only
def api_alerts41_unread_count(p, user):
    """The notification badge: the caller's OWN digests they have not seen yet (``count``), how many of those were
    triggered today in the S2 day zone (``today``), and the newest own digest id. ``after_id`` (optional) only counts newer ones."""
    try:
        after = max(0, int((p.get("after_id") or ["0"])[0]))
    except ValueError:
        return {"error": "invalid after_id"}
    uid, tz = _uid(user), _day_tz()
    row = aq("SELECT count(*) FILTER (WHERE r.log_id IS NULL AND l.id > %s)::int AS n, "
             "       count(*) FILTER (WHERE r.log_id IS NULL AND l.id > %s AND (l.triggered_at AT TIME ZONE %s)::date = (now() AT TIME ZONE %s)::date)::int AS today, "
             "       coalesce(max(l.id), 0)::bigint AS mx "
             "  FROM @S.log l LEFT JOIN @S.log_reads r ON r.log_id = l.id AND r.user_id = %s "
             " WHERE l.kind = 'digest' AND l.owner_id = %s", (after, after, tz, tz, uid, uid))[0]
    return {"count": int(row["n"]), "today": int(row["today"]), "max_id": int(row["mx"])}


@_alerts_only
def api_alerts41_users(_p, _user):
    """The recipient picker: the legacy directory ``alerts.users`` (a mirror of app_users), SELECT only. The legacy
    /alerts/users route also re-syncs that mirror (a write); this one never writes outside the v4.1 schema."""
    return {"users": aq("SELECT id, name, email FROM alerts.users WHERE coalesce(email, '') <> '' ORDER BY name")}


@_alerts_only
def api_alerts41_status(_p, _user):
    st = aq("SELECT * FROM @S.state WHERE id = 1")
    return {"state": st[0] if st else None, "email_enabled": config.alerts_v41_email_enabled(),
            "schema": config.alerts_v41_schema(), "trigger": "new_data", "poll_seconds": ALERT_TICK_SECONDS}


@_alerts_only
def api_alerts41_test(body, user):
    """Preview for one rule: what the next scheduled check would alert on, with nothing written (no digest, no dedup
    rows, no cooldown, no watermark move, no e-mail)."""
    rule, err = _rule_for(body, user)
    if err:
        return {"error": err}
    if not rule["active"]:
        return {"error": "rule is paused"}
    if rule.get("source") == "evg":
        from . import evg_alerts
        return evg_alerts.tick(dry_run=True, rules=[rule])
    return alert_tick(dry_run=True, rules=[rule])


@_alerts_only
def api_alerts41_run(body, user):
    """INSTANT RUN: evaluate the rule now over the latest 24 h of available data and, if anything qualifies, produce a
    real digest right away (notification for the rule's owner, e-mail when enabled). Same scope, quality, severity,
    dedup and daily cap as a scheduled check; the cooldown is skipped and the creation/watermark limits do not apply.
    Events it reports are remembered, so the scheduled check never repeats them. Allowed while the feed is stale (the
    result says how old the data is); a scheduled check is not."""
    rule, err = _rule_for(body, user)
    if err:
        return {"error": err}
    if not rule["active"]:
        return {"error": "rule is paused"}
    if rule.get("source") == "evg":
        from . import evg_alerts
        return evg_alerts.run_now(rule, user)
    try:
        info = _build_info(force=True)
    except TaxonomyUnavailable:
        return {"error": "taxonomy data unavailable"}
    now = datetime.now(timezone.utc)
    horizon = info["horizon"]
    if horizon is None:
        return {"error": "taxonomy data has no horizon yet"}
    age_from = horizon - timedelta(hours=MANUAL_WINDOW_HOURS)
    if rule.get("owner_id") is None:                  # a rule from before ownership existed: notify whoever ran it
        rule = {**rule, "owner_id": _uid(user), "owner_name": _display_name(user)}
    if rule.get("alert_type") == "tier":              # colour check: current colours vs the recorded ones
        out = _run_tier_rule(rule, now, horizon, dry_run=False, manual=True)
    else:
        try:
            cands = _alert_candidates(age_from.replace(minute=0, second=0, microsecond=0))
        except AlertTruncated as exc:
            return {"error": f"too many events to evaluate: {exc}"}
        out = _run_rule(rule, cands, now, horizon, dry_run=False, manual=True, age_from=age_from)
    age_h = round((now - horizon).total_seconds() / 3600, 1)
    out.update(window_hours=MANUAL_WINDOW_HOURS, data_age_hours=age_h, stale=age_h > STALE_AFTER_HOURS,
               horizon=horizon.isoformat())
    return out


@_alerts_only
def api_alerts41_resend(body, user):
    """Send (again) the e-mail of one notification: for a digest whose e-mail was off, failed, or never sent. Only the
    owner of the alert (or an admin) may; the recipients are the alert's CURRENT ones. Needs S2_ALERTS_V41_EMAIL=true."""
    lid = (body or {}).get("log_id")
    if not isinstance(lid, int) or isinstance(lid, bool):
        return {"error": "log_id required"}
    if not config.alerts_v41_email_enabled():
        return {"error": "e-mail is switched off on this server (S2_ALERTS_V41_EMAIL is not true)"}
    rows = aq("SELECT * FROM @S.log WHERE id = %s AND kind = 'digest'", (lid,))
    if not rows:
        return {"error": "notification not found"}
    row = rows[0]
    if not (_is_admin(user) or (row.get("owner_id") is not None and row["owner_id"] == _uid(user))):
        return {"error": "this notification belongs to another user"}
    rule = _load_rule(row["rule_id"]) if row.get("rule_id") is not None else None
    if rule is None:
        return {"error": "the alert was deleted, so there is nobody to send it to"}
    items = row["items"] or []
    n = row["n_events"] or len(items)
    rule = {**rule, "alert_type": row.get("alert_type") or rule.get("alert_type")}
    out = _deliver_digest(rule, lid, items, n, row["n_suppressed"] or 0, horizon=row.get("build_horizon"),
                          manual=row.get("run_kind") == "manual")
    return {"log_id": lid, "email": out}


ALERT_ROUTES = {
    "/api/alerts41/rules": api_alerts41_rules_get,
    "/api/alerts41/log": api_alerts41_log,
    "/api/alerts41/log/days": api_alerts41_log_days,
    "/api/alerts41/unread-count": api_alerts41_unread_count,
    "/api/alerts41/users": api_alerts41_users,
    "/api/alerts41/status": api_alerts41_status,
}
ALERT_POST_ROUTES = {
    "/api/alerts41/rules": api_alerts41_rules_post,
    "/api/alerts41/rules/update": api_alerts41_rules_update,
    "/api/alerts41/rules/delete": api_alerts41_rules_delete,
    "/api/alerts41/test": api_alerts41_test,
    "/api/alerts41/run": api_alerts41_run,
    "/api/alerts41/resend": api_alerts41_resend,
    "/api/alerts41/seen": api_alerts41_seen,
}
