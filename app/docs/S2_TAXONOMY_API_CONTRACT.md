# S2 grid on taxonomy v4.1: API contract

Served by `backend/s2grid_backend/service_v41.py` when `S2_SOURCE=v41`. With `S2_SOURCE` unset (or `thematic`) the
routes are exactly the legacy ones; this document only describes what differs. Rollback is setting `S2_SOURCE=thematic`.

Data: `tmc.*` in `shaktidb_news` only (never `gdelt`, never `mention_cache`). Taxonomy v4.1: domains D01–D09, 37 topics,
103 categories (D00, out of scope, is not offered and is dropped from filters). Names come from
`backend/s2grid_backend/data/taxonomy_v41_nodes.json`.

## Route table

| Route | v41 behaviour |
|---|---|
| `GET /api/s2/meta` | legacy keys plus the fields below |
| `GET /api/s2/taxa` | **new**: taxonomy tree with counts |
| `GET /api/s2/countries` | names from `tmc.m_geo_metrics` (grain country) |
| `GET /api/s2/map`, `events`, `series`, `location`, `event`, `news` | same keys as legacy plus the additions below |
| `GET /api/s2/grid` | unchanged (`service.api_grid`, pure geometry) |
| `GET /api/s2/roots`, `codes` | `{"error": "... not available in taxonomy v4.1 mode ..."}` |
| `/api/s2/alerts/*`, all POST routes | unchanged, still the legacy service (alerts on the taxonomy are a later release) |

A missing tmc relation anywhere returns `{"error": "taxonomy data unavailable"}`; a lock held by a metrics swap
(lock_timeout 3 s, retried once) returns `{"error": "taxonomy data is being refreshed, retry in a moment"}`.

## Filters

* `taxa=<code>` replaces `roots`/`codes`; repeatable, comma lists accepted. Shape `^D0[1-9](\.T\d{2}(\.C\d{2})?)?$`,
  then looked up in the tree; a domain or topic expands to its categories.
* Sub-topics, D00 and unknown codes are dropped and echoed as `taxa_ignored` (map, events, series).
* `taxa` given but nothing valid left ⇒ the filter is `false` (matches nothing, never everything).
* `countries`, `date` / `span` / `all` as before. Time filters use `hour_bucket` and are anchored on this table's own
  `max(hour_bucket)`.
* `quality` = `default` | `corroborated` | `off` (label quality, below). Absent or unknown means `default` (this includes the retired `strict`).
* `color_mode` = `goldstein` | `weighted` | `hybrid`. `hybrid` is `tmc.m_event_base.w` (v1.3, 0–1) with
  `hybrid_yellow` / `hybrid_red` cuts (0..1, yellow < red, else defaults 0.12 / 0.67).

## Label quality (`quality=`)

A view filter over `label_confidence`, `n_articles` and `n_sources` of `tmc.m_event_base`. Events below the bar are hidden
from the response; nothing is deleted, relabelled or written.

| `quality` | Rule | Notes |
|---|---|---|
| `default` (also when absent/unknown, incl. the retired `strict`) | `label_confidence >= 0.8` | no minimum article count, so single-article events pass |
| `corroborated` | `n_articles >= 2 OR n_sources >= 3` | opt-in only; hides about three quarters of events |
| `off` | none | every event |

The bar is compared as `%s::real` against the real column, so a stored 0.8 passes `>= 0.8`. It is applied in `_filter` (map,
events, series, news, the cell lookup), in `countries`, and in the `taxa` counts; responses for map, events, series and taxa
echo `quality`. `location` metrics and `situation` come from precomputed pipeline tables (all events) and do **not** follow it.

`taxa` additionally returns, on the root and every domain / topic / category node, `n_hidden` (events in the date + countries
scope that fail the bar), plus root `n_eligible` (= `n_events` + `n_hidden`), `quality` and `quality_rule`. `n_events` is the
shown count; both come from one `GROUP BY category_id` pass, so they always agree with each other. Sum the selected leaves for
the selection-scoped "hidden of eligible" figure.

`meta` advertises `quality_modes`, `quality_default` and `quality_rules`.

## `meta` additions

`source:'v41'`, `taxonomy_version`, `hybrid_bounds {yellow, red}`, `hybrid_defaults {yellow:0.12, red:0.67}`,
`built_at`, `window_start`, `horizon` (all from the last *swapped* row of `tmc.m_build_log`), `stale` (horizon older
than 6 h), `n_events` (point events in `m_event_base`), `date_min`, `date_max`, `known_limits` (list of strings for the UI
banner). The thematic backend omits `source`, which the frontend reads as thematic.

## `taxa`

Params: `date` | `span` | `all`, `countries` (`taxa` is ignored: the tree shows what could be ticked).

```
{source, taxonomy_version, n_events,
 domains:[{code, name, n_events, topics:[{code, name, n_events, categories:[{code, name, n_events}]}]}]}
```

