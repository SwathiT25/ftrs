"""S2-grid map viewer -- filter by thematic root/event code, see where those events are.

RETIRED (2026-11-12): the thematic S2 source below is no longer served (config.s2_source() is always "v41"). The
functions that read the ``filtered`` / ``mention_cache`` schemas of the gdelt database are unreachable from any served
route or startup task and are listed in tests/test_no_dropped_schema_refs.py (RETIRED_THEMATIC_FUNCTIONS); those
schemas are dropped, so they can be deleted. What is still live in this module: q / q_news and the helpers
service_v41 imports, load_taxonomy, api_series / api_location / api_grid and the legacy /api/alerts/* routes.

Two tables, one job each:
  * filtered.filtered_table (classify_gdelt_events.py) is the **code authority**. Every filter,
    tick list and label on this page speaks its extended thematic taxonomy
    (alteredeventrootcode / alteredeventcode). The original CAMEO columns in event_base are
    never filtered on.
  * filtered_ecv2_prod_metrics.event_base + geo_* + event_decay supply the **measurements** -- severity, casualties,
    tone, velocity, decay -- for the events the filtered table selects.

The UI's universe is therefore the classified set: 3.9 M of event_base's 8.5 M geolocated events
carry a classification, so tick-list counts always add up to what the map shows. GKG (shaktidb_news
raw.gdelt_gkg) is still read for one thing, the article page title, which exists in no other table.

PORTED FROM S2_Grid-main/app.py (2026-08-11)
The query layer below is that file unchanged -- same SQL, same caches, same alert
poller. What was removed is the standalone shell: the stdlib http.server Handler,
the static-file cache and ``main()``. Serving is now FastAPI's job (see main.py in
this package), and the UI is a React page (src/pages/S2Grid/) rather than the
vendored Leaflet bundle in static/.

Two imports could not come across. The original read them from a sibling ``Gdelt``
project that is not part of this repository:

  * ``from build_metrics import ALPHA, BETA, CAS_LOG_DENOM, GAMMA`` -- reinstated as
    module constants below, from the values recorded in
    S2_Grid-main/SEVERITY_SCORE_REFERENCE.md.
  * ``from ingest_raw import resolve_dsn, _read_env_file`` -- replaced by config.py
    in this package, which reads the same backend/.env every other backend uses.

Read-only: every statement here is a SELECT, and the connection is opened with a
read-only transaction so it cannot be anything else. (Two indexes were added to
filtered.filtered_table out-of-band to make it usable -- see README.) The one
exception is the ``alerts`` schema, which this module creates and writes: alert
rules and the fired-alert log are its own state, not GDELT data.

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

import difflib
import html
import json
import logging
import math
import re
import smtplib
import threading
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

import schema_guard
from . import config, s2

logger = logging.getLogger("backend.s2grid")

# Per-event harm weight coefficients, frozen spec v1.2 metric 3. These arrived
# via `from build_metrics import ...` in the original, which lived in the Gdelt
# project alongside it; that project is not part of this repository, so the
# values are restated here from S2_Grid-main/SEVERITY_SCORE_REFERENCE.md:42-44.
# CAS_LOG_DENOM is ln(CAS_LOG_CEIL) with CAS_LOG_CEIL = 1001, which is how the
# casualty term is normalised to [0, 1] (same file, line 57).
ALPHA, BETA, GAMMA = 0.3, 0.2, 0.5
CAS_LOG_CEIL = 1001
CAS_LOG_DENOM = math.log(CAS_LOG_CEIL)

HERE = Path(__file__).resolve().parent

# Resolved from the environment at import time. Previously resolve_dsn() read the
# Gdelt project's .env; config.py reads backend/.env, the same file every other
# backend in this process uses. Both are lazy and raise only when a query
# actually runs, so importing this module never needs a configured database --
# which is what keeps unified_api importable in the offline test suite.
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
# Originally a fixed path into the sibling Gdelt project
# (Gdelt/GDELT_Event_code_Filter/New_json_test_2.json), which is not part of this
# repository. S2_TAXONOMY_JSON points at it if you have a copy; with the file
# absent load_taxonomy() takes the fallback path it always had and labels come
# from ref.cameo_event_code instead.
TAXONOMY_JSON = config.taxonomy_json_path()
ROOT_NAMES, CODE_NAMES, ROOT_SOURCE = {}, {}, {}


def load_taxonomy():
    if TAXONOMY_JSON is None:
        logger.warning("S2_TAXONOMY_JSON not set; root/event code labels fall back to ref.*")
        return
    try:
        doc = json.loads(TAXONOMY_JSON.read_text())
    except OSError as exc:
        logger.warning("taxonomy labels unavailable (%s); falling back to ref.*", exc)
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
# ~66% green, ~21% yellow, ~13% red -- red stays rare enough to mean something. Also the
# fallback defaults for weighted mode's now-adjustable cuts, below -- WEIGHTED_YELLOW_DEFAULT/
# WEIGHTED_RED_DEFAULT alias these rather than restating the numbers, so a caller reading either
# name sees the same calibration.
TIER_YELLOW = 0.34
TIER_RED = 0.67

# Alternate colour mode: pure raw goldsteinscale, not the ALPHA/BETA/GAMMA blend above. That
# blend clamps every non-negative (cooperative/neutral) Goldstein value to a ~0 contribution
# (greatest(0, -goldsteinscale)), so a routine statement and a peace treaty render identically
# green -- it's a harm score, not a conflict<->cooperation gradient. This mode uses the full
# -10..+10 range instead, linearly inverted onto the same [0,1] "risk" scale every other sev
# value in this module already uses, so it's a drop-in alternative everywhere SEV_EXPR is used:
# goldstein=+10 -> 0.0 (max green), goldstein=-10 -> 1.0 (max red), goldstein=0 -> 0.5 (neutral).
# No QuadClass/casualty term -- driven purely by Goldstein, per the product decision this mode
# exists to test.
SEV_EXPR_GOLDSTEIN = """
LEAST(1.0, GREATEST(0.0, (10.0 - coalesce(b.goldsteinscale, 0.0)) / 20.0))"""

# goldstein < -2 -> red, -2..+2 -> amber, goldstein > +2 -> green by default -- user-adjustable
# per request/rule: see _goldstein_bounds/GOLDSTEIN_RED_KEY/GOLDSTEIN_GREEN_KEY below and the
# frontend's threshold bar. -2/+2 is only the fallback when a caller doesn't supply its own.
GOLDSTEIN_RED_DEFAULT, GOLDSTEIN_GREEN_DEFAULT = -2.0, 2.0
GOLDSTEIN_RED_KEY, GOLDSTEIN_GREEN_KEY = "goldstein_red", "goldstein_green"

# Weighted mode's own user-adjustable cuts, added once the frontend grew a matching threshold
# bar for it (see WeightedThresholdBar.jsx) -- same "adjustable, falls back to a calibrated
# default" shape as Goldstein's, on the SAME [0,1] risk scale SEV_EXPR_WEIGHTED already produces
# (unlike Goldstein's raw -10..+10 units, which need _goldstein_risk() to convert). Originally
# this mode's cuts were frozen at TIER_YELLOW/TIER_RED with no override path at all; that
# calibration is preserved as the default here, just no longer hardcoded as the only option.
WEIGHTED_YELLOW_DEFAULT, WEIGHTED_RED_DEFAULT = TIER_YELLOW, TIER_RED
WEIGHTED_YELLOW_KEY, WEIGHTED_RED_KEY = "weighted_yellow", "weighted_red"

SEV_EXPR_WEIGHTED = SEV_EXPR  # the formula above, given a mode name

SEV_EXPR_BY_MODE = {"goldstein": SEV_EXPR_GOLDSTEIN, "weighted": SEV_EXPR_WEIGHTED}
DEFAULT_COLOR_MODE = "weighted"


def _color_mode(p):
    """?color_mode=goldstein|weighted (default weighted) -- selects which of SEV_EXPR_BY_MODE /
    _tier_cuts a request's severity/tier computation uses. Any other/missing value falls back to
    DEFAULT_COLOR_MODE rather than erroring, same convention as _span()."""
    v = (p.get("color_mode") or [""])[0].strip().lower()
    return v if v in SEV_EXPR_BY_MODE else DEFAULT_COLOR_MODE


def _goldstein_bound(raw, default):
    """One raw Goldstein threshold (a query-param string or a stored rule column value) ->
    a float clamped to Goldstein's own [-10, 10] range, or `default` if missing/malformed --
    same fall-back-rather-than-error convention as _color_mode()."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return default
    return v if -10.0 <= v <= 10.0 else default


def _goldstein_bounds(p):
    """?goldstein_red=/?goldstein_green= (both raw Goldstein units, defaults -2/+2) -- the
    user-adjustable boundary below which an event is 'red' and above which it is 'green', with
    'amber' in between (see the frontend's threshold bar). Inverted/equal input (red >= green)
    falls back to the defaults wholesale rather than producing an empty or backwards amber band."""
    red = _goldstein_bound((p.get(GOLDSTEIN_RED_KEY) or [None])[0], GOLDSTEIN_RED_DEFAULT)
    green = _goldstein_bound((p.get(GOLDSTEIN_GREEN_KEY) or [None])[0], GOLDSTEIN_GREEN_DEFAULT)
    if red >= green:
        return GOLDSTEIN_RED_DEFAULT, GOLDSTEIN_GREEN_DEFAULT
    return red, green


def _goldstein_risk(g):
    """The same (10-g)/20 inversion SEV_EXPR_GOLDSTEIN computes in SQL, in Python, so a raw
    Goldstein threshold can be turned into a risk-space tier cut without a round trip."""
    return (10.0 - g) / 20.0


def _weighted_bound(raw, default):
    """One raw weighted-mode threshold (a query-param string or a stored rule column value) ->
    a float clamped to the [0, 1] risk scale SEV_EXPR_WEIGHTED already produces, or `default` if
    missing/malformed -- same fall-back-rather-than-error convention as _goldstein_bound()."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return default
    return v if 0.0 <= v <= 1.0 else default


def _weighted_bounds(p):
    """?weighted_yellow=/?weighted_red= (both already in [0,1] risk-space, defaults
    WEIGHTED_YELLOW_DEFAULT/WEIGHTED_RED_DEFAULT) -- the user-adjustable boundary below which an
    event is 'green' and at/above which it is 'red', with 'amber' in between (see the frontend's
    threshold bar). Inverted/equal input (yellow >= red) falls back to the defaults wholesale,
    same convention as _goldstein_bounds()."""
    yellow = _weighted_bound((p.get(WEIGHTED_YELLOW_KEY) or [None])[0], WEIGHTED_YELLOW_DEFAULT)
    red = _weighted_bound((p.get(WEIGHTED_RED_KEY) or [None])[0], WEIGHTED_RED_DEFAULT)
    if yellow >= red:
        return WEIGHTED_YELLOW_DEFAULT, WEIGHTED_RED_DEFAULT
    return yellow, red


def _tier_cuts(mode, p=None, rule=None):
    """Resolve (t_yellow, t_red) in risk-space for either a live request (`p`, a parsed query
    dict) or a stored alert rule (`rule`, a DB row) -- pass exactly one. 'goldstein' derives its
    cuts from the raw Goldstein red/green thresholds the caller (or the rule, from whenever it
    was drawn) chose, via _goldstein_bounds/_goldstein_risk. 'weighted' derives its cuts the same
    way from weighted_yellow/weighted_red via _weighted_bounds -- already in risk-space, so no
    conversion is needed the way Goldstein's raw units require."""
    if mode == "goldstein":
        if rule is not None:
            red = _goldstein_bound(rule.get("goldstein_red"), GOLDSTEIN_RED_DEFAULT)
            green = _goldstein_bound(rule.get("goldstein_green"), GOLDSTEIN_GREEN_DEFAULT)
            if red >= green:
                red, green = GOLDSTEIN_RED_DEFAULT, GOLDSTEIN_GREEN_DEFAULT
        else:
            red, green = _goldstein_bounds(p or {})
        return _goldstein_risk(green), _goldstein_risk(red)  # (t_yellow, t_red)
    if rule is not None:
        yellow = _weighted_bound(rule.get("weighted_yellow"), WEIGHTED_YELLOW_DEFAULT)
        red = _weighted_bound(rule.get("weighted_red"), WEIGHTED_RED_DEFAULT)
        if yellow >= red:
            yellow, red = WEIGHTED_YELLOW_DEFAULT, WEIGHTED_RED_DEFAULT
        return yellow, red
    return _weighted_bounds(p or {})


# A location counts as "growing" when this share of its fitted events are still accelerating.
GROWING_SHARE = 0.5

# Leaflet zoom -> S2 level. Level 4 cells are ~630 km on a side, level 12 ~2.4 km, level 15
# ~300 m, so this keeps roughly 40-150 cells across the viewport at every zoom.
LEVEL_FOR_ZOOM = {0: 2, 1: 2, 2: 3, 3: 4, 4: 4, 5: 5, 6: 6, 7: 7, 8: 8,
                  9: 9, 10: 10, 11: 11, 12: 12, 13: 13, 14: 14, 15: 15}
MAX_POINTS = 4000       # locations returned per request; the rest are still counted in cells
MAX_LOCATIONS = 150000  # safety valve on the group-by result (the whole table is ~100k)
CACHE_TTL = 120         # seconds; the underlying tables are rebuilt in batches, never live
EVENTS_MAX_LIMIT = 2000 # api_events' own row-count ceiling -- see its docstring's `limit` param

# Two layered caps on how much URL-resolution work one map request will do (see
# _attach_distinct_url_counts / _resolve_mention_urls below).
#
# URL_RESOLVE_MAX_EVENTS is a coarse outer safety valve on the raw per-event fetch itself
# (the ungrouped SELECT DISTINCT ON) -- above this many events in view, skip entirely
# rather than pull an enormous row set into Python at all.
#
# MAX_LIVE_RESOLVE_MISSES is the cap that actually matters in practice, now that
# _resolve_mention_urls caches every result permanently in mention_cache.event_urls: most
# events in a repeatedly-viewed area are already cached (a fast indexed lookup), so only
# genuinely new (never-before-resolved) events need the expensive live 3-tier lookup.
#
# The lookup itself got much cheaper too: the grid/count path (need_title=False, see
# _resolve_mention_urls_live) skips the GKG title join and TITLE_EXPR substring extraction
# entirely and lets Postgres dedupe with DISTINCT ON instead of a Python loop over every
# raw mention row. Measured directly against this project's own live data: resolving
# ~49,000 never-before-seen events this way took 6.4s, ~24x faster than the original
# with-title path's 156s for a similar-sized batch -- the GKG join was the dominant cost
# (v2extrasxml averages ~397 KB/row; TITLE_EXPR's substring() has to scan all of it),
# not the id-count itself. 100,000 keeps worst-case added latency in the ~15-25s range at
# that rate -- generous enough to cover a week/month-scale view in one shot once the
# warmer (warm_mention_cache_loop) or ordinary browsing has partially seeded an area.
#
# URL_RESOLVE_MAX_EVENTS was originally a low, conservative 200,000 on the theory that the
# raw per-event fetch itself (not just resolution) could be slow at scale -- measurement
# showed otherwise: a 1-month view with 312,286 total events fetched and aggregated in
# ~2s. At 200,000 that view never even reached the miss-count check (MAX_LIVE_RESOLVE_MISSES
# is the cap that actually matters), silently falling back to raw counts exactly like the
# original bug this whole cache/fast-path effort exists to fix -- just at a wider span.
# Raised well above any single-viewport total this app plots (MAX_LOCATIONS caps at
# 150,000 locations already) so the miss-count check, not this one, is what decides.
URL_RESOLVE_MAX_EVENTS = 2_000_000
MAX_LIVE_RESOLVE_MISSES = 100_000


class _TooManyUncachedEvents(Exception):
    """Raised by _resolve_mention_urls when more ids need a live lookup than
    max_live_misses allows -- signals _attach_distinct_url_counts to leave this
    request's rows as raw event counts rather than block for however long resolving
    that many uncached events would take."""


def _dsn():
    """The GDELT DSN, resolved on first use rather than at import.

    ``main()`` used to assign the module-level DSN before serving. There is no
    ``main()`` any more, and importing this package must not require a configured
    database (unified_api imports every child at process start, including in the
    offline test suite), so resolution is deferred to the first query and cached.
    """
    global DSN
    if DSN is None:
        DSN = config.s2_dsn()
    return DSN


