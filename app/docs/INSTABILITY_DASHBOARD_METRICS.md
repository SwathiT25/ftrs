# Instability Analysis Dashboard — Metrics Reference

2026-10-07

## Overview

Every colour, count and number on the Instability Analysis dashboard (`/`) is computed from one quantity: a per-event severity score between 0 and 1, aggregated over GDELT events that pass the active filters. Nothing is precomputed per cell; each map request recomputes counts and tiers in SQL and caches the result for 120 seconds.

The data comes from two Postgres schemas:

| Table | Role | Grain |
| --- | --- | --- |
| `filtered.filtered_table` | Code authority: the extended thematic taxonomy (`alteredeventrootcode`, `alteredeventcode`). Every filter, tick list and label uses it | One row per (event, mention) |
| `filtered_ecv2_prod_metrics.event_base` | Measurements: Goldstein scale, QuadClass, casualty counts, dates | One row per event |
| `filtered_ecv2_prod_metrics.geo_*` | Location of each event (lat/lon, feature id, country, admin1) | One row per location |
| `filtered_ecv2_prod_metrics.event_decay` | Growth fit per event (accelerating or decaying) | One row per fitted event |
| `raw.gkg` | Article page titles for the news panel only | One row per GKG document |

The classified set is the dashboard's universe: about 3.9 M of event_base's 8.5 M geolocated events carry a thematic classification, so tick-list counts always add up to what the map shows. Only point locations are mapped; country- and state-centroid locations (GDELT geo types 1, 2 and 5) are excluded so thousands of unrelated events do not pile onto one fake coordinate.

The backend is `backend/s2grid_backend/` (`service.py` holds every query; `main.py` exposes them under `/api/s2/*`). The frontend is `src/pages/S2Grid/`.

## Event inputs and filters

An event counts toward any metric only if it is a point location, falls inside the selected date window, and matches every ticked root, event code and country. Filters combine with AND; within one list, ticked values combine with OR.

**Fields every metric reads** (all from `filtered_ecv2_prod_metrics.event_base`, alias `b`):

| Field | Meaning | Used by |
| --- | --- | --- |
| `goldsteinscale` | GDELT Goldstein score, −10 (most destabilising) to +10 (most cooperative) | Severity (both colour modes) |
| `quadclass` | 1 verbal cooperation, 2 material cooperation, 3 verbal conflict, 4 material conflict | Weighted severity, QuadClass series |
| `cas_kill`, `cas_wound`, `cas_arrest`, `cas_affect` | Casualty counts extracted from the article; NULL when none were found | Weighted severity, casualty flag |
| `eventrootcode`, `eventcode` | Thematic taxonomy (roots 13–20 carried from CAMEO, 21–39 added by the classifier) | Root / code filters and tick lists |
| `countrycode` | FIPS 10-4 country (e.g. IN, PK) | Country filter and tick list |
| `lat`, `lon`, `is_point_location` | Event location; only point locations are mapped | Dots, cells, viewport filter |
| `hour_bucket` | Detection time (DATEADDED) truncated to the hour | Every date filter and time series |
| `globaleventid` | Event identity | Distinct-event counting, news join |

**Date window.** The date picker filters on detection time (`hour_bucket`, i.e. GDELT DATEADDED), never on GDELT's own event date, which reaches back to 2016 and would scatter today's news across a decade. One picked date means that calendar day in UTC; "All dates in window" removes the date filter. A duration button (`span`) means that many days ending on the picked date (default: the latest data day).

| Span key | Days | Series bucket |
| --- | --- | --- |
| 1d | 1 | 1 hour |
| 7d | 7 | 1 hour |
| 14d | 14 | 3 hours |
| 21d | 21 | 3 hours |
| 1m (default) | 30 | 6 hours |
| 2m | 60 | 12 hours |
| 3m | 90 | 1 day |

The latest day is partial (the feed stops mid-day), so its counts read lower than a full day's. Series windows are clamped to where data actually stops, so the graph does not drop to zero for hours GDELT has not delivered yet.