Counts are raw point events from one `GROUP BY category_id`, rolled up in Python; zero-count nodes are included,
sorted by code. `n_events` equals the point-event count for the same date + countries scope.

## Event rows (`events`, `event`)

Added: `class_code`, `class_name`, `class_path` (names joined by ` > `), `label_confidence` (vote agreement share
among in-scope articles, **not** a classifier probability), `n_articles` (in-scope articles), `domain_id`, `topic_id`,
`category_id`. `description` = category name. `eventcode` / `eventrootcode` stay the raw CAMEO values
(informational, never the label). `url` = `primary_doc`; `title` from `raw.gdelt_gkg` (best effort, first 300 urls,
`null` on failure). `classification_method` = `'taxonomy-v4.1-a0r'`. `tier` stays the S2 red/yellow/green; the tmc
evidence tier is `evidence_tier` (A = casualty evidence, B = none). `hybrid_w` / `hybrid_band` are `w` /
`severity_band`.

`events` also returns `total_events` and `distinct_url_count` over the whole deduped scope. A map point's `n` equals
`distinct_url_count` for the same scope (both count distinct `primary_doc`, falling back to place + category).

## `series` additions

`days_effective` (the window actually covered by data), `window_clamped` (the requested window ran past the loaded
data), `summary.domain_counts {D01:n,…D09:n}`. `vel_mean` is events per hour over `days_effective`. The window start is
clamped to the first loaded hour, so a 30-day span over 14 days of data does not average over empty days.

## `location` additions

`situation` (row of `tmc.m_situation_metrics`; headline `harm_k_score` 0–100 and `phase`), `top_categories`
`[{code, name, share, n_stories}]` (top 5, from `m_geo_taxonomy_metrics` level category), `metrics` (row of
`m_geo_metrics`; `harm_score` saturates on short windows), `parents`.

## `event` additions

`articles` `[{url, category_id, category_confidence, in_scope, published_at}]` (max 20, from `article_event_map` joined
to `v_article_scoped` for the model version recorded on the event's own `event_label` row), decay fields from
`m_event_metrics`, `curve` hourly mention counts from `raw.gdelt_mentions`.

## Dedup, severity, halo

* Dedup `DISTINCT ON (lat, lon, minute(dateadded_ts), category_id, least/greatest(actor1, actor2))`, keeping the
  most-mentioned row; the category replaces the legacy CAMEO root in the key.
* `weighted` / `goldstein` use the unchanged SQL on `m_event_base` columns (`cas_*` differ from the old table on about
  2 % of rows). Tiers, cell colours and `agg_mode` follow whichever mode is active.
* Halo: `growing` = share of fitted events (`decay_state IS NOT NULL`) with `decay_state = 'growing'` ≥ 0.5.

## Alerts on taxonomy v4.1 (`/api/s2/alerts41/*`, OFF by default)

Served only with `S2_SOURCE=v41` **and** `S2_ALERTS_V41=true` (`meta.alerts_v41` tells the page). The thematic
`/api/s2/alerts/*` routes, rules, log and poller are untouched and keep running; nothing is migrated automatically.

* **State is isolated**: schema `alerts_v41` (override `S2_ALERTS_V41_SCHEMA`, validated, never `alerts`) in the `gdelt`
  database: `rules`, `log`, `seen_events`, `cooldown`, `state`. The only legacy object read is `alerts.users`
  (recipient directory, SELECT only). Event data is read from `tmc.*` through `q_v41` (one swapped table per statement).
* **The region is a UNION (2026-10-28)**: whole `countries` (any event whose country code is listed, wherever it lies) OR the
  picked S2 `cell_tokens`, for BOTH alert types; at least one of the two. A cell lying entirely inside a selected country adds
  nothing and is dropped on save (`normalised.dropped_cells` in the create/update reply; outlines are matched to the pipeline's
  country names, an unmatched country never drops a cell, so the union stays correct). The area box is computed by the server
  from the kept cells. Before this change countries INTERSECTED the cells and colour alerts ignored countries.
* **An alert is something the map also shows**: scope = taxonomy nodes (`taxa`) + the region above; quality =
  `label_agreement >= min_agreement` (default and floor 0.8; `label_agreement` is the vote-agreement share and
  `label_confidence` is its legacy name, identical values, neither is a classifier probability); severity = `w >=` the
  band cut (tmc edges: yellow 0.12, red 0.67); default band **red**.
* **New = newly labelled**: `m_event_base.labelled_at > rule.created_at` and `> rule.watermark - overlap` (default 6 h, covers
  a late build swap), `dateadded_ts` within 48 h (a backfill or relabel of old articles never alerts). Dedup is
  `PRIMARY KEY (rule_id, globaleventid)`: a relabel never re-fires.
* **One digest per rule per tick** (`UNIQUE (rule_id, tick_at)`), at most 25 events listed, per-cell cooldown (default
  360 min), rolling-24 h cap per rule (default 50, most severe kept), no alerts while the feed is stale (>6 h; one
  `feed_stalled` notice per stall).
* **A rule's tick is one transaction** (digest, dedup rows, cooldowns, watermark). A failed tick advances nothing.
* **When alerts are created (2026-10-28)**: when NEW DATA IS PUBLISHED, not on a timer. The poller (advisory lock `(7303, 2)`,
  the legacy poller holds `(7303, 1)`; started only by the flag) looks at `tmc.m_build_log` every 60 s (a one-row read) and the
  rules run once per new swapped build (`state.last_build_at`); a failed evaluation is retried after 5 min (`state.retry_after`),
  a stale feed is re-checked every poll. A rule that never ran (new, or restarted by an edit) gets its first look at once so
  its baseline exists before the next build. Colour rules watch the picked cells plus every cell of a selected country that
  holds an event on the data day; once a rule has had its first look, a cell it has no colour for yet counts as green before.
  E-mail: `S2_ALERTS_V41_EMAIL=true` (default off); one message per digest, best effort, no retries.
* **Ownership**: a rule belongs to the account that set it (`owner_id`, `owner_name`; the handlers receive the signed-in
  user). A normal user sees, edits, runs, pauses and deletes only their own rules and is notified only for them
  (`unread-count` = digests of their own rules). An admin sees everybody's (`scope=all`, default for admins) or only their
  own (`scope=mine`), can edit any rule, and keeps getting a badge only for their own alerts. A rule from before ownership
  existed has no owner (admins see it; whoever edits it first claims it).
* **Source details**: each listed event carries `source` (publisher host), `title` (best-effort headline), `url`,
  `category_path`, `place`/`country`, `event_time`/`labelled_at`, `w`/`band`, `agreement`, `n_articles`/`n_sources`/`n_mentions`.
  The e-mail (plain + HTML) shows the same, in IST, with the data horizon and who set the alert.
* **Edit** (`rules/update`): the full form again plus `active` (pause/resume). Changing what the rule watches (taxonomy,
  countries, cells, level, severity, agreement) restarts it from now, like a new rule; changing recipients, name, cooldown
  or cap does not.
* **Instant run** (`run`): a real digest now over the latest 24 h of AVAILABLE data (relative to the feed horizon), owner
  notified, e-mail when enabled; same scope/quality/severity/dedup/cap as a scheduled check, no cooldown, not limited by
  the rule's creation time or watermark, watermark unchanged. Allowed on a stale feed (the result says how old the data
  is). Reported events are remembered, so the scheduled check never repeats them. A per-rule transaction lock
  `(7304, rule_id)` stops a scheduled check and an instant run from interleaving.
