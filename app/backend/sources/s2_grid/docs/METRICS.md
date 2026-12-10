# What the metrics schema supports — and what the panel makes of it

An analysis of `metrics.*` for the right-hand panel: which columns are **static** (one stored
number per key — a card), which are **time series** (a graph), what each graph is for, and what
can honestly be inferred from them. Every claim here was checked against the live tables.

## 1. The tables, by grain and time resolution

| table | grain | time | what it is good for |
|---|---|---|---|
| `filtered_metrics.event_base` | one row per geolocated event | `hour_bucket` (hourly) | **codes and measurements in one place.** `eventrootcode`/`eventcode` hold the extended thematic taxonomy; the rest of the columns are the measurements. Every tick box and every chart reads this |
| `filtered.filtered_table` | one row per (event, mention) | `mentiontimedate` | only what exists at mention grain: news URLs/times, the per-event decay curve, and the classifier's audit trail |
| `filtered_metrics.geo_hour` | (grain, geo_key) × hour | hourly | a ready-made per-place time series — but **all codes together**, no code column |
| `filtered_metrics.geo_metrics` | (grain, geo_key) | none — one row | the frozen spec's 8 metrics, already computed. Static by construction |
| `filtered_metrics.event_decay` | one row per event | none (fitted from a curve) | per-event λ / half-life / state; the curve it was fitted to is rebuilt from `filtered_table`'s mention rows |

Two consequences shape the whole panel.

**First: everything is built over the classified subset.** `filtered_metrics.*` is what
`build_metrics.py` produces when run over the reclassified events, so the codes and the numbers
share one schema and one grain — and the UI's universe is its 3.28 M point-location events. The
one table that is *not* event-grain, `filtered.filtered_table`, is only ever read one row per
event (`LATERAL … LIMIT 1`) or by id; a plain join would multiply every event by its mention
count and inflate every count on the page.

**Second: `geo_metrics` and `geo_hour` have no event-code column.** A "velocity of protests in Delhi" number cannot be read out of `geo_metrics` — it has
to be recomputed from `event_base`. So the panel does both and labels which is which:

- charts + the KPI row → recomputed from `event_base`, **filtered by your ticks**
- "Stored metrics for this location" → read from `geo_metrics`, **all codes at that place**

## 2. Static vs graphable, column by column

### Static — one number, shown as a card or a table row

| column | grain | why static |
|---|---|---|
| `n_events`, `n_mentions`, `observation_hours`, `is_censored_24h` | geo | totals over the whole window |
| `first_bucket`, `last_bucket` | geo | window edges |
| `harm_score`, `harm_score_tier_a`, `harm_component_g/q/c`, `severity_tier`, `n_tier_a` | geo | one score per key; the components explain how it was reached |
| `velocity_mean`, `velocity_peak` | geo | summaries **of** a series, not the series |
| `acceleration_peak`, `acceleration_trough` | geo | same — the extremes of a series |
| `started`, `started_deduped`, `collapse_ratio` | geo | counts; `collapse_ratio` = started ÷ deduped |
| `tone_mean`, `tone_zscore_latest`, `tone_zscore_peak`, `n_anomaly_buckets` | geo | z-scores are already a reduction over 24 trailing buckets |
| `corr_tone_severity`, `corr_tone_severity_tier`, `n_events_corr` | geo | a correlation is a single statistic |
| `half_life_hours`, `lambda`, `fit_r2`, `n_events_fitted`, `n_events_growing` | geo/event | fitted parameters |
| `quad_score`, `conflict_share`, `material_conflict_share`, `n1…n4` | geo | shares over the window |
| `casualty_source_doc_count`, `cas_doc`, `cas_kill/wound/arrest/affect` | geo/event | per-event readings; **never summed** (see §5) |
| `spec_version`, `built_at` | geo | provenance |

### Graphable — a value per time bucket

| series | source | form used |
|---|---|---|
| event count per bucket | `event_base` group by bucket | area line ("Events per bucket") |
| **velocity** = events ÷ hour | derived from the same counts | same chart (velocity is the count, rescaled) + KPI |
| **acceleration** = Δvelocity between buckets | derived | diverging bars around zero |
| severity mix (normal / elevated / critical) | `event_base` + `w(e)` | stacked share columns |
| quad-class mix 1→4 | `event_base.quadclass` | diverging stacked columns |
| tone | `event_base.tone_mean` | line against a zero baseline |
| mentions, distinct locations per bucket | `event_base` | in the tooltip of the trend chart |
| per-location hourly counts / tone / quad | `filtered_metrics.geo_hour` | available, unfiltered by code — the panel prefers the filtered `event_base` version |
| mentions per hour for one event | `filtered_table` (`mentiontimedate`) | bars + the fitted exponential |