**Viewport.** Map requests add the visible bounding box, padded by 15% of its height (between 0.05° and 5°). A viewport across the antimeridian becomes two longitude ranges.

## Severity score (per event)

Each event gets one severity value w(e) between 0 and 1, where higher means more destabilising. The Severity section of the left rail picks which formula produces it: **Algorithm Based** (the default, `color_mode=weighted`) or **Goldstein scale** (`color_mode=goldstein`).

### Algorithm Based (weighted harm score)

Frozen metrics spec v1.2, metric 3, with constants α = 0.3, β = 0.2, γ = 0.5. Three terms, each already in [0, 1]:

$$
G(e) = \frac{\max(0,\, -\mathrm{goldstein}(e))}{10}
$$

$$
Q(e) = \begin{cases} 1.0 & \mathrm{quadclass}=4 \text{ (material conflict)} \\ 0.6 & \mathrm{quadclass}=3 \text{ (verbal conflict)} \\ 0.1 & \mathrm{quadclass}=2 \text{ (material cooperation)} \\ 0 & \mathrm{quadclass}=1 \text{ (verbal cooperation)} \end{cases}
$$

$$
C(e) = \min\!\left(1,\; \frac{\ln(1+k) + 0.5\ln(1+w) + 0.25\ln(1+a) + 0.1\ln(1+f)}{\ln 1001}\right)
$$

where k, w, a, f are the event's killed, wounded, arrested and affected counts (missing values count as 0). The casualty term saturates at 1 once the weighted log-sum reaches ln 1001 (about 1,000 killed).

The score depends on whether the event carries any casualty reading:

$$
w(e) = \begin{cases} 0.3\,G + 0.2\,Q + 0.5\,C & \text{if any casualty field is non-NULL} \\ \dfrac{0.3\,G + 0.2\,Q}{0.5} & \text{otherwise} \end{cases}
$$

The second case renormalises the two signals that exist, so an event with no casualty data can still reach 1.0. Because G clamps every non-negative Goldstein value to 0, a routine statement and a peace treaty both score 0: this is a harm score, not a conflict–cooperation gradient.

Examples:

- An armed attack (Goldstein −10, QuadClass 4) with 5 killed scores 0.3 + 0.2 + 0.5 × ln 6 / ln 1001 = 0.63.
- The same attack with no casualty reading scores (0.3 + 0.2) / 0.5 = 1.0.
- A verbal threat (Goldstein −4, QuadClass 3) with no casualties scores (0.12 + 0.12) / 0.5 = 0.48.

### Goldstein scale

A linear inversion of the raw Goldstein score, with no QuadClass or casualty term:

$$
w(e) = \min\!\left(1,\, \max\!\left(0,\, \frac{10 - \mathrm{goldstein}(e)}{20}\right)\right)
$$

Goldstein +10 maps to 0.0, 0 maps to 0.5, and −10 maps to 1.0. Unlike the weighted score, it separates cooperative events from neutral ones.

### Per-event tier

Each event's own score is cut into three tiers. The cuts are adjustable with the threshold bar under the mode toggle.

| Mode | Green (normal) | Amber (elevated) | Red (critical) | Default cuts |
| --- | --- | --- | --- | --- |
| Algorithm Based | w < yellow cut | yellow cut ≤ w < red cut | w ≥ red cut | 0.34 / 0.67 |
| Goldstein scale | Goldstein > green bound | between the bounds | Goldstein < red bound | −2 / +2 |

The weighted defaults were calibrated so that, over 90 days of point-location events, about 66% are green, 21% amber and 13% red. Goldstein bounds are converted into the same 0–1 risk space with (10 − g) / 20, so the default −2 / +2 becomes red ≥ 0.6 and amber ≥ 0.4. An inverted pair (yellow ≥ red, or red bound ≥ green bound) falls back to the defaults.

## S2 cells (the grid)