def _news_dsn():
    global NEWS_DSN
    if NEWS_DSN is None:
        NEWS_DSN = config.s2_news_dsn()
    return NEWS_DSN


def q(sql, params=()):
    """One read-only SELECT. Nothing in this process may write to the database."""
    # TimeZone = S2_DAY_TZ (IST): every day boundary below (date_min/date_max, the date/span anchors, ::date filters,
    # the tier alerts' "today") follows the session zone, so one setting moves them all together.
    with psycopg.connect(_dsn(), row_factory=dict_row, options=f"-c TimeZone={config.s2_day_tz()}") as conn:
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
    with psycopg.connect(_news_dsn(), row_factory=dict_row) as conn:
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


def tier(sev, t_yellow=TIER_YELLOW, t_red=TIER_RED):
    return "red" if sev >= t_red else ("yellow" if sev >= t_yellow else "green")


def cell_tier(critical_count, elevated_count, casualty_flag=False, strict=False,
              critical_min=1, elevated_min=1):
    """Non-compensatory severity tier for a GROUP of events (a map cell, a map point's
    underlying location, or an alerting cell) -- this is what decides map/alert colour in
    place of averaging r.sev (``tier(sev)``) once more than one event is involved. See
    SEVERITY_TIERING_SPEC.md: an arithmetic mean lets many low-severity events dilute a
    handful of critical ones below the yellow/red cut, which is exactly backwards for a
    dashboard whose job is surfacing instability. ``tier(sev)`` on the mean stays available
    as a secondary, analytical figure -- it just no longer decides colour.

    critical_count / elevated_count are counts of events whose OWN severity already crossed
    TIER_RED / TIER_YELLOW individually (i.e. ``tier(sev) == "red"`` / ``"yellow"`` per
    event) -- this function only decides how those already-classified counts combine into
    one tier for the group; it never looks at a severity score itself, so it works
    identically for 1 event or 1,000,000.

    Default rule (critical_min=elevated_min=1): any qualifying critical event makes the
    whole group red, regardless of how many routine events surround it; any qualifying
    elevated event makes it amber. critical_min/elevated_min (see AGG_CRITICAL_MIN_KEY/
    AGG_ELEVATED_MIN_KEY -- the frontend's aggregation threshold bar, range AGG_COUNT_MIN..
    AGG_COUNT_MAX) raise those bars to require more than one corroborating event before
    red/amber fire. ``strict=True`` (see config.tier_strict_enabled) is a server-side floor
    of 2 on the critical requirement -- it combines with critical_min via max(), so a user's
    own slider can raise the bar further but never loosen it below strict's floor (critical_
    min=0 is therefore equivalent to 1, not "no critical events needed"). elevated_min has no
    such floor: elevated_min=0 makes ``elevated_count >= elevated_min`` trivially true, so
    every non-red group reports amber rather than green -- an intentional, if extreme, choice
    a user's own slider can reach, not a bug. A casualty reading is corroboration ONLY under
    ``strict``, and only up to strict's own fixed floor of 2 (SEVERITY_TIERING_SPEC.md's
    "stricter alternative": ``critical_count >= 2 OR (critical_count >= 1 AND casualty_flag)``)
    -- it substitutes for the second qualifying event that floor would otherwise demand, never
    for a critical_min a user has explicitly pushed past 2. Outside strict mode (the default,
    and the only mode the frontend's threshold bar drives) casualty plays no role at all: a
    prior version applied the casualty clause unconditionally, which let one casualty-flagged
    critical event turn a cell red no matter how high critical_min was set -- defeating the
    slider outright, since GDELT's casualty fields (cas_kill/cas_wound/cas_arrest/cas_affect)
    are populated on most conflict-adjacent events in this feed, not just genuinely severe ones.
    """
    required = max(critical_min, 2 if strict else 1)
    is_red = (critical_count >= required
              or (strict and critical_min <= 2 and critical_count >= 1 and casualty_flag))
    if is_red:
        return "red"
    return "yellow" if elevated_count >= elevated_min else "green"


# Group-aggregation method: how many individually-scored events combine into one displayed
# tier for a map cell/point or an alerting cell -- orthogonal to color_mode (which per-event
# *scoring formula* produced each event's own severity in the first place). 'mean' is the
# original behaviour (arithmetic mean of the group's severities, then tier() on that single
# number) and is the default per product decision; 'count' is cell_tier()'s non-compensatory
# rule (SEVERITY_TIERING_SPEC.md). Applies identically under both color_mode values, since it
# only ever consumes numbers (sev_mean / critical_count / elevated_count) that _locations()/
# _today_cell_tiers() already computed the same way regardless of which formula produced them.
AGG_MODES = {"mean", "count"}
DEFAULT_AGG_MODE = "mean"
AGG_MODE_KEY = "agg_mode"


def _agg_mode(p):
    """?agg_mode=mean|count (default mean) -- selects which of AGG_MODES a request's group
    tier decision uses. Any other/missing value falls back to DEFAULT_AGG_MODE rather than
    erroring, same convention as _color_mode()."""
    v = (p.get(AGG_MODE_KEY) or [""])[0].strip().lower()
    return v if v in AGG_MODES else DEFAULT_AGG_MODE


# 'count' mode's own user-adjustable thresholds: how many of a group's OWN critical/elevated
# events (see cell_tier()'s docstring) are required before the whole group is marked red/amber
# -- the count-mode equivalent of the Goldstein threshold bar's role for color_mode='goldstein'
# (see GOLDSTEIN_RED_KEY/_goldstein_bounds above). Defaults (1/1) reproduce cell_tier()'s
# original, most-sensitive behaviour: a single qualifying event already colours the whole
# group. Unlike goldstein_red/green, critical_min and elevated_min are independent of each
# other -- they gate disjoint critical-vs-elevated counts, not two ends of one continuum -- so
# there is no red>=green-style ordering constraint to enforce between them.
AGG_CRITICAL_MIN_DEFAULT, AGG_ELEVATED_MIN_DEFAULT = 1, 1
AGG_CRITICAL_MIN_KEY, AGG_ELEVATED_MIN_KEY = "agg_critical_min", "agg_elevated_min"
AGG_COUNT_MIN, AGG_COUNT_MAX = 0, 50  # plausible corroboration range; see the frontend's bar


def _agg_count_bound(raw, default):
    """One raw count threshold (a query-param string or a stored rule column value) -> an int
    clamped to [AGG_COUNT_MIN, AGG_COUNT_MAX], or `default` if missing/malformed -- same
    fall-back-rather-than-error convention as _goldstein_bound()."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    try:
        v = int(float(raw))
    except (TypeError, ValueError):
        return default
    return v if AGG_COUNT_MIN <= v <= AGG_COUNT_MAX else default


def _agg_thresholds(p):
    """?agg_critical_min=/?agg_elevated_min= (both integers, default 1/1) -- the user-adjustable
    corroboration counts cell_tier() requires before marking a group red/amber under
    agg_mode='count'. Ignored entirely under agg_mode='mean'."""
    critical = _agg_count_bound((p.get(AGG_CRITICAL_MIN_KEY) or [None])[0], AGG_CRITICAL_MIN_DEFAULT)
    elevated = _agg_count_bound((p.get(AGG_ELEVATED_MIN_KEY) or [None])[0], AGG_ELEVATED_MIN_DEFAULT)
    return critical, elevated


def _group_tier(agg_mode, sev_mean, t_yellow, t_red, critical_count, elevated_count,
                 casualty_flag=False, strict=False,
                 critical_min=AGG_CRITICAL_MIN_DEFAULT, elevated_min=AGG_ELEVATED_MIN_DEFAULT):
    """The one shared decision point for turning a GROUP of events into one displayed tier --
    api_map()'s points/cells and check_tier_rules()'s alert firing all call this rather than
    choosing between tier()/cell_tier() themselves, so the two call sites can never drift out
    of step on what each agg_mode means.

    'mean': tier() on the group's arithmetic-mean severity -- can let many routine events
    dilute a handful of critical ones below the cut (see cell_tier()'s own docstring for why
    that was identified as a problem); kept available because it is still a legitimate,
    intentional choice for some viewers/use cases, not merely a historical artifact.
    critical_min/elevated_min are meaningless here and ignored.

    'count' (anything other than 'mean'): cell_tier()'s non-compensatory rule, gated by
    critical_min/elevated_min (see _agg_thresholds)."""
    if agg_mode == "mean":
        return tier(sev_mean, t_yellow, t_red)
    return cell_tier(critical_count, elevated_count, casualty_flag, strict,
                      critical_min, elevated_min)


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

    `window`, when given, is the caller's own already-resolved (t0, t1) and is used verbatim
    instead of re-deriving one from `p` via `_date_filter`. api_series is the only caller that
    passes it -- it strips `date`/`all` from `p` before calling this (so a plain _date_filter(p)
    would fall back to anchoring on the latest data day instead of the selected one) and relies
    on `window` to supply the real bounds. Without this, the two would silently AND together two
    different, non-overlapping date ranges and every day except the latest would read as empty.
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
    if window is not None:
        where += ["b.hour_bucket >= %s", "b.hour_bucket < %s"]
        params += [window[0], window[1]]
    else:
        dw, dp = _date_filter(p)
        where += dw
        params += dp
    return where, params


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


def _url_key(mention_info, fullname, eventcode):
    """The key one event collapses onto for distinct-URL counting: its own resolved
    mention URL when found, or -- since every event needs *some* key -- the same
    (place, event-description) fallback src/pages/S2Grid/eventUrl.js builds client-side
    for the identical case, so an event with no resolved URL counts as the same
    "distinct URL" everywhere this is computed (grid cells/dots here, the click-through
    list's own total in api_events, and the frontend's rendered list) rather than as
    its own one-off."""
    if mention_info and mention_info.get("url"):
        return mention_info["url"]
    return f"{fullname or ''}␟{CODE_NAMES.get(eventcode or '', '') or 'event'}"


def _resolve_joined_rows(fused_rows, *, need_title=False, max_live_misses=None):
    """Shared second half of every "raw rows LEFT JOINed against mention_cache.event_urls
    in one query" call site (see _attach_distinct_url_counts and api_events, which both
    build the fused query themselves, since the raw-fetch shape differs between them, and
    hand its result rows here). Each row must carry `globaleventid`, `url`, `title`,
    `first_seen_at` (the join's own columns -- NULL across the board when nothing was
    cached for that id); when ``need_title`` is true, each row must ALSO carry
    `title_resolved`.

    Splits already-settled rows (url present, or a null result old enough to trust -- see
    CACHE_NULL_SETTLE_HOURS) from ones needing a live resolve, resolves+caches the misses,
    and returns {globaleventid: {url, title}} covering every row -- or None if the miss
    count exceeds `max_live_misses`, the same bail-out _attach_distinct_url_counts always
    used (a caller checking for None should leave whatever it was about to compute alone,
    exactly as if this whole pass had not run).

    ``need_title=True`` additionally requires `title_resolved` before trusting a cached
    row -- otherwise a fast/no-title grid resolve of the same event (see
    _resolve_mention_urls_live) would silently satisfy a caller (api_events' click-through
    list) that actually needs a real title to display, same distinction
    _resolve_mention_urls's own docstring covers for its non-fused callers."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=CACHE_NULL_SETTLE_HOURS)
    mention_map = {}
    missing_gids = []
    for r in fused_rows:
        url_settled = r["url"] is not None or (r["first_seen_at"] and r["first_seen_at"] <= cutoff)
        settled = url_settled and (not need_title or r["title_resolved"])
        if settled:
            mention_map[r["globaleventid"]] = {"url": r["url"], "title": r["title"]}
        else:
            missing_gids.append(r["globaleventid"])

    if missing_gids:
        if max_live_misses is not None and len(missing_gids) > max_live_misses:
            return None
        live = _resolve_mention_urls_live(missing_gids, need_title=need_title)
        _cache_upsert_mentions(live, title_resolved=need_title)
        mention_map.update(live)
    return mention_map


def _attach_distinct_url_counts(rows, where, params):
    """Second pass over the same viewport: refetches the deduped per-event rows
    _locations just aggregated, this time ungrouped, LEFT JOINed directly against
    mention_cache.event_urls in the SAME query (see _resolve_joined_rows for what happens
    to the result), and attaches the *set* of distinct URL keys behind each location as
    `r["url_keys"]` (n_events is also overwritten with that set's size, correct for a
    single location/point). Without this, a dot/cell's own printed count only agreed with
    what clicking it opens to after the click-through fetch resolved its own, separately-
    bounded URLs -- this makes the two agree before any click, whenever this succeeds.

    The JOIN (not a separate cache-check round trip) is deliberate: measured directly
    against this project's live data at ~144,000 events, checking cache membership via
    a second `WHERE globaleventid = ANY(%s)` query cost 3-9s on its own (variance run to
    run), on top of the ~1.4s the raw per-event fetch already took as ITS OWN query --
    fusing them into one round trip measured at a steady ~5s combined. This function
    handles the largest event volumes in the app (a whole map viewport, not one
    clicked dot/cell), so it was the first place this fusion was worth the special-casing
    (api_events' own total/distinct-count pass uses the same _resolve_joined_rows now too).

    Bails out (leaving `rows` as raw event counts, same as before this function ever
    ran) if more than MAX_LIVE_RESOLVE_MISSES events in view are still uncached, rather
    than block for however long a cold-cache resolve at this scale would take (measured:
    156s for ~46,800 events pre-cache). A request that bails here still leaves whatever
    it already found cached alone -- only the *new* misses go unresolved -- so repeated
    real usage of an area gradually gets it under this cap on its own.

    Deliberately a set, not just a count: api_map's cell aggregation has to UNION these sets
    across every location in a cell, not sum their sizes -- one article routinely covers events
    at more than one location in the same cell, and summing per-location counts would count that
    shared URL once per location instead of once for the cell (confirmed against a live cell:
    179 summed vs 159 actually distinct -- see api_map).

    Events with no resolved URL fall back to a (place, event-description) key, matching the
    fallback link src/pages/S2Grid/eventUrl.js builds client-side for the same case -- otherwise
    every event missing a URL would count as its own distinct one here, while the frontend
    collapses events sharing a place and description onto one synthetic link."""
    fused_rows = q(
        f"""WITH raw_ev AS (
                SELECT DISTINCT ON (
                    b.lat, b.lon,
                    date_trunc('minute', b.dateadded_ts),
                    coalesce(b.eventrootcode, b.eventcode),
                    least(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
                    greatest(coalesce(b.actor1code, ''), coalesce(b.actor2code, ''))
                )
                b.lat, b.lon, b.globaleventid, b.fullname, b.eventcode
                FROM filtered_ecv2_prod_metrics.event_base b
               WHERE {' AND '.join(where)}
               ORDER BY b.lat, b.lon,
                        date_trunc('minute', b.dateadded_ts),
                        coalesce(b.eventrootcode, b.eventcode),
                        least(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
                        greatest(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
                        b.n_mentions DESC NULLS LAST,
                        b.globaleventid
            )
            SELECT r.lat, r.lon, r.globaleventid, r.fullname, r.eventcode,
                   c.url, c.title, c.first_seen_at
              FROM raw_ev r
              LEFT JOIN mention_cache.event_urls c ON c.globaleventid = r.globaleventid""",
        tuple(params),
    )

    mention_map = _resolve_joined_rows(fused_rows, max_live_misses=MAX_LIVE_RESOLVE_MISSES)
    if mention_map is None:
        return

    distinct_by_loc = {}
    for r in fused_rows:
        m = mention_map.get(r["globaleventid"])
        url_key = _url_key(m, r["fullname"], r["eventcode"])
        distinct_by_loc.setdefault((r["lat"], r["lon"]), set()).add(url_key)

    for r in rows:
        url_keys = distinct_by_loc.get((r["lat"], r["lon"]))
        if url_keys is not None:
            r["url_keys"] = url_keys
            # Keep the raw count: sev_mean was averaged over raw events, so api_map must
            # weight it by this, not by the distinct-URL count that replaces n_events.
            r["n_raw"] = r["n_events"]
            r["n_events"] = len(url_keys)


