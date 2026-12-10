# Severity Score — Reference (portable, self-contained)

This is the "harm weight" w(e) used by the S2_Grid map (dot/cell color, red/yellow/green tiers)
and alerting. It is **not stored as a plain source column** — it's a derived value, computed
either live in SQL or pre-aggregated into a metrics table. Both paths read from the same
underlying database.

## Database

- **ShaktiDB** — Postgres at `10.10.180.241:13355`, database `gdelt`
- Connection is resolved via `resolve_dsn()` in the `Gdelt` project (`ingest_raw.py`); S2_Grid's
  `app.py` imports that function directly rather than duplicating connection logic.
- Relevant schema: **`filtered_metrics`**

## Table / columns it's built from

**Path A — computed live, per event, in `filtered_metrics.event_base`:**

| column | role |
|---|---|
| `goldsteinscale` | conflict-intensity term |
| `quadclass` | quad-class term (1–4) |
| `cas_kill`, `cas_wound`, `cas_arrest`, `cas_affect` | per-event casualty readings (nullable) |

**Path B — pre-aggregated, per geo key, in `filtered_metrics.geo_metrics`:**

| column | role |
|---|---|
| `harm_score` | same metric, already reduced to one score per (grain, geo_key) |
| `severity_tier` | `'green'` / `'yellow'` / `'red'` bucket of `harm_score` |
| `harm_component_g/q/c` | the three weighted sub-components that summed into `harm_score` |
| `harm_score_tier_a`, `n_tier_a` | tier-A (highest severity) subset stats |

`geo_metrics` is grain-scoped: `grain IN ('country','adm1','loc')`, joined to
`filtered_metrics.geo_dim` on `(grain, geo_key)`.

## The formula (frozen metrics spec v1.2, metric 3)

Constants (from `Gdelt/build_metrics.py`):

```
ALPHA, BETA, GAMMA = 0.3, 0.2, 0.5
CAS_LOG_CEIL = 1001
```

SQL expression (`b` = alias for `filtered_metrics.event_base`), range `[0, 1]`:

```sql
CASE WHEN b.cas_kill IS NOT NULL OR b.cas_wound IS NOT NULL
       OR b.cas_arrest IS NOT NULL OR b.cas_affect IS NOT NULL
     THEN 0.3 * greatest(0, -b.goldsteinscale)/10.0
        + 0.2 * (CASE b.quadclass WHEN 4 THEN 1.0 WHEN 3 THEN 0.6
                                  WHEN 2 THEN 0.1 ELSE 0.0 END)
        + 0.5 * least(1.0, ( ln(1+coalesce(b.cas_kill,0))
                            + 0.50*ln(1+coalesce(b.cas_wound,0))
                            + 0.25*ln(1+coalesce(b.cas_arrest,0))
                            + 0.10*ln(1+coalesce(b.cas_affect,0)) ) / ln(1001))
     -- no casualty reading at all for this event: renormalize over just the two
     -- signals that do exist (goldstein + quadclass), so it's still on a [0,1] scale
     ELSE (0.3 * greatest(0, -b.goldsteinscale)/10.0
        + 0.2 * (CASE b.quadclass WHEN 4 THEN 1.0 WHEN 3 THEN 0.6
                                  WHEN 2 THEN 0.1 ELSE 0.0 END)) / (0.3 + 0.2)
END
```

In words: `w(e) = ALPHA*goldstein_term + BETA*quadclass_term + GAMMA*casualty_term`, where the
casualty term only applies (and the weights only sum to 1) when the event actually carries at
least one non-null casualty reading; otherwise it's goldstein+quadclass renormalized to `[0,1]`.

## Tier cutoffs

```
TIER_YELLOW = 0.34
TIER_RED    = 0.67
```
green: `w(e) < 0.34`, yellow: `0.34 ≤ w(e) < 0.67`, red: `w(e) ≥ 0.67`. These were picked so that,
over a 90-day window of point-location events, the split comes out ~66% green / ~21% yellow /
~13% red.

## Gotchas when using this

- **Never SUM `cas_kill`/`cas_wound`/etc. across events.** `V1COUNTS` (the GDELT field these
  come from) is document-grain, not event-grain — one casualty document is attributed to 10.58
  events on average (known GDELT defect D-003). Summing produced "2.3M killed in a month" in an
  early build. Use `max` per event, or **count events carrying a reading**, never sum the
  readings themselves.
- `harm_score` in `geo_metrics` is a **per-key aggregate** (already reduced across many events)
  — don't re-derive it by averaging `event_base`-level `w(e)` naively without checking how the
  build script (`build_filtered_metrics.py` / `build_metrics.py` in `Gdelt/`) actually reduces
  it; the components (`harm_component_g/q/c`) are stored specifically so the reduction is
  auditable.
- Only point-location events (`actiongeo_type IN ('3','4')`, i.e. `is_point_location`) should
  generally be used for anything map/location-based — types 1/2/5 collapse onto
  country/state centroids.

## Source of truth (if you have repo access)

- `S2_Grid/app.py` — `SEV_EXPR` (~line 101), `TIER_YELLOW`/`TIER_RED` (~line 118)
- `Gdelt/build_metrics.py` — `ALPHA, BETA, GAMMA`, `CAS_LOG_CEIL` (~line 31-32)
- `Gdelt/docs/metrices_formual.md` — the frozen spec itself (metric 3)
- `S2_Grid/METRICS.md` — `geo_metrics` column glossary