A cell's number is the count of distinct articles behind its events, and its colour is the tier of those events combined by the aggregation rule chosen in the left rail. Both come from one pass, in this order:

1. **Deduplicate events.** GDELT often records one incident twice with the actors swapped. Events at the same coordinate, in the same minute, with the same code and the same actor pair (in either order) collapse to one, keeping the most-mentioned.
2. **Group by location.** Deduplicated events group by exact (lat, lon). Per location the query computes the counts and severities in the table below.
3. **Assign each location to a cell.** The location's lat/lon maps to one S2 cell at the current level, using the cube-face S2 projection (`s2.py`).
4. **Fold locations into the cell** as described below, then decide the cell's tier.

**Cell level from zoom.** Level = map zoom, clamped to 2–15 (zoom 0–1 use level 2, zoom 2 uses 3, zoom 3–4 use 4). The scale bar shows the equatorial edge length, 40,075 km / 4 / 2^level: about 626 km at level 4, 2.4 km at level 12, 306 m at level 15. Cells away from the equator are smaller and drawn as rotated quadrilaterals.

**What each cell carries:**

| Field | Calculation | Shown as |
| --- | --- | --- |
| `n` (count) | Distinct article URLs across all events in the cell: the union of each location's URL set, not the sum. Events without a resolved URL count once per (place, event description). Falls back to raw deduplicated events when more than 100,000 events in view are still unresolved | Number on the cell, header totals |
| `n_loc` | Number of distinct locations in the cell | Tooltip |
| `sev` (mean severity) | Raw-event-weighted mean of the locations' mean severities = mean w(e) over all the cell's events | Tooltip; decides colour in Average mode |
| `sev_max` | Highest single-event w(e) in the cell | Tooltip |
| `critical_count` | Events whose own w(e) ≥ red cut, summed across locations | Tooltip; decides colour in Aggregation mode |
| `elevated_count` | Events with yellow cut ≤ w(e) < red cut, summed | Tooltip; decides colour in Aggregation mode |
| `casualty_flag` | True if any event in the cell carries a casualty reading | Only used by the strict rule below |
| `growth`, `growing` | Share of fitted events that are accelerating (see Growth) | Halo |

**Cell colour (tier).** The left rail's second toggle picks how a group of events becomes one colour:

- **Average (mean)**, the default: the cell's mean severity is cut with the same thresholds as a single event (0.34 / 0.67 by default). Many routine events can dilute a few critical ones: 95 events at 0.10 and 5 at 0.90 average to 0.14, which is green.
- **Aggregation (count)**: red if `critical_count` ≥ the critical minimum, otherwise amber if `elevated_count` ≥ the elevated minimum, otherwise green. Both minimums default to 1 (one critical event makes the whole cell red) and can be set from 0 to 50 with the threshold bar. Setting the elevated minimum to 0 makes every non-red group amber.

A server flag, `S2_TIER_STRICT=true` (off on the live deployment), raises the critical minimum to at least 2 in Aggregation mode, and accepts 1 critical event plus a casualty reading as a substitute for the second event.

## Dots and the location card

A dot is one GDELT location (one exact coordinate). Its numbers come from the same filtered, deduplicated events as the cells. The "Stored metrics" card that opens on click comes from a different, prebuilt table and ignores the code filters.

### Dots on the map

| Field | Calculation | Shown as |
| --- | --- | --- |
| `n` | Distinct article URLs behind the location's deduplicated events (raw event count if URLs are unresolved) | Dot size, tooltip |
| `sev` | Mean w(e) over the location's events | Tooltip; colour in Average mode |
| `sev_max` | Highest single w(e) | Tooltip |
| `critical_count`, `elevated_count` | Events at or above the red cut / between the cuts | Colour in Aggregation mode |
| `tier` | Same rule as cells (Average or Aggregation) | Dot colour |
| `mentions` | Sum of GDELT mentions across the location's events | Tooltip |
| `tone` | Mean article tone (GDELT AvgTone) across events | Tooltip |
| `growth`, `growing` | Share of fitted events that are accelerating; growing if ≥ 50% | Halo |
| `place`, `last` | GDELT place name; latest detection time | Tooltip |