def _locations(p):
    """One row per distinct coordinate in the viewport, with its event count, mean severity
    and how much of it is still growing. Grouping in SQL is what keeps this cheap: a filtered
    viewport is thousands of coordinates, not millions of events.

    Deduplicates the same reciprocal/swapped-actor-pair GDELT rows api_events collapses
    client-visibly (raw_ev below, same DISTINCT ON shape) -- without this, a dot's n_events
    count came from raw undeduped rows while the events panel it opens showed the deduped
    list, so the two numbers disagreed for any location with a duplicated incident.

    n_events is then swapped for a distinct-URL count via _attach_distinct_url_counts, gated by
    URL_RESOLVE_MAX_EVENTS as a coarse outer cap and (inside that function) by
    MAX_LIVE_RESOLVE_MISSES as the finer one that actually matters day to day -- see that
    function's docstring.

    Also returns critical_count/elevated_count/casualty_flag alongside sev_mean/sev_max --
    cell_tier() consumes those (never sev_mean) to decide a location's or cell's colour; see
    SEVERITY_TIERING_SPEC.md.

    color_mode (?color_mode=goldstein|weighted, see _color_mode) picks which of SEV_EXPR_BY_MODE
    computes r.sev and which cuts critical_count/elevated_count are drawn against -- everything
    downstream (cell_tier, the map payload) is unchanged, it just receives numbers from a
    different formula."""
    mode = _color_mode(p)
    sev_expr = SEV_EXPR_BY_MODE[mode]
    t_yellow, t_red = _tier_cuts(mode, p=p)
    where = ["b.is_point_location", "b.lat IS NOT NULL", "b.lon IS NOT NULL"]
    params = []
    for frag, prm in (_code_filter(p), _bbox_filter(p)):
        where += frag
        params += prm
    sql = f"""
        WITH raw_ev AS (
            SELECT DISTINCT ON (
                b.lat, b.lon,
                date_trunc('minute', b.dateadded_ts),
                coalesce(b.eventrootcode, b.eventcode),
                least(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
                greatest(coalesce(b.actor1code, ''), coalesce(b.actor2code, ''))
            )
            b.lat, b.lon, b.globaleventid, b.dateadded_ts, b.hour_bucket,
            b.n_mentions, b.tone_mean, b.fullname,
            {sev_expr} AS sev,
            b.cas_kill, b.cas_wound, b.cas_arrest, b.cas_affect,
            d.decay_state, d.globaleventid AS fitted_id
            FROM filtered_ecv2_prod_metrics.event_base b
            LEFT JOIN filtered_ecv2_prod_metrics.event_decay d ON d.globaleventid = b.globaleventid
           WHERE {' AND '.join(where)}
           ORDER BY b.lat, b.lon,
                    date_trunc('minute', b.dateadded_ts),
                    coalesce(b.eventrootcode, b.eventcode),
                    least(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
                    greatest(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
                    -- n_mentions DESC picks the most-reported of a tied reciprocal-actor-pair
                    -- group; globaleventid is a pure tiebreaker after that, present so two rows
                    -- tied on every column so far (same place/minute/code/actor-pair *and* the
                    -- same n_mentions) still resolve to one deterministic winner. Without it,
                    -- this CTE's own DISTINCT ON and api_events'/_attach_distinct_url_counts'
                    -- differently-shaped copies of it could each pick a different winner for
                    -- that tied group -- not from stale data, but because SQL's ORDER BY leaves
                    -- genuine ties unspecified, and Postgres is free to resolve them differently
                    -- per query plan. Confirmed against live data as the source of the ~0.02%
                    -- residual gap between a cell's grid count and its click-through count.
                    b.n_mentions DESC NULLS LAST, b.globaleventid
        )
        SELECT r.lat, r.lon,
               count(*)                                           AS n_events,
               avg(r.sev)                                         AS sev_mean,
               max(r.sev)                                         AS sev_max,
               sum(r.n_mentions)                                  AS n_mentions,
               avg(r.tone_mean)                                    AS tone_mean,
               count(*) FILTER (WHERE r.decay_state = 'growing')  AS n_growing,
               count(r.fitted_id)                                 AS n_fitted,
               max(r.dateadded_ts)                                AS last_seen,
               max(r.fullname)                                    AS place,
               -- Non-compensatory tiering aggregates (SEVERITY_TIERING_SPEC.md): counts of
               -- events whose OWN severity already crossed each cut, not a share of the mean,
               -- so cell_tier() below can't have a critical event diluted by routine ones.
               count(*) FILTER (WHERE r.sev >= {t_red})                          AS critical_count,
               count(*) FILTER (WHERE r.sev >= {t_yellow}
                                  AND r.sev < {t_red})                           AS elevated_count,
               bool_or(r.cas_kill IS NOT NULL OR r.cas_wound IS NOT NULL
                       OR r.cas_arrest IS NOT NULL OR r.cas_affect IS NOT NULL)   AS casualty_flag
          FROM raw_ev r
         GROUP BY r.lat, r.lon
         ORDER BY count(*) DESC
         LIMIT {MAX_LOCATIONS}
    """
    rows = q(sql, tuple(params))
    total = sum(r["n_events"] for r in rows)
    if 0 < total <= URL_RESOLVE_MAX_EVENTS:
        _attach_distinct_url_counts(rows, where, params)
    return rows


def api_map(p):
    """The map payload: S2 cells for the grid, plus the individual locations inside them."""
    try:
        zoom = int(float((p.get("zoom") or ["2"])[0]))
    except ValueError:
        zoom = 2
    level = LEVEL_FOR_ZOOM.get(max(0, min(15, zoom)), 13)
    key = ("map", level, tuple(sorted((k, tuple(v)) for k, v in p.items() if k != "_")))

    strict = config.tier_strict_enabled()
    # agg_mode (?agg_mode=mean|count, default mean) picks how points/cells reduce their
    # underlying events' severities to one displayed tier -- see _group_tier(). t_yellow/
    # t_red are resolved here (previously only needed inside _locations()) so the 'mean'
    # branch has the current color_mode's own cuts to compare each mean against.
    agg_mode = _agg_mode(p)
    mode = _color_mode(p)
    t_yellow, t_red = _tier_cuts(mode, p=p)
    critical_min, elevated_min = _agg_thresholds(p)

    def build():
        t0 = time.time()
        rows = _locations(p)
        cells = {}
        points = []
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
                # agg_mode='count' (see _group_tier): a point's colour comes from its own
                # critical/elevated counts (cell_tier), never from averaging its events'
                # severities down. agg_mode='mean' (the default): tier() on `sev` itself.
                # Either way `sev` (the mean) stays in the payload for the tooltip/analytics.
                # See SEVERITY_TIERING_SPEC.md.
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
            cell = s2.cell_of(lat, lon, level)
            c = cells.get(cell.token)
            if c is None:
                c = cells[cell.token] = {
                    "token": cell.token, "poly": [[round(a, 5), round(b, 5)]
                                                  for a, b in cell.corners()],
                    "n": 0, "url_keys": set() if url_keys is not None else None,
                    "sev_sum": 0.0, "sev_n": 0, "sev_max": 0.0, "n_growing": 0, "n_fitted": 0, "n_loc": 0,
                    "critical_count": 0, "elevated_count": 0, "casualty_flag": False,
                }
            # In distinct-URL mode (url_keys present), a cell's count is the UNION of its
            # locations' URL sets, not the sum of their sizes -- one article often covers events
            # at more than one location in the same cell, and summing would count that shared
            # URL once per location rather than once for the cell (see
            # _attach_distinct_url_counts's docstring for the live discrepancy this caught: 179
            # summed vs 159 actually distinct). Outside that mode, c["n"] is still the plain
            # summed raw event count, as it always was.
            if url_keys is not None and c["url_keys"] is not None:
                c["url_keys"] |= url_keys
            else:
                c["n"] += n
            # Each location's sev is the mean over its RAW events, so weight it by the raw
            # count and divide by the raw total -- the cell's true event mean. Dividing a
            # sum weighted by per-location distinct-URL counts by the cell's URL union (which
            # is smaller whenever locations share articles) inflated coarse cells' means by up
            # to 3x, so a cell could show red while every finer cell inside it was green/yellow.
            raw = r.get("n_raw", n)
            c["sev_sum"] += sev * raw
            c["sev_n"] += raw
            c["sev_max"] = max(c["sev_max"], float(r["sev_max"] or 0))
            # critical_count/elevated_count sum across locations (a count is a count
            # regardless of which location in the cell it happened at); casualty_flag ORs.
            # None of this needs url_keys' union-of-sets machinery -- plain counters/OR fold
            # correctly with simple per-location addition. See SEVERITY_TIERING_SPEC.md.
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
                # Same rule as points, via the same _group_tier() call: agg_mode='count'
                # means a cell with even one qualifying critical event is red no matter how
                # many routine events surround it (see cell_tier's docstring); agg_mode='mean'
                # (the default) means tier() on the cell's own mean severity decides instead.
                # `sev`/`sev_max` stay in the payload for the tooltip/analytics either way.
                "sev": round(sev, 3), "sev_max": round(c["sev_max"], 3),
                "tier": _group_tier(agg_mode, sev, t_yellow, t_red, c["critical_count"],
                                     c["elevated_count"], c["casualty_flag"], strict,
                                     critical_min, elevated_min),
                "critical_count": c["critical_count"], "elevated_count": c["elevated_count"],
                "casualty_flag": c["casualty_flag"],
                "growth": round(grow, 2),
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


# A null cache result is only trusted once its first_seen_at is at least this old --
# see MENTION_CACHE_SCHEMA_SQL's docstring on why first_seen_at, specifically, is what a
# recheck is measured against, not the most recent check.
CACHE_NULL_SETTLE_HOURS = 72

# One INSERT per batch, not one per row (autocommit connection, so N rows would be N
# round trips) and not all-in-one (a first-ever cold-cache resolve can be tens of
# thousands of rows -- one INSERT with that many VALUES tuples is its own kind of slow
# statement to plan/execute).
CACHE_UPSERT_BATCH_SIZE = 1000


def _cache_upsert_mentions(resolved, *, title_resolved):
    """Persist newly-live-resolved results into mention_cache.event_urls. first_seen_at
    is deliberately left out of the UPDATE SET list below -- Postgres keeps the
    existing row's value on conflict, which is what anchors CACHE_NULL_SETTLE_HOURS to
    "how long has this been null", not "how long since it was last rechecked".

    ``title_resolved`` marks whether *this* batch was resolved with a real title lookup
    (see _resolve_mention_urls_live's ``need_title``) -- a later call with need_title=True
    for the same gid must overwrite both url and title_resolved (COALESCE would wrongly
    keep a stale False from a previous fast/no-title pass); a fast/no-title pass, by
    contrast, must never downgrade a row some earlier call already resolved with a title,
    so it ORs its own False in rather than assigning it outright."""
    if not resolved:
        return
    items = list(resolved.items())
    for i in range(0, len(items), CACHE_UPSERT_BATCH_SIZE):
        batch = items[i:i + CACHE_UPSERT_BATCH_SIZE]
        placeholders = ", ".join(["(%s, %s, %s, %s)"] * len(batch))
        params = [
            v for gid, info in batch
            for v in (gid, info.get("url"), info.get("title"), title_resolved)
        ]
        write_q(
            f"""INSERT INTO mention_cache.event_urls (globaleventid, url, title, title_resolved)
                VALUES {placeholders}
                ON CONFLICT (globaleventid) DO UPDATE
                   SET url = EXCLUDED.url,
                       title = CASE WHEN EXCLUDED.title_resolved
                                    THEN EXCLUDED.title ELSE mention_cache.event_urls.title END,
                       title_resolved = mention_cache.event_urls.title_resolved OR EXCLUDED.title_resolved""",
            tuple(params),
        )


def _resolve_mention_urls(gids, *, need_title=True, max_live_misses=None):
    """One URL (and, if ``need_title``, title) per globaleventid, backed by the permanent
    mention_cache.event_urls cache (see MENTION_CACHE_SCHEMA_SQL) -- checked first, so an
    event only ever needs the expensive three-tier lookup (_resolve_mention_urls_live)
    once in this system's lifetime per (need_title) mode, not once per viewport/date-range
    combination any admin happens to look at.

    A cached row's url is trusted immediately if non-null (a found mention doesn't
    un-exist); a cached null is trusted only once CACHE_NULL_SETTLE_HOURS old, since GDELT
    mentions keep arriving for a few days after an event is first ingested -- anything
    newer is treated as a miss and re-resolved. When ``need_title`` is true, a row cached
    without ``title_resolved`` is ALSO treated as a miss, even though its url is already
    known -- that's what lets api_events' click-through list always show a real title
    for an event the fast, title-skipping grid/count path already resolved, rather than
    silently settling for a blank one.

    ``max_live_misses``, when given, raises _TooManyUncachedEvents instead of running
    the live lookup if more than that many ids turn out to be uncached -- this is what
    lets _attach_distinct_url_counts bound one map request's worst-case latency
    regardless of how many total events are in view (see that function and
    MAX_LIVE_RESOLVE_MISSES). api_events' click-through list, already bounded to at
    most 1000 events by its own query, never passes this and always resolves live
    misses in full."""
    if not gids:
        return {}
    int_gids = [int(g) for g in gids]

    cached_rows = q(
        "SELECT globaleventid, url, title, title_resolved, first_seen_at "
        "FROM mention_cache.event_urls WHERE globaleventid = ANY(%s)",
        (int_gids,),
    )
    cutoff = datetime.now(timezone.utc) - timedelta(hours=CACHE_NULL_SETTLE_HOURS)
    mention_map = {}
    fresh_cached_gids = set()
    for r in cached_rows:
        gid = r["globaleventid"]
        settled = r["url"] is not None or (r["first_seen_at"] and r["first_seen_at"] <= cutoff)
        if settled and (not need_title or r["title_resolved"]):
            mention_map[gid] = {"url": r["url"], "title": r["title"]}
            fresh_cached_gids.add(gid)

    missing = [g for g in int_gids if g not in fresh_cached_gids]
    if not missing:
        return mention_map

    if max_live_misses is not None and len(missing) > max_live_misses:
        raise _TooManyUncachedEvents(len(missing))

    live = _resolve_mention_urls_live(missing, need_title=need_title)
    _cache_upsert_mentions(live, title_resolved=need_title)
    mention_map.update(live)
    return mention_map


def _gkg_titles(urls):
    """{url: title} for the GKG page titles of ``urls``, read from shaktidb_news ``raw.gdelt_gkg``
    (index on v2documentidentifier). filtered_table is in the `gdelt` database, so its URLs cannot
    be joined to GKG in SQL; callers look the titles up here instead. Titles are best-effort: any
    failure returns {} and the row simply has no title. First non-empty title per URL wins; titles are
    returned exactly as stored (HTML-encoded), like the old joined query did."""
    urls = [u for u in dict.fromkeys(urls) if u]
    if not urls:
        return {}
    try:
        rows = []
        for i in range(0, len(urls), 400):
            rows += q_news(
                f"SELECT g.v2documentidentifier AS url, {TITLE_EXPR} AS title "
                f"  FROM raw.gdelt_gkg g WHERE g.v2documentidentifier = ANY(%s)",
                (urls[i:i + 400],),
            )
    except Exception:  # noqa: BLE001 -- titles are optional
        logger.warning("GKG title lookup in shaktidb_news failed; continuing without titles", exc_info=True)
        return {}
    out = {}
    for r in rows:
        if r["title"] and r["url"] not in out:
            out[r["url"]] = r["title"]       # still HTML-encoded: callers unescape once, as before
    return out


