# Severity Tiering — Design Spec

Status: reviewed and verified against `service.py` on this checkout; not yet implemented.

Reference: severity score formula itself (`SEV_EXPR`, `ALPHA`/`BETA`/`GAMMA`, tier cutoffs) is
unchanged and already documented in
`backend/sources/s2_grid/docs/SEVERITY_SCORE_REFERENCE.md`. This spec is about how *many* of
those per-event scores get reduced to *one* colour for a dot/cell — not about the scores
themselves.

---

## DOMAIN: Severity Classification (S2 Grid / Instability Analysis)

### TOPIC 1 — Map Tiering (cell & point colour)

#### SUB-TOPIC 1.1 — Problem statement

The map's colour is an **arithmetic mean** of per-event severity, which is a *compensatory*
aggregation: it lets many low-severity events cancel out a few critical ones. Verified against
this checkout:

| Step | Location | What it does |
|---|---|---|
| 1 | `service.py:725` | `_locations()`'s SQL computes `avg(r.sev) AS sev_mean` — one mean per *location* |
| 2 | `service.py:763,769` | `api_map`'s `build()` colours a **point** (`tier(sev)`) straight from that location mean |
| 3 | `service.py:795` | Cell aggregation: `c["sev_sum"] += sev * n` — a weighted sum of location means |
| 4 | `service.py:804,808` | Cell mean `c["sev_sum"] / c["n"]` colours the **cell** the same way |

Worked example (matches the ask that started this spec): 95 events at severity 0.10 and 5 at
0.90 → mean `(95×0.10 + 5×0.90)/100 = 0.14` → **green**, under `TIER_YELLOW = 0.34`
(`service.py:147`) — despite five events crossing `TIER_RED = 0.67` (`service.py:148`)
individually. For a dashboard whose purpose is surfacing instability, a mean that can fully
launder five critical events under ninety-five routine ones is a functional bug, not a
tuning question.

#### SUB-TOPIC 1.2 — New aggregates required

Added to `_locations()`'s per-location `SELECT` (`service.py:709-731`) and to the cell-folding
loop in `api_map.build()` (`service.py:759-798`):

| Aggregate | SQL shape | Cost |
|---|---|---|
| `critical_count` | `count(*) FILTER (WHERE r.sev >= {TIER_RED})` | cheap — same `FILTER` pattern `api_series` already uses at `service.py:1394-1398` for `n_red`/`n_yellow`/`n_green` |
| `elevated_count` | `count(*) FILTER (WHERE r.sev >= {TIER_YELLOW} AND r.sev < {TIER_RED})` | cheap, same pattern |
| `max_severity` | `max(r.sev)` | cheap, already computed as `sev_max` at `service.py:723` for points — just needs folding into the cell aggregate too (today `sev_max` is per-point only, never summed into `c[...]` for the cell) |
| `casualty_flag` | `bool_or(r.cas_kill IS NOT NULL OR r.cas_wound IS NOT NULL OR r.cas_arrest IS NOT NULL OR r.cas_affect IS NOT NULL)` | cheap; needs `cas_kill`/`cas_wound`/`cas_arrest`/`cas_affect` added to `_locations()`'s select list (not currently selected — only used inside `SEV_EXPR` itself) |

**Explicitly not recommended:** `percentile_cont`/`percentile_disc` (p90/p95). See TOPIC 4.1 —
redundant with `critical_count >= 1` for any realistic group size, and meaningfully more
expensive (an ordered-set aggregate needs a sort per group; everything above is a single
linear pass).

At the **cell** level, `critical_count`/`elevated_count` sum across locations (a count is a
count regardless of which location it happened at); `max_severity` takes the max-of-maxes;
`casualty_flag` ORs across locations. None of this needs the union-of-sets machinery
`url_keys` uses (`service.py:791-803`) — plain counters/max/bool fold correctly with simple
per-location addition, unlike the distinct-URL count that motivated that separate mechanism.

#### SUB-TOPIC 1.3 — Tier rules