## 3. The graphs, and what each one is for

1. **Events per bucket (trend).** The shape of attention. Peak is direct-labelled. Reading it:
   a spike that decays over 1–2 buckets is one story being syndicated; a plateau over days is a
   sustained situation.
2. **Acceleration.** Trend answers "how much", acceleration answers "is it still building".
   Red above the zero rule = the arrival rate is rising. A run of red bars is the signature of an
   escalating situation; alternating red/blue at high amplitude is just news-cycle noise.
3. **Severity mix.** Shares, not counts, so a quiet day and a busy day are comparable. A widening
   red band while total volume is flat means the *same* amount of news turning more severe.
4. **Cooperation ↔ conflict.** CAMEO quad class is an ordered scale, so it is drawn as a
   diverging stack: two blue cooperation steps below, two red conflict steps above. The share of
   material conflict (darkest red) is the one to watch — verbal conflict is cheap, material is not.
5. **Tone.** Mean article tone against zero. Divergence between tone and severity is
   informative: `corr_tone_severity` on the location card says whether the two usually agree
   there at all.
6. **Busiest locations.** Ranked bars, scoped to what is on the map, coloured by severity tier.
7. **Mentions per hour (event mode).** The decay curve with the fitted exponential dashed over
   it — the only place the model can be judged by eye. Mean `fit_r2` across the corpus is ~0.40,
   so "half-life 43.8 h" deserves that visual check before you quote it.

## 4. What can be inferred for one specific event

Clicking an event row gives everything the schema holds about it:

- **`w(e)` severity and its inputs** (Goldstein, quad class, casualty readings) — why it is the
  colour it is on the map.
- **`decay_state`** — `growing` means the fitted λ is negative, i.e. mentions were still rising
  when the window ended. This is what the map's halo is drawn from.
- **`half_life_hours` + `fit_r2` + the curve** — how long the story held attention, and whether
  the number is trustworthy for this event.
- **`observation_hours` / `is_censored_24h`** — an event detected near the end of the window has
  not been observed long enough for its decay to mean anything. The panel shows the flag rather
  than quietly presenting a fitted number.
- **Actors** (`actor1code` → `actor2code`) — CAMEO/TABARI dictionary labels, not article text
  (D-006), so treat them as coarse.
- **How it was classified** — `classification_method` (topic_match / entity_fallback), the
  `matched_signals` that fired (e.g. `theme:MARITIME_PIRACY;theme:MARITIME`) and the runner-up
  root. Without this the thematic code is an assertion; with it you can judge whether to believe
  it for this event.
- **The reporting document** for casualty readings, so the number can be traced to its source.

## 5. Limits worth knowing before you quote any of this

- **Casualty readings must not be summed.** `V1COUNTS` is document-grain and one casualty
  document is attributed to 10.58 events on average (D-003). Summing `cas_kill` over a filter
  produced "2.3 million killed in a month" in an early build of this panel. The panel now counts
  **events carrying a reading** instead, which is a real quantity.
- **`geo_metrics` is not code-filtered.** The location card is every event at that place. It is
  labelled that way on screen; do not read it as "protest harm score".
- **`tone_zscore` reaches only 138 of 18,642 locations** — it needs 24 full trailing buckets. A
  blank z-score means "not enough history", not "normal".
- **The decay model is provisional** (mean `fit_r2` ≈ 0.40). Half-life is an indicator, not a
  measurement.
- **Velocity is comparable across spans, event counts are not.** A 3-month view buckets by day
  and a 1-week view by hour, so raw bucket counts differ by 24×; velocity (events/hour) is
  divided through and stays comparable. That is why the KPI is velocity, not "events per bucket".
- **The window is 90 days** (2026-05-02 → 2026-07-31) and the last day is partial (ends 09:45
  UTC). A 3-month span is therefore the whole dataset, not a rolling quarter.
- **`event_day` is not the detection date** (D-014). Everything here is anchored on `DATEADDED`.
- **The thematic codes are rules, not ground truth.** `classify_gdelt_events.py` is a
  deterministic rule engine; there is no labelled corpus for the 21–39 scheme, so it guarantees
  completeness, validity and determinism — not accuracy. The per-event `classification_method`
  and `matched_signals` are the audit trail; use them before trusting a thematic filter.
- **54% of geolocated events have no classification** and are therefore invisible in this UI.
  That is a property of the filtered table's input, not of the map.