def _resolve_mention_urls_live(gids, *, need_title=True):
    """The two-tier lookup itself, with no caching: this project's own filtered_table,
    then shaktidb_news's raw.gdelt_mentions/gdelt_gkg (see _resolve_news for why the second
    tier is a separate database; the `gdelt` database's raw.* tables are not read). Only ever called by
    _resolve_mention_urls, for whichever ids its cache check found missing/unsettled --
    call that function, not this one, unless you specifically need to bypass the cache.

    ``need_title=False`` (the grid/count path) drops the GKG title lookup and TITLE_EXPR
    extraction entirely and lets Postgres dedupe server-side with DISTINCT ON instead of
    a Python "first one wins" loop over every raw mention row -- measured ~24x faster
    (156s -> 6.4s for ~49,000 events) than the need_title=True form, since GKG's
    v2extrasxml column averages ~397 KB/row and the substring() in TITLE_EXPR has to
    scan all of it. api_events' click-through list always passes need_title=True: it
    needs real titles to display, and it's bounded to at most 1000 events anyway, so
    the slower form's cost there was never the problem this is solving."""
    mention_map = {}
    if not gids:
        return mention_map
    title_select = f", {TITLE_EXPR} AS title" if need_title else ""
    news_gkg_join = "LEFT JOIN raw.gdelt_gkg g ON g.v2documentidentifier = m.mentionidentifier" if need_title else ""

    def _title_of(mr):
        if not need_title:
            return None
        raw_title = mr.get("title")
        return html.unescape(raw_title).strip() if raw_title else None

    # 1. Primary mention URL from this project's own filtered_table. filtered_table lives in the `gdelt`
    # database and the GKG page titles live in shaktidb_news, so the two cannot be joined in one SQL
    # statement: the URLs come first and the titles are looked up by URL afterwards (_gkg_titles).
    if need_title:
        m_rows = q(
            f"""SELECT f.globaleventid, f.mentionidentifier AS url
                  FROM {FILTERED} f
                 WHERE f.globaleventid = ANY(%s) AND f.mentionidentifier IS NOT NULL
                 ORDER BY f.mentiontimedate""",
            ([int(g) for g in gids],),
        )
        titles = _gkg_titles([mr["url"] for mr in m_rows])
        for mr in m_rows:
            gid = mr["globaleventid"]
            if gid not in mention_map:
                mention_map[gid] = {"url": mr["url"], "title": _title_of({"title": titles.get(mr["url"])})}
    else:
        m_rows = q(
            f"""SELECT DISTINCT ON (f.globaleventid) f.globaleventid, f.mentionidentifier AS url
                  FROM {FILTERED} f
                 WHERE f.globaleventid = ANY(%s) AND f.mentionidentifier IS NOT NULL
                 ORDER BY f.globaleventid, f.mentiontimedate""",
            ([int(g) for g in gids],),
        )
        for mr in m_rows:
            mention_map[mr["globaleventid"]] = {"url": mr["url"], "title": None}

    # 2. Fallback to the GDELT mentions/GKG in shaktidb_news (raw.gdelt_*) for any events filtered_table has
    # no row for yet. This is the only raw GDELT copy this code reads; the `gdelt` database's own raw.*
    # tables are no longer queried. Ids go in as strings -- raw.gdelt_mentions.globaleventid is text
    # (passing ints raised "operator does not exist: text = integer" whenever this tier was
    # actually reached; tier 1 covering most real queries is presumably why this went
    # unnoticed until measured directly against live data).
    missing = [g for g in gids if g not in mention_map]
    if missing:
        str_missing = [str(g) for g in missing]
        if need_title:
            m_rows = q_news(
                f"""SELECT m.globaleventid, m.mentionidentifier AS url{title_select}
                      FROM raw.gdelt_mentions m
                      {news_gkg_join}
                     WHERE m.globaleventid = ANY(%s) AND m.mentionidentifier IS NOT NULL
                     ORDER BY m.mentiontimedate""",
                (str_missing,),
            )
            for mr in m_rows:
                gid = int(mr["globaleventid"]) if str(mr["globaleventid"]).isdigit() else mr["globaleventid"]
                if gid not in mention_map:
                    mention_map[gid] = {"url": mr["url"], "title": _title_of(mr)}
        else:
            m_rows = q_news(
                """SELECT DISTINCT ON (m.globaleventid) m.globaleventid, m.mentionidentifier AS url
                     FROM raw.gdelt_mentions m
                    WHERE m.globaleventid = ANY(%s) AND m.mentionidentifier IS NOT NULL
                    ORDER BY m.globaleventid, m.mentiontimedate""",
                (str_missing,),
            )
            for mr in m_rows:
                gid = int(mr["globaleventid"]) if str(mr["globaleventid"]).isdigit() else mr["globaleventid"]
                mention_map[gid] = {"url": mr["url"], "title": None}
    return mention_map