The browser receives at most 4,000 dots, ranked by (3 × mean severity + 1) × count so the busiest and most severe survive. Dropped dots are still counted in their cells.

### Stored metrics for this location

Clicking a dot reads `filtered_ecv2_prod_metrics.geo_metrics` at location grain (and the parent admin-1 and country rows). These numbers cover every event ever recorded at the place, all codes and the whole window, so they do not change with the root, code or date filters. They are rebuilt by the external GDELT metrics job (spec version "2.1-filtered"; last rebuilt 2026-10-07 11:06 UTC).

| Card row | Stored column(s) | How it is defined | Verified |
| --- | --- | --- | --- |
| Harm score | `harm_score`, `severity_tier` | 0–100 location-level harm score built from the Goldstein, QuadClass and casualty components (`harm_component_g/q/c`). Tier A = the location has at least one tier-A (highest-severity) event; tier B = none, and then the score is empty | Range and tier rule checked live |
| Velocity | `velocity_mean`, `velocity_peak` | Events per observed hour (mean) and the highest hourly rate | Mean ≈ n_events / observation_hours (mean difference 0.012) |
| Acceleration | `acceleration_peak`, `acceleration_trough` | Largest rise and largest fall in hourly rate between consecutive hours | From the build spec; not recomputed |
| Half-life | `half_life_hours`, `fit_r2`, `n_events_fitted` | Exponential decay fitted to each event's mentions-per-hour curve; half-life = time for attention to halve. r² is the fit quality | Mean fit r² across the corpus ≈ 0.40 |
| Growing events | `n_events_growing` / `n_events_fitted` | Events whose fitted decay rate is negative (mentions still rising) | Same field drives the halo |
| Tone | `tone_mean`, `tone_zscore_latest`, `tone_zscore_peak` | Mean article tone; z-scores against the trailing 24 buckets (needs 24 full buckets, so often blank) | |
| Anomaly buckets | `n_anomaly_buckets` | Hours whose tone z-score crosses the anomaly threshold | |
| Conflict share | `conflict_share`, `material_conflict_share` | (n3 + n4) / total and n4 / total, where n1–n4 are event counts per QuadClass | Exact, checked live |
| Quad score | `quad_score` | (n1 + n2 − n3 − n4) / total: +1 all cooperation, −1 all conflict | Exact, checked live |

Other stored columns not shown on the card include `collapse_ratio` (= `started` / `started_deduped`, verified), `syndication_ratio`, `severity_p95`, `severity_max` and `corr_tone_severity`.

## Growth and the selection metrics panel

### Growth halo and "Growing only"

An event is **growing** when its fitted decay rate is negative, meaning its mentions per hour were still rising at the end of the window (`event_decay.decay_state = 'growing'`). Only events with a fitted decay curve count.