* Routes (all behind the signed-in-user guard): GET `rules?scope`, `log?after_id&limit&scope`, `unread-count?after_id`
  (`count`, `max_id`), `users`, `status`; POST `rules` (body: `name`, `taxa`, `countries`, `cell_level`, `cell_tokens`,
  `bbox`, `min_band`, `min_agreement`, `cooldown_minutes`, `daily_cap`, `recipient_user_id`, `extra_emails`),
  `rules/update` (same + `id`, `active`), `rules/delete` (`id`), `run` (`id`), `test` (`id`; a **preview**: nothing is
  written or sent).
* **Two alert types** (`alert_type`, fixed at creation): `event` = taxonomy alert (above); `tier` = **colour change** of the
  picked cells. A colour rule has no taxonomy/country scope; it needs its area (`bbox`) and freezes the map's colour
  settings (`hybrid_yellow/red`, `agg_mode`, `agg_critical_min/elevated_min`). Its colours are computed with the SAME code
  as the map (`_locations` + `fold_map`, default label quality, latest data day), so it fires exactly when the colour a user
  sees gets worse. The first check only records each cell's colour (`cell_tier_state`), improvements are recorded silently,
  a worsening (green->yellow, yellow->red) fires once per cell with the per-cell cooldown and the daily cap, and one digest
  per rule per run lists the changed cells (`items` = cells with old/new colour and the events behind the new colour with
  their source details). An instant run of a colour rule re-checks the colours now (cooldown skipped; on the first run it
  records the baseline and says so); the preview reports the worsening cells and the current colour counts.
* Not built yet: per-event e-mail retry; migration of thematic rules.

## Operational rules

* One swapped `tmc.m_*` table per SQL statement (the build swaps by DROP + RENAME). Merging happens in Python.
* `statement_timeout` 20 s, `lock_timeout` 3 s, `TimeZone=UTC`, read-only connection.
* Own cache (120 s TTL) keyed by the latest swapped build id, so a new build invalidates everything; the legacy
  `service._cache` is never touched.
* `m_mention_src` is rebuilt in place on every build and is never read.