def api_events(p):
    """The individual events behind one dot, or behind one whole clicked grid cell, for the
    click-through panel. Each row also carries its own mention `url`/`title` (_resolve_mention_urls,
    same two-step lookup as _resolve_news: this project's filtered_table, then shaktidb_news
    raw.gdelt_mentions), without a separate /api/s2/news round trip. Rows are deduped at the
    GDELT-event grain (see the DISTINCT ON below), not the URL grain -- one article routinely
    covers several distinct events -- so the frontend dedupes again by resolved URL
    (src/pages/S2Grid/eventUrl.js) before counting "how many URLs".

    The row LIST is capped at ``limit`` (query param, default 1000, clamped to
    [1, EVENTS_MAX_LIMIT]) -- the frontend's "LOAD MORE" control re-requests with a higher
    limit rather than paginating, since a human browsing a click-through panel was never
    going to want more than a couple thousand rows total. ``total_events``/``distinct_url_count``
    below are always computed over the FULL matching set regardless of ``limit`` -- a busy
    cell/selection over a wide date range routinely has many more underlying events than any
    reasonable display limit (confirmed against live data: a single cell over a 1-week span
    had 9,113 raw rows), and capping the count at the display limit would silently disagree
    with _locations' own dot/cell count, which has no such cap.

    _locations reuses this same resolution (via _resolve_mention_urls) to count distinct URLs
    per dot/cell up front, whenever the current view is small enough (URL_RESOLVE_MAX_EVENTS) --
    see that function.

    GDELT frequently codes one reported incident as several rows differing only in which
    (reciprocal) actor pair was extracted at the same place and minute -- the `DISTINCT ON`
    below collapses those server-side (least/greatest(actor1,actor2) makes A->B and B->A share
    a row). Same dedup shape as _locations/api_series, so a location's or bucket's event count
    always matches what this panel actually lists."""
    mode = _color_mode(p)
    sev_expr = SEV_EXPR_BY_MODE[mode]
    t_yellow, t_red = _tier_cuts(mode, p=p)
    frag, prm, scope = _location_or_cell_filter(p)
    if scope == "world":
        return {"scope": scope, "events": [], "total_events": 0, "distinct_url_count": 0}
    # ::real matters -- lat/lon are float4, and comparing them against a float8 literal
    # (which is what a Python float arrives as) never matches.
    where = ["b.is_point_location"] + frag
    params = list(prm)
    cfrag, cprm = _code_filter(p)
    where += cfrag
    params += cprm

    dedup_cte = f"""
        SELECT DISTINCT ON (
            b.lat, b.lon,
            date_trunc('minute', b.dateadded_ts),
            coalesce(b.eventrootcode, b.eventcode),
            least(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
            greatest(coalesce(b.actor1code, ''), coalesce(b.actor2code, ''))
        )
        b.globaleventid, b.dateadded_ts, b.fullname, b.lat, b.lon,
        b.actor1code, b.actor2code, b.quadclass, b.goldsteinscale, b.n_mentions,
        b.tone_mean, b.cas_kill, b.cas_wound, b.cas_arrest,
        {sev_expr} AS sev, d.decay_state, d.half_life_hours,
        b.eventcode, b.eventrootcode, b.decision_kind AS classification_method
        FROM filtered_ecv2_prod_metrics.event_base b
        LEFT JOIN filtered_ecv2_prod_metrics.event_decay d ON d.globaleventid = b.globaleventid
       WHERE {' AND '.join(where)}
       ORDER BY b.lat, b.lon,
                date_trunc('minute', b.dateadded_ts),
                coalesce(b.eventrootcode, b.eventcode),
                least(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
                greatest(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
                -- globaleventid: deterministic tiebreaker, see _locations' matching comment
                b.n_mentions DESC NULLS LAST, b.globaleventid
    """
    try:
        limit = int((p.get("limit") or ["1000"])[0])
    except ValueError:
        limit = 1000
    limit = max(1, min(EVENTS_MAX_LIMIT, limit))

    # Displayed rows, capped at `limit`, LEFT JOINed against the mention cache in the same
    # query as the capping itself -- same fusion reasoning as all_rows/_attach_distinct_
    # url_counts below, just with need_title=True (see _resolve_joined_rows), since this is
    # the list a human actually reads and needs a real title, not just a URL to dedupe on.
    rows = q(
        f"""WITH raw_ev AS ({dedup_cte}),
                 capped AS (
                     SELECT * FROM raw_ev
                      ORDER BY sev DESC NULLS LAST, n_mentions DESC NULLS LAST
                      LIMIT {limit}
                 )
            SELECT capped.*, c.url, c.title, c.title_resolved, c.first_seen_at
              FROM capped
              LEFT JOIN mention_cache.event_urls c ON c.globaleventid = capped.globaleventid""",
        tuple(params),
    )

    # Every matching event, unbounded, LEFT JOINed against the mention cache in the SAME
    # query -- see _resolve_joined_rows and _attach_distinct_url_counts' docstring for why
    # this is fused rather than a separate cache-check round trip. The same disproportionate
    # cost showed up here too on live data: a 1-day selection with only 133 total events
    # still took ~2.5s before this fix, because a second full connection+query round trip
    # has real fixed overhead regardless of how few ids it's actually checking.
    all_rows = q(
        f"""WITH raw_ev AS ({dedup_cte})
            SELECT r.globaleventid, r.fullname, r.eventcode, c.url, c.title, c.first_seen_at
              FROM raw_ev r
              LEFT JOIN mention_cache.event_urls c ON c.globaleventid = r.globaleventid""",
        tuple(params),
    )
    total_events = len(all_rows)
    full_mention_map = _resolve_joined_rows(all_rows, max_live_misses=MAX_LIVE_RESOLVE_MISSES)
    if full_mention_map is None:
        # Same graceful degrade as _attach_distinct_url_counts: None tells the frontend this
        # wasn't computed (too many uncached events to resolve on the spot), rather than a
        # wrong number -- it falls back to deduping whatever's in the capped, displayed list.
        distinct_url_count = None
    else:
        distinct_url_count = len({
            _url_key(full_mention_map.get(r["globaleventid"]), r["fullname"], r["eventcode"])
            for r in all_rows
        })

    # No max_live_misses here: `rows` is already bounded by `limit` (<= EVENTS_MAX_LIMIT),
    # so unlike the unbounded all_rows/_attach_distinct_url_counts passes there is no
    # "how long would this take" concern large enough to need a bail-out.
    mention_map = _resolve_joined_rows(rows, need_title=True)

    for r in rows:
        r["dateadded_ts"] = r["dateadded_ts"].isoformat() if r["dateadded_ts"] else None
        r["sev"] = round(float(r["sev"] or 0), 3)
        r["tier"] = tier(r["sev"], t_yellow, t_red)
        r["description"] = CODE_NAMES.get(r["eventcode"] or "", "")
        m_info = mention_map.get(r["globaleventid"], {})
        r["url"] = m_info.get("url")
        r["title"] = m_info.get("title")
        # Transient join columns, not part of the API's response shape.
        r.pop("title_resolved", None)
        r.pop("first_seen_at", None)
    return {
        "scope": scope, "events": rows,
        "total_events": total_events, "distinct_url_count": distinct_url_count,
    }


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
    """Bounds for the calendar. min()/max() on an indexed column, so this is free.

    tiers/color_mode reflect ?color_mode (default goldstein, see _color_mode) so the frontend
    legend's cutoff labels always match whichever mode is currently selected. Under 'goldstein',
    ?goldstein_red/?goldstein_green (see _goldstein_bounds) also shift `tiers` -- goldstein_bounds
    echoes back the effective (possibly clamped/defaulted) values actually used, and
    goldstein_defaults gives the frontend one source of truth for its threshold bar's reset
    button rather than hardcoding -2/+2 a second time. Under 'weighted', ?weighted_yellow/
    ?weighted_red (see _weighted_bounds) shift `tiers` the same way -- weighted_bounds/
    weighted_defaults echo those back identically to goldstein_bounds/goldstein_defaults, for
    the frontend's weighted-mode threshold bar. agg_mode (?agg_mode, default mean, see
    _agg_mode) is echoed back the same way -- orthogonal to color_mode, it doesn't change
    `tiers` itself, only which rule (mean vs count) combines a group's events into one tier.
    Under agg_mode='count', ?agg_critical_min/?agg_elevated_min (see _agg_thresholds) shift how
    many corroborating events cell_tier() requires -- agg_thresholds/agg_defaults echo those
    back the same way goldstein_bounds/goldstein_defaults do, for the frontend's own
    aggregation threshold bar."""
    mode = _color_mode(p)
    t_yellow, t_red = _tier_cuts(mode, p=p)
    g_red, g_green = _goldstein_bounds(p)
    w_yellow, w_red = _weighted_bounds(p)
    agg_mode = _agg_mode(p)
    critical_min, elevated_min = _agg_thresholds(p)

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
            "tiers": {"yellow": t_yellow, "red": t_red},
            "color_mode": mode,
            "goldstein_bounds": {"red": g_red, "green": g_green},
            "goldstein_defaults": {"red": GOLDSTEIN_RED_DEFAULT, "green": GOLDSTEIN_GREEN_DEFAULT},
            "weighted_bounds": {"yellow": w_yellow, "red": w_red},
            "weighted_defaults": {"yellow": WEIGHTED_YELLOW_DEFAULT, "red": WEIGHTED_RED_DEFAULT},
            "agg_mode": agg_mode,
            "agg_thresholds": {"critical_min": critical_min, "elevated_min": elevated_min},
            "agg_defaults": {"critical_min": AGG_CRITICAL_MIN_DEFAULT,
                              "elevated_min": AGG_ELEVATED_MIN_DEFAULT},
        }
    return cached(
        ("meta", mode, g_red, g_green, w_yellow, w_red, agg_mode, critical_min, elevated_min),
        build,
    )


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
    mode = _color_mode(p)
    sev_expr = SEV_EXPR_BY_MODE[mode]
    t_yellow, t_red = _tier_cuts(mode, p=p)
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
        -- Same DISTINCT ON as api_events / _locations: without it, a bucket's n counted every
        -- raw reciprocal/swapped-actor-pair row GDELT emits for one incident, which disagreed
        -- with the deduped event list the click-through panel shows for the same window.
        raw_ev AS (
            SELECT DISTINCT ON (
                b.lat, b.lon,
                date_trunc('minute', b.dateadded_ts),
                coalesce(b.eventrootcode, b.eventcode),
                least(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
                greatest(coalesce(b.actor1code, ''), coalesce(b.actor2code, ''))
            )
            b.hour_bucket, b.quadclass, b.n_mentions, b.tone_mean,
            b.cas_kill, b.cas_wound, b.cas_arrest, b.cas_affect,
            {sev_expr} AS sev
            FROM filtered_ecv2_prod_metrics.event_base b
           WHERE {' AND '.join(where)}
             AND b.hour_bucket >= %s AND b.hour_bucket < %s
           ORDER BY b.lat, b.lon,
                    date_trunc('minute', b.dateadded_ts),
                    coalesce(b.eventrootcode, b.eventcode),
                    least(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
                    greatest(coalesce(b.actor1code, ''), coalesce(b.actor2code, '')),
                    -- globaleventid: deterministic tiebreaker, see _locations' matching comment
                    b.n_mentions DESC NULLS LAST, b.globaleventid
        ),
        ev AS (
            SELECT date_trunc('hour', r.hour_bucket)
                     - make_interval(hours =>
                         (extract(hour FROM r.hour_bucket)::int %% {hours}))   -- %% : literal
                                                                              -- modulo, not a
                                                                              -- psycopg slot
                   AS t,
                   count(*) AS n,
                   sum(r.n_mentions) AS n_mentions,
                   avg(r.sev) AS sev_mean,
                   count(*) FILTER (WHERE r.sev >= {t_red}) AS n_red,
                   count(*) FILTER (WHERE r.sev >= {t_yellow}
                                      AND r.sev < {t_red}) AS n_yellow,
                   count(*) FILTER (WHERE r.sev < {t_yellow}) AS n_green,
                   avg(r.tone_mean) AS tone_mean,
                   count(*) FILTER (WHERE r.quadclass = 1) AS n1,
                   count(*) FILTER (WHERE r.quadclass = 2) AS n2,
                   count(*) FILTER (WHERE r.quadclass = 3) AS n3,
                   count(*) FILTER (WHERE r.quadclass = 4) AS n4,
                   -- Events *carrying* a casualty reading, never the sum of the readings:
                   -- V1COUNTS is document-grain and one casualty document is attributed to
                   -- 10.58 events on average (D-003), so a sum is meaningless by construction.
                   count(*) FILTER (WHERE r.cas_kill IS NOT NULL OR r.cas_wound IS NOT NULL
                                       OR r.cas_arrest IS NOT NULL
                                       OR r.cas_affect IS NOT NULL) AS n_cas
              FROM raw_ev r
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

        # Full-window totals, captured BEFORE the trailing-bucket trim below -- so the summary
        # counts every event actually in [t0, t1), matching what api_events (the click-through
        # event/URL list, which applies no such trim) reports for the same selection. Only the
        # chart BARS drop the partial final bucket; if the summary did too, the two panels would
        # show different event counts for what a user reads as the same selection.
        tot = sum(r["n"] for r in rows)
        total_mentions = sum(r["n_mentions"] for r in rows)
        sev_num = sum((float(r["sev_mean"]) if r["sev_mean"] is not None else 0) * r["n"]
                      for r in rows)
        total_green = sum(r["n_green"] for r in rows)
        total_yellow = sum(r["n_yellow"] for r in rows)
        total_red = sum(r["n_red"] for r in rows)
        total_q1 = sum(r["n1"] for r in rows)
        total_q2 = sum(r["n2"] for r in rows)
        total_q3 = sum(r["n3"] for r in rows)
        total_q4 = sum(r["n4"] for r in rows)
        total_cas = sum(r["n_cas"] for r in rows)
        q_tot = total_q1 + total_q2 + total_q3 + total_q4

        # The clamp still leaves a *partial* final bucket (a 12-hour bucket holding one hour of
        # data). Drop it from the chart BARS only, rather than plot a fraction as if it were a
        # whole bucket -- the totals above already captured the true, untrimmed counts.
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

        summary = {
            "n_events": tot,
            "n_mentions": total_mentions,
            "n_buckets": len(out),
            "n_quiet_buckets": sum(1 for b in out if b["n"] == 0),
            "sev_mean": round(sev_num / tot, 3) if tot else None,
            "green": total_green,
            "yellow": total_yellow,
            "red": total_red,
            "vel_mean": round(tot / (days * 24), 3),
            # Rate metrics stay scoped to the displayed (trimmed) bars -- a velocity/acceleration
            # computed against the dropped partial bucket would be artificially low for the exact
            # reason that bucket isn't shown on the chart.
            "vel_peak": round(max((b["vel"] for b in out), default=0), 3),
            "acc_peak": round(max((b["acc"] for b in out), default=0), 3),
            "acc_trough": round(min((b["acc"] for b in out), default=0), 3),
            "conflict_share": round((total_q3 + total_q4) / q_tot, 4) if q_tot else None,
            "material_conflict_share": round(total_q4 / q_tot, 4) if q_tot else None,
            "n_cas": total_cas,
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
            logger.warning("series cache warmer error: %r", exc)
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
    mode = _color_mode(p)
    sev_expr = SEV_EXPR_BY_MODE[mode]
    t_yellow, t_red = _tier_cuts(mode, p=p)
    # b.* alone leaves the classifier's audit-trail column under its raw name
    # (decision_kind) -- api_events aliases the same column to
    # classification_method (the name the metrics panel's "Classified by" row
    # actually reads), so alias it here too rather than serving two endpoints
    # with two different names for one column.
    ev = q(f"""SELECT b.*, {sev_expr} AS sev, b.decision_kind AS classification_method,
                      d.lambda, d.half_life_hours, d.fit_r2,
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
    e["tier"] = tier(e["sev"], t_yellow, t_red)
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

    URLs, times and tone come from this project's filtered table (in the `gdelt` database). The
    page title exists only in GKG, which is read from shaktidb_news ``raw.gdelt_gkg`` (indexed on
    v2documentidentifier) by URL -- the two tables are in different databases, so they are looked
    up in two steps rather than joined. Join path is the one validated route:
    events -> mentions.mentionidentifier = gkg.v2documentidentifier. The filtered table has no
    mentionsourcename either, so the outlet is the URL's host.
    """
    if not gids:
        return []
    rows = q(
        f"""SELECT f.globaleventid, f.mentionidentifier AS url, f.mentiontimedate,
                   f.mentiondoctone
              FROM {FILTERED} f
             WHERE f.globaleventid = ANY(%s) AND f.mentionidentifier IS NOT NULL
             ORDER BY f.mentiontimedate
             LIMIT 120""",
        ([int(g) for g in gids],),
    )
    if rows:
        titles = _gkg_titles([r["url"] for r in rows])
        rows = [dict(r, title=titles.get(r["url"])) for r in rows]

    # This project's own filtered.filtered_table (classify_gdelt_events.py's output) can lag
    # filtered_ecv2_prod_metrics.event_base by a large stretch of globaleventids -- as of this writing, a
    # total gap: nothing event_base currently serves is old enough for filtered_table to cover
    # yet (see README/METRICS.md). Rather than show "no article found" for events that in fact
    # have coverage, fall back to shaktidb_news: its raw.gdelt_mentions/gdelt_gkg are the one raw
    # GDELT copy this code reads (the `gdelt` database's own raw.* tables are not queried).
    # Only reached if filtered_table has nothing for these gids.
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
    # with identical titles on different affiliate domains. Collapse near-duplicate titles
    # (not just byte-identical ones -- affiliate republishes routinely reword or truncate the
    # headline, e.g. "X pays tribute to 'brave personnel'" vs "X Pays Tribute at Police
    # Memorial"), keep the first URL, and count the rest as extra coverage. Capped at 120 rows
    # (the query above), so the O(n*unique) scan below is at most ~120x25 comparisons -- cheap.
    news = []
    for r in rows:
        # Page titles arrive HTML-encoded ("&#x2014;", "&amp;"). Decode once here so the browser
        # escapes a real character rather than re-escaping the entity into visible mojibake.
        t = html.unescape(r["title"] or "").strip()
        norm = _normalize_title(t)
        match = next((item for item in news if _titles_match(norm, item["_norm"], r["url"], item["url"])), None)
        if match is not None:
            match["n_copies"] += 1
            continue
        news.append({
            "title": t or None,
            "url": r["url"],
            "source": _host(r["url"]),
            "gid": r["globaleventid"],
            "when": _mention_when(r["mentiontimedate"]),
            "tone": (round(float(r["mentiondoctone"]), 1)
                     if r["mentiondoctone"] is not None else None),
            "n_copies": 1,
            "_norm": norm,
        })
    for item in news:
        del item["_norm"]
    return news[:25]


def _normalize_title(title):
    """Lowercased, punctuation-stripped title text, for comparing across affiliate rewrites."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", title.lower())).strip()


def _titles_match(norm_a, norm_b, url_a, url_b, ratio_threshold=0.70):
    """Same story if the exact same URL was mentioned twice, one normalized title is a
    (long-enough) prefix of the other -- affiliate copies are routinely truncated at a word
    boundary -- or the two are simply close by sequence similarity (reordered clauses, a
    swapped quote, a trailing outlet name).

    0.70 was picked against one real cell's own headlines: two reworded copies of the same
    "Governor pays tribute" story scored 0.705, while two genuinely distinct stories sharing an
    actor name ("Congress opposes FCRA bill" vs "opposition stands on Delimitation bill", both
    quoting Kharge) scored 0.33-0.62. Not derived from a larger sample -- pure sequence-ratio
    matching on short headlines will still miss some true duplicates (heavily reworded titles)
    and could in principle over-merge two unrelated stories that happen to share most of their
    words; there is no semantic understanding here, just character-run overlap.
    """
    if url_a and url_b and url_a == url_b:
        return True
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    shorter, longer = (norm_a, norm_b) if len(norm_a) <= len(norm_b) else (norm_b, norm_a)
    if len(shorter) >= 12 and longer.startswith(shorter):
        return True
    return difflib.SequenceMatcher(None, norm_a, norm_b).ratio() >= ratio_threshold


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

-- Alert rules belong to a user_id, not a free-typed email, so a rule reads as "notify
-- Alice", not "notify whoever typed an address in that one day". This table is *mirrored*
-- from app_users (the platform's real accounts, in shaktidb_news -- see _sync_alert_users
-- in api_alert_users below), not authoritative on its own: it exists only because alerts.*
-- lives in a different database than app_users, so a real FK across the two isn't possible.
CREATE TABLE IF NOT EXISTS alerts.users (
    id         SERIAL PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    email      TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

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

-- Additive: which severity formula/cuts a rule's colour decisions use (see SEV_EXPR_BY_MODE /
-- TIER_CUTS_BY_MODE in service.py) -- 'goldstein' (default, the full -10..+10 Goldstein-scale
-- gradient) or 'weighted' (the original ALPHA/BETA/GAMMA blend). Captured at rule-creation time
-- from whatever the map's own colour-mode toggle was set to, so a tier rule fires against the
-- same definition of "red"/"yellow"/"green" the user was looking at when they drew it, and stays
-- that way even if they flip their own view later. NOT NULL DEFAULT 'goldstein' so every rule
-- created before this column existed is treated as the new default mode.
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS color_mode TEXT NOT NULL DEFAULT 'weighted';

-- Additive: the user-adjustable Goldstein red/green thresholds (see the frontend's threshold
-- bar, GOLDSTEIN_RED_DEFAULT/GOLDSTEIN_GREEN_DEFAULT, _tier_cuts) a 'goldstein'-mode rule was
-- drawn against -- below goldstein_red is red, above goldstein_green is green, amber in
-- between. Meaningless (and ignored, see _tier_cuts) for a 'weighted'-mode rule, but stored on
-- every rule regardless of color_mode for the same reason color_mode itself is: one row shape,
-- simpler than a nullable pair that only sometimes applies. Defaults match
-- GOLDSTEIN_RED_DEFAULT/GOLDSTEIN_GREEN_DEFAULT exactly, so a rule created before this column
-- existed evaluates identically to how it always did.
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS goldstein_red REAL NOT NULL DEFAULT -2;
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS goldstein_green REAL NOT NULL DEFAULT 2;

-- Additive: the user-adjustable weighted-mode yellow/red thresholds (see the frontend's
-- WeightedThresholdBar, WEIGHTED_YELLOW_DEFAULT/WEIGHTED_RED_DEFAULT, _tier_cuts) a
-- 'weighted'-mode rule was drawn against -- same shape as goldstein_red/goldstein_green above,
-- just already in the [0,1] risk-space SEV_EXPR_WEIGHTED produces rather than raw Goldstein
-- units. Meaningless (and ignored, see _tier_cuts) for a 'goldstein'-mode rule, but stored on
-- every rule regardless of color_mode for the same one-row-shape reason. Defaults match
-- WEIGHTED_YELLOW_DEFAULT/WEIGHTED_RED_DEFAULT (== TIER_YELLOW/TIER_RED) exactly, so a rule
-- created before this column existed evaluates identically to how it always did.
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS weighted_yellow REAL NOT NULL DEFAULT 0.34;
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS weighted_red REAL NOT NULL DEFAULT 0.67;

-- Additive: which group-aggregation rule (see _group_tier/AGG_MODES) a tier rule's colour
-- decisions use -- 'mean' (default, the original arithmetic-mean-of-the-group behaviour) or
-- 'count' (cell_tier()'s non-compensatory rule). Orthogonal to color_mode -- captured at
-- rule-creation time from whatever the map's own aggregation toggle was set to, same reasoning
-- as color_mode itself, and same DEFAULT 'mean' applied uniformly (including to rules created
-- before this column existed) rather than trying to preserve their old count-based behaviour --
-- matches how color_mode's own DEFAULT 'goldstein' was applied uniformly rather than
-- defaulting legacy rows to 'weighted'.
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS agg_mode TEXT NOT NULL DEFAULT 'mean';

-- agg_mode='count' rules' own user-adjustable corroboration counts (see AGG_CRITICAL_MIN_KEY/
-- AGG_ELEVATED_MIN_KEY/_agg_thresholds and the frontend's aggregation threshold bar) -- how many
-- of the watched cell's OWN critical/elevated events (cell_tier()) are required before it's
-- marked red/amber. Captured at rule-creation time the same way goldstein_red/goldstein_green
-- are; ignored entirely for a 'mean'-mode rule. DEFAULT 1 reproduces cell_tier()'s original,
-- most-sensitive behaviour for every rule, including ones created before these columns existed.
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS agg_critical_min INTEGER NOT NULL DEFAULT 1;
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS agg_elevated_min INTEGER NOT NULL DEFAULT 1;

-- Ad-hoc alert recipients: an email typed straight into the "Alert user"
-- picker's + button, with no platform account behind it. Deliberately its
-- own table rather than a row in alerts.users -- a raw email has no name to
-- key on (alerts.users.name is UNIQUE and drives _sync_alert_users()'s
-- upsert from app_users), and it must never masquerade as a real login-
-- bearing account in User Management or get swept up by that mirror.
CREATE TABLE IF NOT EXISTS alerts.temp_recipients (
    id         SERIAL PRIMARY KEY,
    email      TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- A rule now names its recipient one of two ways: a real alerts.users row
-- (user_id) or an ad-hoc alerts.temp_recipients row (temp_recipient_id).
-- user_id was NOT NULL above; relaxed via this idempotent ALTER (a no-op if
-- already nullable) since a temp-recipient rule has none. api_alert_rules_post
-- enforces "exactly one of the two is set" in application code rather than a
-- CHECK constraint, matching how user_id was already validated there.
ALTER TABLE alerts.rules ALTER COLUMN user_id DROP NOT NULL;
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS temp_recipient_id INTEGER
    REFERENCES alerts.temp_recipients(id) ON DELETE CASCADE;

-- Additional raw email addresses a rule also notifies, beyond its one
-- "primary" user_id/temp_recipient_id above. Plain TEXT[], not more
-- alerts.temp_recipients rows: these have no picker entry of their own (the
-- ad-hoc "Send To" field accepts a comma/semicolon-separated batch in one
-- go -- the first address becomes the primary recipient the existing
-- single-select binds to, the rest land here) and are never something
-- another rule would reuse from a dropdown.
ALTER TABLE alerts.rules ADD COLUMN IF NOT EXISTS extra_emails TEXT[] NOT NULL DEFAULT '{}';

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

-- Additive, tier-rule only: every unique article URL behind the tier this alert just fired
-- INTO (green->yellow logs yellow's/elevated events' URLs, yellow->red logs red's/critical
-- events' URLs -- never both, and never the tier being left), each as {"url", "detected_at"}
-- with detected_at a raw UTC ISO timestamp (see _unique_tier_urls) -- API consumers format it
-- for display themselves (the frontend converts to IST, same as triggered_at); the emailed
-- alert does its own IST conversion at render time (_format_alert_email). NULL for every
-- 'event'-type row and for tier rows logged before this column existed.
ALTER TABLE alerts.log ADD COLUMN IF NOT EXISTS tier_urls JSONB;

-- Mirrors alerts.rules.temp_recipient_id: which ad-hoc recipient this fired
-- alert belonged to, for rules with no real alerts.users row behind them.
ALTER TABLE alerts.log ADD COLUMN IF NOT EXISTS temp_recipient_id INTEGER
    REFERENCES alerts.temp_recipients(id) ON DELETE SET NULL;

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

-- One-time cleanup: alerts.users used to seed three hardcoded placeholder identities
-- ("Analyst 1"/"Analyst 2"/"Ops Desk") before User Management existed to sync real
-- accounts from (see _sync_alert_users). Drop them now, but only the ones no rule was ever
-- pointed at -- alerts.rules.user_id is ON DELETE CASCADE, and a placeholder somebody
-- actually built a rule against should keep working rather than silently lose that rule.
DELETE FROM alerts.users u
 WHERE u.name IN ('Analyst 1', 'Analyst 2', 'Ops Desk')
   AND u.email IN ('venkatramanaoffll@gmail.com', 'babusankar5474@gmail.com', 'ops@example.com')
   AND NOT EXISTS (SELECT 1 FROM alerts.rules r WHERE r.user_id = u.id)
   AND NOT EXISTS (SELECT 1 FROM alerts.log l WHERE l.user_id = u.id);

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
    """A write path in this app -- alerts.*/mention_cache.* only, never
    filtered_ecv2_prod_metrics.*/filtered.*/raw.*. Deliberately a separate function from
    q(): that connection is opened read_only and always will be; this one is autocommit
    and is never used against anything but those two schemas."""
    with psycopg.connect(_dsn(), row_factory=dict_row, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else []


def ensure_alerts_schema():
    write_q(ALERTS_SCHEMA_SQL)


# A permanent cache of _resolve_mention_urls' three-tier lookup, keyed by globaleventid --
# see that function for why this exists (a single 1-week map view resolving ~46,800 events
# live took 156s; caching means that only ever happens once per event, system-wide, not
# once per viewport/date-range combination any admin happens to look at).
MENTION_CACHE_SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS mention_cache;

-- url/title NULL means "no mention found as of first_seen_at" -- a real, cacheable
-- answer for an event old enough that GDELT's mention ingestion has settled, but
-- possibly premature for a very recent one (mentions keep arriving for a few days
-- after an event is first ingested). first_seen_at is set once, on first INSERT, and
-- deliberately never bumped by the ON CONFLICT UPDATE _resolve_mention_urls issues on a
-- recheck -- that is what lets a null result "age out" into being trusted after
-- CACHE_NULL_SETTLE_HOURS, rather than being reset to "still new" every time it happens
-- to be looked up again.
CREATE TABLE IF NOT EXISTS mention_cache.event_urls (
    globaleventid BIGINT PRIMARY KEY,
    url           TEXT,
    title         TEXT,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- title_resolved distinguishes "resolved via the fast, title-skipping path the map/grid
-- distinct-URL count uses" (false) from "resolved with a real title lookup, the way
-- api_events' click-through list needs" (true) -- dropping the GKG title join is most of
-- what makes the fast path ~24x cheaper (measured: 156s -> 6.4s for ~49,000 events), but a
-- row cached that way has no title yet. _resolve_mention_urls treats a false row as a miss
-- only for a caller that actually asked for a title, so the click-through list never shows
-- a blank title for an event the grid already touched -- it just resolves title for those
-- specific ids on demand, same as if nothing had been cached at all.
ALTER TABLE mention_cache.event_urls ADD COLUMN IF NOT EXISTS title_resolved BOOLEAN NOT NULL DEFAULT false;
"""


def ensure_mention_cache_schema():
    write_q(MENTION_CACHE_SCHEMA_SQL)


MENTION_CACHE_WARM_INTERVAL = 20      # seconds between cache-warmer cycles
MENTION_CACHE_WARM_BATCH = 40_000     # events resolved per cycle, need_title=False throughout --
                                       # ~5.2s of work per cycle at the ~0.13ms/event rate measured
                                       # for that path (see MAX_LIVE_RESOLVE_MISSES's docstring),
                                       # comfortably inside the 20s interval with room to spare.
                                       # Raised from an initial, more conservative 20,000/60s once
                                       # the switch-between-durations UI latency this exists to
                                       # avoid turned out to still be noticeable at that pace --
                                       # newest-first ordering below matters more than this batch
                                       # size increase does, but both compound.
MENTION_CACHE_WARM_WINDOW_DAYS = 100  # covers every duration button including "3 mo" with margin


def warm_mention_cache_loop(interval=MENTION_CACHE_WARM_INTERVAL):
    """Proactively resolves mention URLs for recent point-location events that have never been
    looked up before, MENTION_CACHE_WARM_BATCH at a time, so a wide-range map view (1 week, 2
    week, ...) finds most of its events already cached instead of needing more than
    MAX_LIVE_RESOLVE_MISSES resolved on the spot -- which is what makes _attach_distinct_url_counts
    fall back to raw event counts for that request (see its docstring).

    Newest-first (the ORDER BY below): every duration button from "Event day" to "3 mo" shares
    the same most-recent events, so warming those first pays off for every button at once,
    instead of warming in whatever order a plain NOT EXISTS anti-join happens to return rows --
    b.hour_bucket already has an index every other date filter in this module relies on, so a
    DESC scan against it is still index-order, not a full sort.

    Same shape as warm_series_loop: a daemon thread, one bounded batch of work per cycle,
    exceptions logged and retried rather than killing the thread. Scoped to the last
    MENTION_CACHE_WARM_WINDOW_DAYS by hour_bucket.

    Only ever resolves events with NO cache row yet (the NOT EXISTS below); it does not revisit
    entries already cached as null-but-unsettled (see CACHE_NULL_SETTLE_HOURS) -- those still get
    rechecked, just reactively, whenever some caller's own gids happen to include them again."""
    while True:
        try:
            rows = q(
                f"""SELECT b.globaleventid
                      FROM filtered_ecv2_prod_metrics.event_base b
                     WHERE b.is_point_location
                       AND b.hour_bucket >= now() - interval '{MENTION_CACHE_WARM_WINDOW_DAYS} days'
                       AND NOT EXISTS (
                           SELECT 1 FROM mention_cache.event_urls c
                            WHERE c.globaleventid = b.globaleventid
                       )
                     ORDER BY b.hour_bucket DESC
                     LIMIT %s""",
                (MENTION_CACHE_WARM_BATCH,),
            )
            gids = [r["globaleventid"] for r in rows]
            if gids:
                # need_title=False: this warms the grid/count path (the slow one at scale);
                # api_events' click-through list resolves its own title on demand for
                # whichever handful of these a user actually clicks into (see
                # _resolve_mention_urls_live's need_title docstring).
                _resolve_mention_urls(gids, need_title=False)
                logger.info("mention cache warmer: resolved %d new event(s)", len(gids))
        except Exception as exc:
            logger.warning("mention cache warmer error: %r", exc)
        time.sleep(interval)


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
    sev_expr = SEV_EXPR_BY_MODE[rule.get("color_mode") or DEFAULT_COLOR_MODE]
    where, params = _rule_where(rule)
    if since is not None:
        where.append("b.hour_bucket > %s")
        params.append(since)
    if until is not None:
        where.append("b.hour_bucket <= %s")
        params.append(until)
    sql = f"""
        SELECT b.globaleventid, b.dateadded_ts, b.countrycode, b.fullname, b.lat, b.lon,
               b.eventrootcode, b.eventcode, ({sev_expr}) AS severity, u.url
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
    """ALERT_SMTP_* in backend/.env (was Gdelt/.env, read through _read_env_file()).
    None means "not configured yet"; every send function below treats that as a silent
    no-op, since a missing/broken mail server must never take down the poller or the
    bell notification, which always lands regardless of this."""
    return config.smtp_config()


def _code_description(code, kind):
    """Human-readable label for a root/event code shown in an alert email -- the same taxonomy
    JSON (plus the ref.cameo_event_code fallback for codes it doesn't carry, e.g. root 20) that
    backs the map's own tick-list labels via _describe(), just for a single already-known code
    instead of a batch of rows."""
    if not code:
        return None
    names = ROOT_NAMES if kind == "root" else CODE_NAMES
    label = names.get(code)
    if label:
        return label
    row = q("SELECT description FROM ref.cameo_event_code WHERE code = %s", (code,))
    return row[0]["description"] if row else None


def _alert_field_rows(log_row):
    """(label, value) pairs shared by the plaintext and HTML alert email bodies, in display
    order -- one place to add or drop a field for both formats at once. Root/event codes get
    their taxonomy description appended (e.g. "193 -- Fight with small arms and light
    weapons") instead of the bare digits the map's tick lists use, since an email has no
    hover/legend to explain them the way the UI does."""
    rows = [
        ("Rule", log_row["rule_name"]),
        ("Place", f"{log_row.get('place') or '?'} ({log_row.get('country') or '?'})"),
    ]
    if log_row.get("admin1_name"):
        rows.append(("State", log_row["admin1_name"]))
    rows.append(("S2 cell", log_row.get("cell_token") or "?"))
    if log_row.get("lat") is not None and log_row.get("lon") is not None:
        rows.append(("Coordinates", f"{log_row['lat']}, {log_row['lon']}"))
    if log_row.get("tier_from"):
        rows.append(("Colour change", f"{log_row['tier_from']} -> {log_row['tier_to']}"))
        rows.append(("Mean severity today", str(log_row.get("severity"))))
    else:
        rows.append(("Severity", str(log_row.get("severity"))))
    root_code, event_code = log_row.get("root_code"), log_row.get("event_code")
    if root_code:
        label = _code_description(root_code, "root")
        rows.append(("Root code", f"{root_code} — {label}" if label else root_code))
    if event_code:
        label = _code_description(event_code, "event")
        rows.append(("Event code", f"{event_code} — {label}" if label else event_code))
    if log_row.get("event_date"):
        rows.append(("Detected", _to_ist(log_row["event_date"]) or str(log_row["event_date"])))
    return rows


def _format_alert_email(log_row):
    """Subject + plaintext/HTML bodies for one alerts.log row -- a tier row (tier_from set)
    reads as a colour change, an event row as a matched event, same as the bell list
    distinguishes them."""
    if log_row.get("tier_from"):
        subject = (f"[S2 grid] {log_row['rule_name']}: "
                   f"{log_row['tier_from']} -> {log_row['tier_to']}")
    else:
        subject = f"[S2 grid] {log_row['rule_name']}: {log_row.get('event_code') or 'event'}"

    rows = _alert_field_rows(log_row)
    url = log_row.get("url")
    url_ist = _to_ist(log_row.get("event_date"))
    tier_urls = log_row.get("tier_urls") or []

    plain_lines = [f"{label}: {value}" for label, value in rows]
    if url:
        plain_lines += ["", f"Source: {url}" + (f" (detected {url_ist})" if url_ist else "")]
    if tier_urls:
        tier_label = "red/critical" if log_row.get("tier_to") == "red" else "amber/elevated"
        plain_lines += ["", f"Unique {tier_label} articles in this cell ({len(tier_urls)}):"]
        for entry in tier_urls:
            when = _to_ist(_parse_iso(entry.get("detected_at")))
            plain_lines.append(f"- {entry['url']}" + (f" (detected {when})" if when else ""))
    plain = "\n".join(plain_lines)

    row_html = "".join(
        f'<tr><td style="padding:5px 14px 5px 0; color:#666; font-size:12.5px; '
        f'white-space:nowrap; vertical-align:top;">{html.escape(label)}</td>'
        f'<td style="padding:5px 0; font-size:13.5px; color:#111;">{html.escape(str(value))}</td></tr>'
        for label, value in rows
    )
    source_html = (
        f'<div style="margin-top:18px;"><a href="{html.escape(url, quote=True)}" '
        f'style="display:inline-block; background:#2563eb; color:#fff; text-decoration:none; '
        f'font-size:13px; font-weight:600; padding:9px 16px; border-radius:6px;">'
        f'Open source article &rarr;</a>'
        + (f'<div style="margin-top:6px; font-size:11px; color:#999;">Detected {html.escape(url_ist)}</div>'
           if url_ist else '')
        + '</div>'
        if url else
        '<div style="margin-top:18px; color:#999; font-size:12.5px;">'
        'No source article on file for this event.</div>'
    )
    # The full unique-URL-per-tier list (TOPIC of this feature): a tier alert fires because a
    # CELL's colour worsened, not because of any one event, so the single "top" article above is
    # never the whole picture -- this lists every distinct article behind whichever tier was just
    # crossed INTO (amber's on green->amber, red/critical's on amber->red -- see check_tier_rules'
    # tier_events selection), each with an IST detection timestamp.
    tier_urls_html = ""
    if tier_urls:
        tier_label = "Red / Critical" if log_row.get("tier_to") == "red" else "Amber / Elevated"
        items = "".join(
            f'<li style="margin-bottom:8px;">'
            f'<a href="{html.escape(entry["url"], quote=True)}" style="color:#2563eb; '
            f'text-decoration:none; font-weight:600; word-break:break-all;">{html.escape(entry["url"])}</a>'
            + (f'<div style="color:#999; font-size:11px; margin-top:2px;">Detected '
               f'{html.escape(_to_ist(_parse_iso(entry.get("detected_at"))) or "?")}</div>')
            + '</li>'
            for entry in tier_urls
        )
        tier_urls_html = f"""\
  <div style="margin-top:22px; padding-top:16px; border-top:1px solid #e5e7eb;">
    <h3 style="margin:0 0 10px; font-size:13px;">
      Unique {tier_label} articles in this cell ({len(tier_urls)})
    </h3>
    <ul style="font-size:12.5px; line-height:1.5; padding-left:18px; margin:0;">{items}</ul>
  </div>
"""
    kind_label = "Colour Change Alert" if log_row.get("tier_from") else "Event Alert"
    body_html = f"""\
<div style="font-family: -apple-system, Segoe UI, Arial, sans-serif; max-width: 600px; margin: 0 auto; color: #111; background: #fff;">
  <div style="border-bottom: 3px solid #2563eb; padding-bottom:14px; margin-bottom:18px;">
    <div style="color:#2563eb; font-size:11px; font-weight:700; letter-spacing:0.06em; text-transform:uppercase;">S2 Grid &middot; {kind_label}</div>
    <h1 style="margin:6px 0 0; font-size:19px; line-height:1.3;">{html.escape(log_row['rule_name'])}</h1>
  </div>
  <table style="border-collapse:collapse; width:100%;">{row_html}</table>
  {source_html}
  {tier_urls_html}
  <div style="margin-top:26px; padding-top:12px; border-top:1px solid #e5e7eb; color:#999; font-size:11px;">
    Auto-generated by the Fortress S2 Grid alert poller.
  </div>
</div>
"""
    return subject, plain, body_html


def send_alert_email(rule, log_row):
    """Best-effort SMTP send for one alerts.log row, to the rule's primary user plus any
    extra_emails it also lists. Skips silently (no log_row mutation) when ALERT_SMTP_HOST isn't
    set or there is no recipient at all -- the bell notification already covers those cases
    regardless. One message to everyone, not one send per recipient -- see emailer._send's
    equivalent note on the Summarizer side for why."""
    cfg = _smtp_config()
    primary = rule.get("user_email")
    to = ([primary] if primary else []) + list(rule.get("extra_emails") or [])
    # Dedup case-insensitively: extra_emails could repeat the primary (typed again by habit)
    # or repeat each other.
    seen, recipients = set(), []
    for email in to:
        key = email.lower()
        if key not in seen:
            seen.add(key)
            recipients.append(email)
    if not cfg or not recipients:
        return
    # Mail flag, checked after the alert row exists and before the mail goes out: one atomic UPDATE decides who sends.
    # Before the flag column exists (backend/schema_guard.py FLAGS) this is skipped, i.e. the earlier behaviour.
    if _alert_cols.has("log", "mail_claimed_at"):
        if not write_q("UPDATE alerts.log SET mail_claimed_at = now() WHERE id = %s AND mail_claimed_at IS NULL "
                       "RETURNING id", (log_row["id"],)):
            logger.info("alert mail for log row %s already claimed by another process; not sending", log_row["id"])
            return
    subject, plain, body_html = _format_alert_email(log_row)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["from"]
    msg["To"] = ", ".join(recipients)
    msg.set_content(plain)
    msg.add_alternative(body_html, subtype="html")
    try:
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=10) as s:
            s.starttls()
            if cfg["user"]:
                s.login(cfg["user"], cfg["password"])
            s.send_message(msg)
        write_q("UPDATE alerts.log SET email_sent = true WHERE id = %s", (log_row["id"],))
    except Exception as exc:
        logger.warning("alert email error (log id %s): %r", log_row["id"], exc)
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
            "INSERT INTO alerts.log (rule_id, rule_name, user_id, temp_recipient_id, globaleventid, "
            "event_date, severity, root_code, event_code, country, place, cell_token, lat, lon, url) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (rule_id, globaleventid) DO NOTHING RETURNING *",
            (rule["id"], rule["name"], rule["user_id"], rule.get("temp_recipient_id"),
             m["globaleventid"], m["dateadded_ts"],
             m["severity"], m["eventrootcode"], m["eventcode"], m["countrycode"], m["fullname"],
             m["cell_token"], m["lat"], m["lon"], m["url"]),
        )
        if rows:
            logged += 1
            send_alert_email(rule, rows[0])
    return logged


def _active_rules():
    """Every active rule, joined to its recipient's name/email -- send_alert_email() and the
    bell list both need the recipient's contact info alongside the rule itself. A rule points
    at exactly one of alerts.users (user_id) or alerts.temp_recipients (temp_recipient_id, an
    ad-hoc email with no account), so both are left-joined and COALESCEd; a temp recipient has
    no name of its own, so its email stands in for both columns."""
    return write_q(
        "SELECT r.*, COALESCE(u.name, t.email) AS user_name, COALESCE(u.email, t.email) AS user_email "
        "  FROM alerts.rules r "
        "  LEFT JOIN alerts.users u ON u.id = r.user_id "
        "  LEFT JOIN alerts.temp_recipients t ON t.id = r.temp_recipient_id "
        " WHERE r.active"
    )


TIER_RANK = {"green": 0, "yellow": 1, "red": 2}

IST = ZoneInfo("Asia/Kolkata")


def _parse_iso(value):
    """The inverse of datetime.isoformat() -- tier_urls' `detected_at` round-trips through
    JSONB as a plain string (JSON has no datetime type), so _to_ist needs a real datetime back
    before it can call .astimezone(). Symmetric with .isoformat()'s own output (always
    '+00:00', never a 'Z' suffix), so this works fine even on Python 3.10, where
    fromisoformat() doesn't accept 'Z'."""
    if not value:
        return None
    return datetime.fromisoformat(value)


def _to_ist(dt):
    """A UTC-aware timestamp (every TIMESTAMPTZ this module reads -- dateadded_ts, hour_bucket,
    etc. -- comes back UTC-aware from psycopg) formatted for a human reader, e.g.
    '21/09/2026 19:05 IST' (platform format since 2026-10-09: dd/mm/yyyy, 24-hour, zone label).
    None in, None out. No existing IST-conversion helper anywhere in
    this codebase (checked) -- alert emails are static rendered text, so this has to happen
    server-side at render time, unlike the frontend's own toLocaleString(...,
    timeZone:'Asia/Kolkata') equivalent (see S2LeftPanel.jsx's formatWhen)."""
    if dt is None:
        return None
    return dt.astimezone(IST).strftime("%d/%m/%Y %H:%M IST")


def _today_cell_tiers(level, mode, t_yellow, t_red):
    """Per-S2-token tiering aggregates at `level`, over today's (the most recent data day's)
    point events -- the same window and formula api_map uses to colour a cell, so a tier rule
    fires exactly when the colour a user would see on the map worsens. One pass over a single
    day of event_base, shared by every tier rule/cell (at this level/cuts combination) a poll
    tick checks, rather than a query per cell.

    `mode` (see _color_mode/SEV_EXPR_BY_MODE) picks which severity formula a rule's own recorded
    color_mode resolves to; `t_yellow`/`t_red` are that rule's own resolved cuts (see
    _tier_cuts -- under 'goldstein' these come from the rule's own goldstein_red/goldstein_green,
    not a fixed per-mode constant, so two 'goldstein' rules at the same level can still need
    separate passes if their thresholds differ). check_tier_rules() computes this once per
    distinct (level, t_yellow, t_red) combination actually in use among active tier rules, same
    sharing principle as the per-level grouping this always did.

    Returns {token: {"sev_mean", "n", "top", "critical_count", "elevated_count",
    "casualty_flag", "elevated_events", "critical_events"}}. critical_count/elevated_count/
    casualty_flag are what decide the tier (via cell_tier(), same as api_map) -- sev_mean is
    kept only as the secondary analytical figure recorded on the alert row; averaging it can no
    longer be what decides whether a tier rule fires (see SEVERITY_TIERING_SPEC.md TOPIC 2 --
    this used to compute a per-token max severity for `top` but return only the mean, so a
    handful of critical events buried in a busy cell could dilute the mean back under
    TIER_YELLOW and the rule would never fire).

    top_event is the highest-severity single event seen for that token today (None if the token
    had none) -- a day's aggregate has no single "the" event/root code/location of its own, so
    the highest-severity contributor stands in as the representative context for the alert
    email (country, coordinates, root/event code, url).

    elevated_events/critical_events are (globaleventid, dateadded_ts) pairs for every event that
    individually crossed the yellow/red cut for this token -- unlike `top`, this is the full set,
    not just the highest-severity one. check_tier_rules() resolves these to unique article URLs
    (with an IST timestamp per URL) for whichever tier a rule's alert just fired INTO: a
    green->yellow transition sends elevated_events' URLs, yellow->red sends critical_events' --
    never both, since only the tier just crossed into is what the alert is actually about.
    """
    sev_expr = SEV_EXPR_BY_MODE[mode]
    dmax = _data_max()
    day_start = dmax.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    rows = q(f"""SELECT b.lat, b.lon, b.globaleventid, b.dateadded_ts, b.countrycode,
                        b.adm1code, b.eventrootcode, b.eventcode,
                        b.cas_kill, b.cas_wound, b.cas_arrest, b.cas_affect,
                        ({sev_expr}) AS sev
                   FROM filtered_ecv2_prod_metrics.event_base b
                  WHERE b.is_point_location AND b.lat IS NOT NULL AND b.lon IS NOT NULL
                    AND b.hour_bucket >= %s AND b.hour_bucket < %s""",
             (day_start, day_end))
    agg = {}
    for r in rows:
        token = s2.cell_of(float(r["lat"]), float(r["lon"]), level).token
        a = agg.setdefault(token, [0.0, 0, -1.0, None, 0, 0, False, [], []])
        sev = float(r["sev"])
        a[0] += sev
        a[1] += 1
        if sev >= t_red:
            a[4] += 1
            a[8].append((r["globaleventid"], r["dateadded_ts"]))
        elif sev >= t_yellow:
            a[5] += 1
            a[7].append((r["globaleventid"], r["dateadded_ts"]))
        if (r["cas_kill"] is not None or r["cas_wound"] is not None
                or r["cas_arrest"] is not None or r["cas_affect"] is not None):
            a[6] = True
        if sev > a[2]:
            a[2] = sev
            a[3] = {
                "globaleventid": r["globaleventid"], "event_date": r["dateadded_ts"],
                "country": r["countrycode"], "adm1code": r["adm1code"],
                "root_code": r["eventrootcode"], "event_code": r["eventcode"],
                "lat": r["lat"], "lon": r["lon"],
            }
    return {
        tok: {
            "sev_mean": s / n, "n": n, "top": top,
            "elevated_events": elevated_events, "critical_events": critical_events,
            "critical_count": critical, "elevated_count": elevated, "casualty_flag": casualty,
        }
        for tok, (s, n, _, top, critical, elevated, casualty, elevated_events, critical_events)
        in agg.items()
    }


def _admin1_name(adm1code):
    """State/admin1 label for a representative event's adm1code, via geo_dim's grain='adm1'
    rows -- the same dimension table api_location resolves country/state names from."""
    if not adm1code:
        return None
    row = q("SELECT full_name FROM filtered_ecv2_prod_metrics.geo_dim "
            "WHERE grain = 'adm1' AND geo_key = %s", (adm1code,))
    return row[0]["full_name"] if row else None


def _event_url(globaleventid):
    """Canonical source URL for one event -- same v2documentidentifier lookup match_events
    uses, just for a single already-known globaleventid instead of a LATERAL join."""
    if not globaleventid:
        return None
    row = q(f"SELECT v2documentidentifier AS url FROM {FILTERED} "
            "WHERE globaleventid = %s AND v2documentidentifier IS NOT NULL LIMIT 1",
            (globaleventid,))
    return row[0]["url"] if row else None


def _unique_tier_urls(events):
    """(globaleventid, dateadded_ts) pairs -> unique article URLs, each paired with the
    earliest dateadded_ts among the events that resolved to it (several events routinely share
    one article), newest-first. This is what turns _today_cell_tiers' elevated_events/
    critical_events into "every unique URL behind the tier this alert just fired into" for
    check_tier_rules() -- resolved via the same permanent mention_cache.event_urls cache
    _locations()/api_events() use (need_title=False: the email only needs the URL, not a
    title, same cheap path _attach_distinct_url_counts takes for the map's grid/count view).

    Returns raw UTC ISO timestamps, not IST-formatted -- this list is stored as-is in
    alerts.log.tier_urls (JSONB) for API consumers to format however they like (the frontend's
    own IST formatter, same as triggered_at), and separately converted to IST only at email
    render time (_format_alert_email, via _to_ist) -- one shared representation, formatted at
    each point of use rather than baked in here."""
    if not events:
        return []
    gids = [gid for gid, _ in events if gid is not None]
    if not gids:
        return []
    mention_map = _resolve_mention_urls(gids, need_title=False)
    dates_by_gid = dict(events)
    earliest = {}
    for gid in gids:
        info = mention_map.get(gid)
        url = info["url"] if info else None
        if not url:
            continue
        dt = dates_by_gid.get(gid)
        if url not in earliest or (dt is not None and (earliest[url] is None or dt < earliest[url])):
            earliest[url] = dt
    return [
        {"url": url, "detected_at": dt.isoformat() if dt else None}
        for url, dt in sorted(
            earliest.items(),
            key=lambda kv: kv[1] or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
    ]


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
    as an event rule), different color modes, and -- under 'goldstein' -- different red/green
    thresholds (whichever was active when the rule was drawn, see color_mode/goldstein_red/
    goldstein_green) -- _today_cell_tiers is computed once per distinct (level, mode, t_yellow,
    t_red) combination actually in use among the matched rules, not once per rule, so rules that
    happen to share a level and the same effective cuts still share one pass over today's events.
    Each rule also carries its own agg_mode (mean vs count, see _group_tier) -- orthogonal to
    the (level, mode, cuts) sharing above, since _today_cell_tiers' raw output (sev_mean/
    critical_count/elevated_count/...) is the same regardless of which aggregation rule will
    consume it; only the per-rule decision below branches on it.
    """
    rules = [r for r in _active_rules() if r["alert_type"] == "tier"
              and (rule_ids is None or r["id"] in rule_ids)]
    if not rules:
        return 0
    strict = config.tier_strict_enabled()

    def _rule_key(r):
        mode = r.get("color_mode") or DEFAULT_COLOR_MODE
        return (r["cell_level"], mode) + _tier_cuts(mode, rule=r)

    tiers_by_key = {
        key: _today_cell_tiers(*key)
        for key in {_rule_key(r) for r in rules}
    }
    fired = 0
    for rule in rules:
        try:
            rule_key = _rule_key(rule)
            _, _, t_yellow, t_red = rule_key
            agg_mode = rule.get("agg_mode") or DEFAULT_AGG_MODE
            critical_min = rule.get("agg_critical_min") or AGG_CRITICAL_MIN_DEFAULT
            elevated_min = rule.get("agg_elevated_min") or AGG_ELEVATED_MIN_DEFAULT
            tiers = tiers_by_key[rule_key]
            state = {s["cell_token"]: s["last_tier"] for s in write_q(
                "SELECT cell_token, last_tier FROM alerts.cell_tier_state WHERE rule_id = %s",
                (rule["id"],))}
            for token in rule["cell_tokens"]:
                t = tiers.get(token) or {
                    "sev_mean": 0.0, "n": 0, "top": None,
                    "critical_count": 0, "elevated_count": 0, "casualty_flag": False,
                    "elevated_events": [], "critical_events": [],
                }
                sev, top = t["sev_mean"], t["top"]
                # Same function api_map uses for group colour -- a tier rule must fire exactly
                # when the pixel a user sees would worsen. agg_mode picks between tier() on the
                # mean (default) and cell_tier()'s non-compensatory rule -- see _group_tier() /
                # SEVERITY_TIERING_SPEC.md TOPIC 2 for the rationale behind the latter.
                current = _group_tier(agg_mode, sev, t_yellow, t_red, t["critical_count"],
                                       t["elevated_count"], t["casualty_flag"], strict,
                                       critical_min, elevated_min)
                prev = state.get(token)
                if prev is not None and TIER_RANK[current] > TIER_RANK[prev]:
                    # globaleventid is deliberately NOT stored here (stays NULL, as for every
                    # tier row) -- alerts.log's UNIQUE (rule_id, globaleventid) exists to dedupe
                    # *event*-type alerts, and Postgres does not treat repeat NULLs as conflicting.
                    # The representative event still resolves a URL for the email below; it just
                    # isn't persisted, so two tier firings that happen to share the same
                    # highest-severity event for a cell/day (e.g. yellow->red following an earlier
                    # green->yellow) don't collide on that constraint the way a stored id would.
                    url = _event_url(top["globaleventid"]) if top else None
                    # Every unique article URL behind the tier just fired INTO, never the tier being
                    # left -- 'yellow' (green->yellow) uses elevated_events, 'red' (yellow->red)
                    # uses critical_events. 'current' is never 'green' here: TIER_RANK[current] >
                    # TIER_RANK[prev] only holds for a worsening transition, and green ranks lowest.
                    tier_events = t["critical_events"] if current == "red" else t["elevated_events"]
                    tier_urls = _unique_tier_urls(tier_events)
                    rows = write_q(
                        "INSERT INTO alerts.log (rule_id, rule_name, user_id, temp_recipient_id, severity, place, "
                        "cell_token, tier_from, tier_to, country, lat, lon, root_code, "
                        "event_code, event_date, url, tier_urls) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                        "RETURNING *",
                        (rule["id"], rule["name"], rule["user_id"], rule.get("temp_recipient_id"), sev,
                         f"S2 cell {token} (level {rule['cell_level']})", token, prev, current,
                         top["country"] if top else None, top["lat"] if top else None,
                         top["lon"] if top else None, top["root_code"] if top else None,
                         top["event_code"] if top else None, top["event_date"] if top else None,
                         url, Jsonb(tier_urls)))
                    fired += 1
                    row = rows[0]
                    # The new colour is recorded the moment the bell row exists, BEFORE anything that can fail. The
                    # state used to be written after the lookup and the e-mail, so an exception in between left
                    # last_tier unchanged: the next tick (5 min) saw the same worsening, inserted another log row (a
                    # new id, nothing to conflict with) and mailed the recipient again -- until the failure cleared.
                    write_q(
                        "INSERT INTO alerts.cell_tier_state (rule_id, cell_token, last_tier) "
                        "VALUES (%s,%s,%s) ON CONFLICT (rule_id, cell_token) "
                        "DO UPDATE SET last_tier = EXCLUDED.last_tier, updated_at = now()",
                        (rule["id"], token, current))
                    state[token] = current
                    try:
                        # Not a column on alerts.log (no migration for a display-only lookup) --
                        # attached only so _format_alert_email can show it on this one send.
                        row["admin1_name"] = _admin1_name(top["adm1code"]) if top else None
                        send_alert_email(rule, row)
                    except Exception:
                        logger.exception("tier alert %s (rule %s, cell %s): logged, but the e-mail step failed; "
                                         "not retried, the colour is already recorded", row.get("id"), rule["id"], token)
                if prev != current and state.get(token) != current:
                    write_q(
                        "INSERT INTO alerts.cell_tier_state (rule_id, cell_token, last_tier) "
                        "VALUES (%s,%s,%s) ON CONFLICT (rule_id, cell_token) "
                        "DO UPDATE SET last_tier = EXCLUDED.last_tier, updated_at = now()",
                        (rule["id"], token, current))
        except Exception:
            # One bad rule (a deleted recipient, a malformed cell list) must not stop the others this tick.
            logger.exception("tier rule %s: check failed; the remaining rules still run", rule.get("id"))
    return fired


# First key of the poller's two-int advisory lock (second key 1 = the single poller slot).
_POLLER_LOCK_NS = 73_03


_LEGACY_OFF_MESSAGE = ("The old thematic S2 alerts are switched off. Use the taxonomy (v4.1) alerts: pick the "
                       "taxonomy view and create the alert there.")


def check_all_rules():
    """The poller's one tick: fire every active 'event' rule against whatever is newer than the
    last check, then re-evaluate every active 'tier' rule regardless (see check_tier_rules).
    First-ever run only sets the watermark -- it does not backfill the entire history as one
    giant alert flood on first startup.

    Every deployment pointed at this database runs a poller; they used to all read the same
    watermark and fire the same rules (duplicate alert mails). Only the holder of a
    session-level advisory lock ticks; the others skip. The lock lives on its own connection
    for the whole tick, and closing it releases the lock even if this process dies."""
    if not config.legacy_alerts_enabled():
        return                      # legacy thematic alerts are hard-off: never evaluate, log or e-mail an old rule
    with psycopg.connect(_dsn(), autocommit=True) as lock_conn:
        acquired = lock_conn.execute(
            "SELECT pg_try_advisory_lock(%s, 1)", (_POLLER_LOCK_NS,)
        ).fetchone()[0]
        if not acquired:
            logger.debug("alert poller: another process holds the poller lock; skipping this tick")
            return
        _check_all_rules_locked()


# The poller's watermark column was renamed in the shared database (backend/schema_guard.py): older code, which names
# ``last_checked_bucket`` in its first statement, fails there and sends nothing. This code reads either name.
def _load_alert_columns(table):
    return [r["column_name"] for r in write_q(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'alerts' AND table_name = %s", (table,))]


_alert_cols = schema_guard.ColumnCache(_load_alert_columns)


def _poller_column():
    return _alert_cols.name("poller_state", "last_checked_bucket", "watermark_bucket")


def _check_all_rules_locked():
    try:
        _check_all_rules_once()
    except psycopg.errors.UndefinedColumn:       # renamed while we ran: re-read the table's columns, try once more
        _alert_cols.invalidate()
        _check_all_rules_once()


def _check_all_rules_once():
    col = _poller_column()
    state = write_q(f"SELECT {col} AS last_checked_bucket FROM alerts.poller_state WHERE id = 1")
    last = state[0]["last_checked_bucket"] if state else None
    dmax = _data_max()
    if last is None:
        write_q(f"UPDATE alerts.poller_state SET {col} = %s WHERE id = 1 "
                f"AND {col} IS NULL", (dmax,))
    elif dmax > last:
        for rule in _active_rules():
            if rule["alert_type"] == "event":
                fire_rule(rule, since=last, until=dmax)
        # Compare-and-set: never move the watermark if someone else already advanced it.
        write_q(f"UPDATE alerts.poller_state SET {col} = %s WHERE id = 1 "
                f"AND {col} = %s", (dmax, last))
    check_tier_rules()


def poller_loop(interval=300):
    if not config.legacy_alerts_enabled():
        logger.info("legacy thematic alert poller not started: legacy alerts are switched off in code")
        return
    while True:
        try:
            check_all_rules()
        except Exception as exc:
            logger.warning("alert poller error: %r", exc)
        time.sleep(interval)


def _sync_alert_users():
    """Mirror the platform's real accounts (app_users, in shaktidb_news -- the same table
    User Management edits) into local alerts.users, so 'Alert user' offers real people.
    Upsert-only and never deletes a row: alerts.rules.user_id is ON DELETE CASCADE and
    alerts.log.user_id is ON DELETE SET NULL, so removing a row here on e.g. a transient
    news-DB error (or just because an account was later renamed/deactivated) would
    silently delete that person's live rules and blank out who past alerts fired for.
    Keyed on name (alerts.users' existing UNIQUE column) via full_name, falling back to
    username when full_name is blank.

    Returns the list of display names that are currently real, active accounts -- what
    api_alert_users uses to hide stale rows (an old test identity with rules/log history
    against it, but no longer a live account) from the picker without deleting them. None
    on sync failure, so the caller's cache keeps offering its last known-good list rather
    than an empty one."""
    try:
        rows = q_news(
            "SELECT username, full_name, email FROM app_users WHERE is_active ORDER BY username"
        )
    except Exception as exc:
        logger.warning("alert-user sync skipped (%r); dropdown keeps its last known list", exc)
        return None
    names = []
    for r in rows:
        display = (r["full_name"] or "").strip() or r["username"]
        write_q(
            "INSERT INTO alerts.users (name, email) VALUES (%s, %s) "
            "ON CONFLICT (name) DO UPDATE SET email = EXCLUDED.email",
            (display, r["email"] or None),
        )
        names.append(display)
    return names


def api_alert_users(p):
    live_names = cached("alert_users_sync", _sync_alert_users)
    if live_names:
        return {"users": write_q(
            "SELECT id, name, email FROM alerts.users WHERE name = ANY(%s) ORDER BY name",
            (live_names,),
        )}
    # Sync unavailable, or genuinely zero active accounts -- fall back to whatever
    # alerts.users already has rather than handing the picker an empty list.
    return {"users": write_q("SELECT id, name, email FROM alerts.users ORDER BY name")}


EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def api_alert_temp_recipients_get(p):
    """Every ad-hoc email added so far, newest first -- what the "+" on the Alert user picker
    reopens to let a rule be pointed at one already typed in before, instead of retyping it."""
    return {"recipients": write_q(
        "SELECT id, email FROM alerts.temp_recipients ORDER BY created_at DESC"
    )}


MAX_TEMP_RECIPIENTS_PER_CALL = 25  # same batch cap as the Summarizer's ad-hoc "Send To"


def api_alert_temp_recipients_post(body):
    """Adds (or reuses) one or more ad-hoc emails as alert recipients -- the "+" next to the
    Alert user picker, for notifying people with no platform account. Accepts either `email`
    (one address, the original shape) or `emails` (a list -- the picker's input takes a
    comma/semicolon-separated batch and adds all of them in one call rather than requiring
    the add-one-retype-repeat dance). ON CONFLICT DO UPDATE (a no-op write) rather than DO
    NOTHING so RETURNING always hands back a row, including on the id of an email that was
    already added earlier.

    Response always carries both `recipient` (the first one added, for callers written
    against the original single-recipient shape) and `recipients` (the full list)."""
    raw = body.get("emails")
    if raw is None:
        raw = [body.get("email")]
    if not isinstance(raw, list):
        return {"error": "enter a valid email address"}
    emails, seen = [], set()
    for item in raw[:MAX_TEMP_RECIPIENTS_PER_CALL]:
        email = str(item or "").strip().lower()
        if not email or email in seen:
            continue
        if not EMAIL_RE.fullmatch(email):
            return {"error": f"{email!r} is not a valid email address"}
        seen.add(email)
        emails.append(email)
    if not emails:
        return {"error": "enter a valid email address"}
    recipients = [
        write_q(
            "INSERT INTO alerts.temp_recipients (email) VALUES (%s) "
            "ON CONFLICT (email) DO UPDATE SET email = EXCLUDED.email RETURNING id, email",
            (email,),
        )[0]
        for email in emails
    ]
    return {"recipient": recipients[0], "recipients": recipients}


def api_alert_temp_recipients_delete(body):
    """Removes an ad-hoc recipient from the picker. ON DELETE CASCADE on
    alerts.rules.temp_recipient_id means any rule still pointed at it goes too --
    unlike alerts.users (never deleted, only hidden -- see _sync_alert_users),
    there is no "account" here to keep around for a rule's sake, so this is a
    real delete, not a soft hide."""
    recipient_id = body.get("id")
    if not isinstance(recipient_id, int):
        return {"error": "id required"}
    write_q("DELETE FROM alerts.temp_recipients WHERE id = %s", (recipient_id,))
    return {"ok": True}


def api_alert_rules_get(p):
    return {"rules": write_q(
        "SELECT r.*, COALESCE(u.name, t.email) AS user_name, COALESCE(u.email, t.email) AS user_email "
        "  FROM alerts.rules r "
        "  LEFT JOIN alerts.users u ON u.id = r.user_id "
        "  LEFT JOIN alerts.temp_recipients t ON t.id = r.temp_recipient_id "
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

    Exactly one of `user_id` (a real row in alerts.users -- until this UI sits inside the
    login-bearing "Mother UI" it is built for, that table is the placeholder source of truth
    for who an alert notifies) or `temp_recipient_id` (a row in alerts.temp_recipients, an
    ad-hoc email added via the picker's + button with no account behind it) must be given as
    the primary recipient. `extra_emails` (optional, raw addresses -- not more
    alerts.temp_recipients rows) notifies additional people from the same rule: the ad-hoc
    "+" field accepts a comma/semicolon-separated batch, and the first address becomes the
    primary recipient (via api_alert_temp_recipients_post) while the rest are sent here.
    send_alert_email() silently no-ops until ALERT_SMTP_HOST is configured, so a recipient
    with no email on file still gets bell notifications, just no email.

    `color_mode` (optional, 'goldstein'/'weighted', defaults to 'weighted') is stored on every
    rule regardless of alert_type -- for a tier rule it is what check_tier_rules() evaluates the
    watched cells' colour against; for an event rule it is what the recorded `severity` on each
    match (match_events) is computed with. Any value outside SEV_EXPR_BY_MODE falls back to the
    default rather than erroring, same convention as _color_mode().

    `goldstein_red`/`goldstein_green` (optional, raw Goldstein units, default -2/+2) are the
    user-adjustable thresholds a 'goldstein'-mode rule freezes at creation time (see the
    frontend's threshold bar) -- stored on every rule the same way color_mode is, ignored by
    _tier_cuts() for a 'weighted' one. Malformed/out-of-range/inverted input falls back to the
    defaults, same convention as _goldstein_bounds().

    `weighted_yellow`/`weighted_red` (optional, already in [0,1] risk-space, default
    WEIGHTED_YELLOW_DEFAULT/WEIGHTED_RED_DEFAULT) are the weighted-mode equivalent -- a
    'weighted'-mode rule freezes these at creation time the same way, ignored by _tier_cuts()
    for a 'goldstein' one. Same fall-back convention as _weighted_bounds().

    `agg_mode` (optional, 'mean'/'count', defaults to 'mean') is orthogonal to color_mode --
    it picks which group-aggregation rule (_group_tier) a tier rule's colour decisions use, and
    is stored the same way. Any value outside AGG_MODES falls back to the default rather than
    erroring, same convention as _agg_mode().

    `agg_critical_min`/`agg_elevated_min` (optional, integers, default 1/1) are the user-
    adjustable corroboration counts a 'count'-mode rule freezes at creation time (see the
    frontend's aggregation threshold bar) -- stored on every rule the same way agg_mode is,
    ignored by cell_tier() for a 'mean'-mode rule. Malformed/out-of-range input falls back to
    the defaults, same convention as _agg_count_bound()."""
    if not config.legacy_alerts_enabled():
        return {"error": _LEGACY_OFF_MESSAGE}
    user_id = body.get("user_id")
    temp_recipient_id = body.get("temp_recipient_id")
    if user_id is not None and temp_recipient_id is not None:
        return {"error": "choose a valid user"}
    if user_id is not None:
        if not isinstance(user_id, int) or not write_q(
                "SELECT 1 FROM alerts.users WHERE id = %s", (user_id,)):
            return {"error": "choose a valid user"}
    elif temp_recipient_id is not None:
        if not isinstance(temp_recipient_id, int) or not write_q(
                "SELECT 1 FROM alerts.temp_recipients WHERE id = %s", (temp_recipient_id,)):
            return {"error": "choose a valid user"}
    else:
        return {"error": "choose a valid user"}
    extra_emails, seen_extra = [], set()
    for item in (body.get("extra_emails") or [])[:MAX_TEMP_RECIPIENTS_PER_CALL]:
        email = str(item or "").strip().lower()
        if not email or email in seen_extra:
            continue
        if not EMAIL_RE.fullmatch(email):
            return {"error": f"{email!r} is not a valid email address"}
        seen_extra.add(email)
        extra_emails.append(email)
    alert_type = body.get("alert_type") if body.get("alert_type") in ("event", "tier") else "event"
    color_mode = body.get("color_mode") if body.get("color_mode") in SEV_EXPR_BY_MODE else DEFAULT_COLOR_MODE
    goldstein_red = _goldstein_bound(body.get("goldstein_red"), GOLDSTEIN_RED_DEFAULT)
    goldstein_green = _goldstein_bound(body.get("goldstein_green"), GOLDSTEIN_GREEN_DEFAULT)
    if goldstein_red >= goldstein_green:
        goldstein_red, goldstein_green = GOLDSTEIN_RED_DEFAULT, GOLDSTEIN_GREEN_DEFAULT
    weighted_yellow = _weighted_bound(body.get("weighted_yellow"), WEIGHTED_YELLOW_DEFAULT)
    weighted_red = _weighted_bound(body.get("weighted_red"), WEIGHTED_RED_DEFAULT)
    if weighted_yellow >= weighted_red:
        weighted_yellow, weighted_red = WEIGHTED_YELLOW_DEFAULT, WEIGHTED_RED_DEFAULT
    agg_mode = body.get("agg_mode") if body.get("agg_mode") in AGG_MODES else DEFAULT_AGG_MODE
    agg_critical_min = _agg_count_bound(body.get("agg_critical_min"), AGG_CRITICAL_MIN_DEFAULT)
    agg_elevated_min = _agg_count_bound(body.get("agg_elevated_min"), AGG_ELEVATED_MIN_DEFAULT)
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
        "INSERT INTO alerts.rules (user_id, temp_recipient_id, extra_emails, name, countries, "
        "root_codes, event_codes, cell_level, cell_tokens, alert_type, bbox_n, bbox_s, bbox_e, bbox_w, "
        "color_mode, goldstein_red, goldstein_green, weighted_yellow, weighted_red, "
        "agg_mode, agg_critical_min, agg_elevated_min) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (user_id, temp_recipient_id, extra_emails, name, countries, root_codes, event_codes,
         cell_level, cell_tokens, alert_type, bn, bs, be, bw, color_mode,
         goldstein_red, goldstein_green, weighted_yellow, weighted_red,
         agg_mode, agg_critical_min, agg_elevated_min),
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
        "SELECT l.*, COALESCE(u.name, t.email) AS user_name FROM alerts.log l "
        "  LEFT JOIN alerts.users u ON u.id = l.user_id "
        "  LEFT JOIN alerts.temp_recipients t ON t.id = l.temp_recipient_id "
        " ORDER BY l.triggered_at DESC LIMIT %s",
        (limit,))}


def api_alert_unread_count(after_id: int):
    """Count shared alert-log rows newer than a browser's seen cursor."""
    rows = write_q(
        "SELECT COUNT(*) FILTER (WHERE id > %s)::INTEGER AS count, "
        "COALESCE(MAX(id), 0)::BIGINT AS max_id FROM alerts.log",
        (after_id,),
    )
    row = rows[0] if rows else {"count": 0, "max_id": 0}
    return {"count": int(row["count"] or 0), "max_id": int(row["max_id"] or 0)}


def api_alert_test(body):
    """Fires one 'event' rule immediately, bypassing the poller's watermark -- re-scans the
    last day of data so a newly-created rule can be verified end-to-end (matching, logging,
    the bell, the email attempt) without waiting for genuinely new data to land.

    Deliberately not offered for 'tier' rules: a colour change either happens for real,
    whenever it happens (the next poll tick after it does, could be hours or days out), or it
    doesn't -- check_tier_rules() already runs unconditionally every cycle, so there is nothing
    a manual trigger would add except a confusing false read (a rule's very first check can
    only ever seed its baseline, never demonstrate a transition, since there is by definition
    no prior tier yet to have worsened from).

    LEGACY ALERTS ARE OFF (config.legacy_alerts_enabled): this answers with an error and fires nothing."""
    if not config.legacy_alerts_enabled():
        return {"error": _LEGACY_OFF_MESSAGE}
    rules = write_q(
        "SELECT r.*, COALESCE(u.name, t.email) AS user_name, COALESCE(u.email, t.email) AS user_email "
        "  FROM alerts.rules r "
        "  LEFT JOIN alerts.users u ON u.id = r.user_id "
        "  LEFT JOIN alerts.temp_recipients t ON t.id = r.temp_recipient_id "
        " WHERE r.id = %s",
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
    "/api/alerts/temp_recipients": api_alert_temp_recipients_get,
    "/api/alerts/rules": api_alert_rules_get,
    "/api/alerts/log": api_alert_log,
}

POST_ROUTES = {
    "/api/alerts/temp_recipients": api_alert_temp_recipients_post,
    "/api/alerts/temp_recipients/delete": api_alert_temp_recipients_delete,
    "/api/alerts/rules": api_alert_rules_post,
    "/api/alerts/rules/delete": api_alert_rules_delete,
    "/api/alerts/test": api_alert_test,
}