$$
\mathrm{growth} = \frac{\#\,\text{growing events}}{\#\,\text{fitted events}} \qquad \mathrm{growing} \iff \#\text{fitted} > 0 \;\wedge\; \mathrm{growth} \ge 0.5
$$

The same rule applies to a dot (its own events) and to a cell (summed across its locations). A growing dot gets a wider translucent halo; a growing cell gets a thicker, more opaque border. "Growing only" in the left rail hides every cell and dot whose `growing` is false; it filters in the browser and changes no other number.

### KPI tiles

The right-hand "Selection metrics" panel recomputes everything from `event_base` for the current filters, the chosen span, and the current scope (whole view, one clicked cell, or one clicked dot). Events are deduplicated the same way as on the map.

| Tile | Calculation |
| --- | --- |
| Distinct URLs / Events | Distinct article URLs in the selection (falls back to deduplicated events); the note shows raw events and total mentions |
| Mean severity | Event-weighted mean w(e) over the whole span; note = red events / all tiered events, as "% critical". Tile colour uses the active cuts |
| Velocity | Total events / (span days × 24): events per hour; note = highest bucket velocity |
| Acceleration | Largest increase in velocity between consecutive buckets; note = largest decrease |
| Conflict share | (QuadClass 3 + 4) / all events; note = QuadClass 4 / all events ("material") |
| Casualty-flagged | Number of events carrying at least one casualty reading (never a sum of casualty numbers) |

### Charts

Each chart has one point per bucket (bucket size from the span table in "Event inputs and filters"). Empty buckets are filled with zero so quiet periods are visible, and a partial final bucket is dropped from the bars but kept in the tile totals.

| Chart | Per-bucket value |
| --- | --- |
| Events (trend) | Deduplicated events in the bucket; tooltip adds mentions |
| Acceleration | velocity(bucket) − velocity(previous bucket), where velocity = events / bucket hours; first bucket = 0 |
| Severity mix | Counts of events in each tier (normal / elevated / critical) under the active colour mode and cuts |
| Cooperation ↔ conflict | Counts per QuadClass 1–4 (verbal cooperation, material cooperation, verbal conflict, material conflict) |
| Tone | Mean GDELT article tone of the bucket's events, against a zero line |
| Busiest locations | Top 8 dots in view (or in the clicked cell) by count, coloured by their tier; this comes from the map payload, so it follows the map's date, not the span |

The "Window" box also reports quiet buckets (buckets with zero events) and the peak bucket (the bucket with the most events).

### Clicked event

Clicking a row in the event list shows that single event: its w(e) and tier, QuadClass, mentions and tone, the fitted half-life with its r² and mentions-per-hour curve, and the parsed casualty readings with a link to the reporting document.

## Counts in the filter rail, header and map footer

The numbers beside tick boxes are raw event counts for the selected date, so they do not match the map's distinct-URL counts and they ignore most other filters.

| Where | Number | Calculation |
| --- | --- | --- |
| Rail header | "N mappable events · start → end" | All point-location events in `event_base`, counted once at server start, with no date or code filter; start/end = first and last detection day in the data |
| Country list | Count per country | Point-location events with that country code on the selected date. Ignores root/code ticks |
| Thematic root codes | Count per root | Point-location events with that root on the selected date. Ignores country ticks |
| Thematic event codes | Count per code | Point-location events with that code, under the ticked roots, on the selected date. Only codes present that day are listed |
| Map status line | "N events · M locations (K drawn) · T ms" | N = sum of cell counts (distinct URLs); M = distinct coordinates in view; K = dots actually drawn when over the 4,000 cap; T = server build time |
| Scale bar | "S2 level L · cell ≈ X km · C cells" | L from zoom; X = 40,075 / 4 / 2^L km at the equator; C = cells with at least one event in view |

Tick-box counts are not deduplicated for swapped-actor duplicates, while the map and metrics are, so a code's tick count can be slightly higher than what the map shows for it.

## News panel, alert rules and the bell

### News panel

The news panel lists the articles behind one picked event, one dot, or one whole cell, under the current filters.

1. **Pick events.** One clicked event, or the 12 most-mentioned events at the dot or in the cell.
2. **Collect mentions.** Up to 120 article mentions of those events, oldest first. URL, time and tone come from `filtered.filtered_table`; the page title comes from `raw.gkg`.
3. **Merge duplicates.** Two mentions are one story when the URL is identical, one normalised title is a prefix of the other, or their character-sequence similarity is at least 0.70. Merged copies raise the story's `n_copies`.
4. **Show** at most 25 stories, with outlet (the URL's host), time and tone.

### Alert rules

A rule watches a hand-picked set of S2 cells at one level, optionally narrowed to countries, roots and event codes (empty = any). A background poller checks every 5 minutes. There are two rule types:

| Type | Fires when | Details |
| --- | --- | --- |
| Event | Any new event (detected since the last check) matches the rule's countries/codes and lies in one of its cells | No severity threshold. Each (rule, event) pair fires once. The check looks at up to 500 newest matching events |
| Tier (colour change) | A watched cell's tier worsens: green → amber or amber → red | Tier is recomputed each tick over the latest data day (UTC), with the rule's own saved colour mode, cuts and aggregation rule, exactly as the map would colour it. Staying the same or improving never fires; the first check only records a baseline. The alert lists the unique article URLs of the events in the tier just entered |

Tier alerts use raw events for the day, while the map deduplicates swapped-actor duplicates, so the alert's view of a cell can differ slightly from the map's.

### The bell

The number on the bell is the count of alert-log rows newer than the last one this browser marked as seen. The log is shared, so the count includes alerts for every user's rules, not just yours.

## Caveats and source references

**Limits to know before quoting a number:**

- **Two severity scales.** The map, tiles and charts use w(e) on a 0–1 scale with green / amber / red. The location card's harm score is a separate 0–100 score with tiers A / B, built by another job. They are not comparable, and 41,961 of 63,982 locations (tier B) have no harm score at all.
- **The location card ignores filters.** It covers all codes at that place over the whole window; the KPI tiles and charts follow your ticks.
- **Casualty numbers are never summed.** GDELT attributes one casualty document to about 10.6 events on average, so the dashboard counts events carrying a reading instead.
- **Counts differ by design.** Tick-box counts are raw events; the map shows distinct article URLs; the metrics tiles show deduplicated events plus distinct URLs. Cell counts fall back to raw events when more than 100,000 events in view are unresolved.
- **Average mode can hide critical events.** A busy cell with a few critical events can stay green under the default Average rule; Aggregation mode surfaces them.
- **Half-life is provisional.** Mean fit r² across the corpus is about 0.40; treat half-life as an indicator.
- **Thematic codes are rule-based.** Roots 21–39 come from a deterministic classifier with no labelled ground truth, and about 54% of geolocated events carry no classification, so they never appear here.
- **Dates are detection dates (UTC).** The calendar day is a UTC day, not an IST day, and the latest day is partial.
- **Open question:** the exact build formulas for the stored location metrics (harm score, acceleration, tone z-scores, anomaly buckets) live in the external GDELT metrics job (spec "2.1-filtered"), which is not in this repository. The definitions above for those rows come from the project's metric glossary and live checks, not from the build code.

**Where each formula lives:**

| Metric | Code |
| --- | --- |
| Per-event severity (both modes), default cuts | `backend/s2grid_backend/service.py` `SEV_EXPR`, `SEV_EXPR_GOLDSTEIN`, `TIER_YELLOW`, `TIER_RED` |
| Threshold handling | `service.py` `_tier_cuts`, `_goldstein_bounds`, `_weighted_bounds` |
| Group tier (Average / Aggregation / strict) | `service.py` `_group_tier`, `tier`, `cell_tier`; strict flag `config.py` `tier_strict_enabled` |
| Dot and cell aggregation, distinct URLs | `service.py` `_locations`, `api_map`, `_attach_distinct_url_counts` |
| Time series and KPI tiles | `service.py` `api_series`; UI `src/pages/S2Grid/S2MetricsPanel.jsx` |
| Stored location metrics | `service.py` `api_location`; UI `src/pages/S2Grid/S2LocationStats.jsx` |
| S2 cell geometry and size | `backend/s2grid_backend/s2.py` (`cell_of`, `cell_edge_km`) |
| News panel | `service.py` `api_news`, `_resolve_news`, `_titles_match` |
| Alerts and bell | `service.py` `match_events`, `fire_rule`, `check_tier_rules`, `api_alert_unread_count` |
| Design notes | `backend/s2grid_backend/SEVERITY_TIERING_SPEC.md`, `backend/sources/s2_grid/docs/SEVERITY_SCORE_REFERENCE.md`, `METRICS.md` |