Recommended default (the reviewed proposal's "first version"):

```
RED    = critical_count >= 1
YELLOW = (not RED) and elevated_count >= 1
GREEN  = otherwise
```

Stricter alternative, available today with **no new data** (casualty fields already exist on
every event via `SEV_EXPR`):

```
RED    = critical_count >= 2  OR  (critical_count >= 1 AND casualty_flag)
YELLOW = (not RED) and elevated_count >= 1
GREEN  = otherwise
```

Trade-off, stated plainly rather than decided here: GDELT's per-event severity is noisy at the
single-event level (automated CAMEO classification, near-duplicate articles, occasional
misclassified Goldstein scores) — the first rule is maximally sensitive (one bad event can turn
a cell red), the second trades some sensitivity for robustness by requiring either corroboration
(2+ events) or hard evidence (a casualty reading). Recommendation from the original review:
default to the first rule for an instability/security dashboard — a verified critical event
should never be invisible — and treat the stricter rule as a config toggle, not a replacement,
if false positives turn out to be a real operational problem once this ships.

**Deferred, not implementable today:** "credible critical" pre-filtering by *trusted source* —
there is no source-reliability scoring anywhere in this codebase. Deduplication is already
handled by the existing reciprocal-actor-pair `DISTINCT ON` (the same dedup `api_events` uses,
see its own docstring); "valid coordinates" is already enforced by `is_point_location` +
`lat/lon IS NOT NULL` filters everywhere in this module. Only the source-trust half of
"credible" is genuinely new scope — see TOPIC 4.2.

#### SUB-TOPIC 1.4 — One shared function

```python
def cell_tier(critical_count, elevated_count, casualty_flag=False, strict=False):
    """Non-compensatory severity tier -- replaces averaging r.sev for every colour decision
    in this module (map cells, map points, tier alert rules). See SEVERITY_TIERING_SPEC.md."""
    if strict:
        if critical_count >= 2 or (critical_count >= 1 and casualty_flag):
            return "red"
    elif critical_count >= 1:
        return "red"
    if elevated_count >= 1:
        return "yellow"
    return "green"
```

This replaces the plain `tier(sev)` (`service.py:267-268`) at every one of its current call
sites — `tier(sev)` itself stays defined (mean severity is still useful as a *secondary*
metric, per TOPIC 3), it just stops being what decides colour.

---

### TOPIC 2 — Alerting (`_today_cell_tiers` / `check_tier_rules`)

#### SUB-TOPIC 2.1 — Problem statement

`_today_cell_tiers()` (`service.py:2358-2394`) already tracks a running per-token max severity
internally (`a[2]`, used only to pick a representative "top event" for the alert email) but
**returns only the mean** (`s/n`) via `{tok: (s/n, n, top) for ...}` at line 2394.
`check_tier_rules()` (`service.py:2452`) then does `current = tier(sev)` on that mean. A
colour-change alert rule watching a cell with the exact 95-green/5-critical mix from TOPIC 1
would **never fire** — the identical dilution bug, on the alerting path this time, not just the
visual one.

#### SUB-TOPIC 2.2 — Fix

`_today_cell_tiers()` needs to accumulate `critical_count`/`elevated_count`/`casualty_flag` per
token in the same loop that already builds `a` (`service.py:2380-2393`), and return them
alongside (or instead of) the mean. `check_tier_rules()` then calls the same `cell_tier(...)`
from TOPIC 1.4 instead of `tier(sev)` at line 2452 — one function, one definition of "what tier
is this cell," used by both the pixel a user sees and the alert that's supposed to fire when
that pixel changes. This is the same principle TOPIC 1 already establishes; it is listed as its
own topic only because the fix lives in a different function, with its own return-shape change,
not because the underlying rule differs.

---

### TOPIC 3 — UI / Presentation

#### SUB-TOPIC 3.1 — Tooltip text

Current cell tooltip (`S2Map.jsx`, per earlier work this session) reads `"N events"`. Add the
critical/elevated breakdown so the *reason* for a red cell is visible without a click:

```
"5 critical / 100 events · mean severity 0.14"
```

`mean severity` stays in the tooltip as explicitly secondary/analytical context — never the
thing that decided the colour, per TOPIC 1.

#### SUB-TOPIC 3.2 — Concentration, not re-colouring

A cell that's "5 critical out of 1000" and one that's "500 critical out of 1000" should both be
red (TOPIC 1's whole point), but they are not the same situation. Encode the difference via
**fill opacity** or a small count badge, not by softening the colour back toward yellow/green —
this codebase already has precedent for exactly this kind of secondary-signal-via-opacity
encoding (the existing growth halo: a wider translucent ring for a location whose events are
still accelerating, independent of its tier colour).

---

### TOPIC 4 — Scope boundaries / explicitly deferred

#### SUB-TOPIC 4.1 — Percentile aggregates: drop from v1

`critical_count >= 1` and `p95_severity >= TIER_RED` are not independent signals: p95 crossing
0.67 requires at least ~5% of a group's events to individually score ≥0.67, which for any
realistic cell size already implies `critical_count >= 1`. The percentile clause therefore adds
detection power only in the specific case where "critical" is defined more strictly for the
percentile check than for the count (e.g. credibility-filtered events feed the count, raw
severity feeds the percentile) — a distinction this codebase doesn't draw today. Until it does,
implementing `percentile_cont` (an ordered-set aggregate requiring a sort per group, unlike
every other aggregate in this table) buys no additional correctness for real cost. Reconsider
only if/when TOPIC 1.3's "credible critical" filtering actually ships.

#### SUB-TOPIC 4.2 — "Trusted source" credibility: new scope, not a query change

No column, table, or heuristic anywhere in `s2grid_backend` or the GDELT ingest scores source
reliability. Building this would mean either a new per-source trust table (populated how, by
whom, updated how often?) or a proxy heuristic (e.g. outlet allow-list, mention count as a weak
corroboration signal) — a genuinely separate project, not a follow-on to this spec. Flagged here
so it isn't silently assumed to be part of "implement the tiering fix."

#### SUB-TOPIC 4.3 — Strict rule's casualty clause: cheap, available now

Unlike 4.1/4.2, the strict rule's `casualty_flag` needs no new infrastructure — `cas_kill`,
`cas_wound`, `cas_arrest`, `cas_affect` are already columns on every event and already feed
`SEV_EXPR` (`backend/sources/s2_grid/docs/SEVERITY_SCORE_REFERENCE.md`). This is why TOPIC 1.3
lists the strict rule as implementable today, in contrast to the source-trust half of "credible
critical."

---

## CONSOLIDATED SPECIFICATION

**Rule (default):**
```
RED    = critical_count >= 1        (critical_count = events with sev >= TIER_RED)
YELLOW = RED is false AND elevated_count >= 1
GREEN  = otherwise
```
**Rule (strict, config toggle):** replace `critical_count >= 1` with
`critical_count >= 2 OR (critical_count >= 1 AND casualty_flag)`.

**One function, every caller:**
```python
def cell_tier(critical_count, elevated_count, casualty_flag=False, strict=False):
    if strict:
        if critical_count >= 2 or (critical_count >= 1 and casualty_flag):
            return "red"
    elif critical_count >= 1:
        return "red"
    return "yellow" if elevated_count >= 1 else "green"
```

**Call sites to change** (all in `backend/s2grid_backend/service.py`):

| # | Function | Change |
|---|---|---|
| 1 | `_locations()` (~line 709) | add `critical_count`, `elevated_count`, `max_severity`, `casualty_flag` to the per-location `SELECT` (`FILTER`/`max`/`bool_or`, no percentile) |
| 2 | `api_map.build()` (~lines 759-798, 800-810) | fold the four new fields into cells by simple sum/max/OR (same loop `n`/`sev_sum` already use); call `cell_tier(...)` instead of `tier(sev)` for both points (line 769) and cells (line 808) |
| 3 | `_today_cell_tiers()` (lines 2358-2394) | accumulate the same four fields per token; return them instead of (or alongside) the mean |
| 4 | `check_tier_rules()` (line 2452) | call `cell_tier(...)` instead of `tier(sev)` |
| 5 | `S2Map.jsx` tooltip | add the critical/elevated counts to the tooltip string (TOPIC 3.1) |
| 6 | Cell/point rendering | drive fill-opacity or a count badge from `critical_count`/`elevated_count`, independent of the tier colour itself (TOPIC 3.2) |

**Kept unchanged:** `tier(sev)` (mean-based) stays defined and available as a secondary,
analytical figure — it is simply no longer what `api_map`/`check_tier_rules` call to decide
colour. `SEV_EXPR` and the per-event score itself are untouched by this spec.

**Correction (2026-09-22):** when `critical_min`/`elevated_min` (the frontend's aggregation
threshold bar) were added on top of this spec, the casualty clause above was implemented as an
unconditional `critical_count >= 1 and casualty_flag` — active regardless of `strict` — instead
of staying scoped to the strict rule as written here. Since GDELT's casualty fields
(`cas_kill`/`cas_wound`/`cas_arrest`/`cas_affect`) are populated on most conflict-adjacent events
in this feed, that unconditional form made almost every cell with any critical event turn red
no matter how high a user set `critical_min` (e.g. 50), defeating the slider outright.
`cell_tier()` now gates the casualty clause behind `strict and critical_min <= 2`, matching what
this spec actually says: casualty substitutes only for the second corroborating event strict's
own fixed floor of 2 would otherwise demand, never for a user-raised `critical_min`, and never
outside `strict` at all (off by default, and not exposed in the frontend UI today).

**Rollout order:** 1 → 2 (map visibly fixed) → 3 → 4 (alerting fixed) → 5 → 6 (presentation
polish). Steps 1-4 are the correctness fix; 5-6 are UX and can ship separately/later without
leaving the underlying bug in place.
