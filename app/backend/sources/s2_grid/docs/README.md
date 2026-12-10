# S2 grid UI

A world map over the **reclassified** event set: pick a **date**, a **thematic root code**, then
an **event code** within it, and see where those events are — on an S2 cell grid you can zoom in and out of, with
each location coloured green / yellow / red by severity and ringed when it is still growing.
Click a location for the events behind it and the news coverage that reported them.

```bash
cd S2_grid_UI
../Gdelt/.venv/bin/python app.py            # http://127.0.0.1:8130
../Gdelt/.venv/bin/python app.py --host 0.0.0.0 --port 9000   # reachable off-box
python3 s2.py                               # self-check on the S2 math
python3 prepare_basemap.py                  # rebuild the vendored borders from Natural Earth
```

`--host 127.0.0.1` is loopback **on the server**, so browsing from another machine needs
`--host 0.0.0.0` and the box's own IP (`http://10.10.180.241:8130`), the same trap as the
Postgres container.

No new Python dependencies: it reuses the Gdelt project's `psycopg` and its `resolve_dsn()`, so
the database it reads is whatever `Gdelt/.env`'s `PRIMARY_POSTGRES_*` points at — as of
2026-08-05 that is **ShaktiDB, `10.10.180.241:13355`, db `gdelt`** (migrated off the old
`gdelt-postgres` container on `:5434`; see "Database" below). Leaflet and the Natural Earth
borders are vendored under `static/vendor/`, so nothing is
fetched from a CDN — the one exception is the **Street tiles** checkbox, which is off by default
and is the only thing here that touches the network. It loads CARTO's key-free `dark_nolabels`
basemap; while it is on, the country fill is dropped to transparent so the tiles show through
the land. (With an opaque fill the tiles are only visible over water — Leaflet's tile pane sits
below the overlay pane, so the borders paint over them.)

Everything is read-only. Each connection is opened with `read_only = True`; no statement in this
directory can write to the database.

## Database

Since **2026-08-05** this UI reads ShaktiDB, not the original `gdelt-postgres` container:

| | value |
|---|---|
| host / port | `10.10.180.241:13355` (container `news-media`, image `shaktidb:18.4.1.0`) |
| database | **`gdelt`** — a dedicated database, *not* `shaktidb_news` |
| user | `news-media` |
| configured in | `Gdelt/.env`, keys `PRIMARY_POSTGRES_*` |

**The database is `gdelt`, not `shaktidb_news`.** `shaktidb_news` on that same server belongs
to the news-media application — 51 tables, 135 GB, including its own unrelated GDELT copy
(`raw.gdelt_events` / `raw.gdelt_gkg` / `raw.gdelt_mentions`) and a `raw.ingest_log` that
collides by name with this project's. A separate database on the same server was chosen so
every schema keeps its original name — which is why the cutover was four values in `.env` and
not a rewrite of ~150 table references. Pointing this UI at `shaktidb_news` finds no
`filtered_metrics` schema and fails.

Migrated with `Gdelt/migrate_to_shakti.py`: 26 tables / 57 indexes / 121 GB, verified by exact
`count(*)` on both sides. The old `:5434` Postgres was left fully intact as a rollback path —
reverting is the four `PRIMARY_POSTGRES_*` values plus a restart of this app, since
`resolve_dsn()` is read once at startup ([app.py](app.py) `main()`).

Data is refreshed by `Gdelt/run_pipeline.py`, a 30-minute loop (download → `raw.*` → classify →
`filtered_metrics.*`). Its rebuilds are **not** visible to this UI: each stage of
`build_filtered_metrics.py` builds into a `<table>__build` shadow and swaps it in with a rename,
so a query landing mid-refresh waits milliseconds rather than for the whole build. Measured max
reader wait during a live rebuild: 0.05 s.

## What is drawn

| layer | source | meaning |
|---|---|---|
| S2 cells | computed in `s2.py` from each location's lat/lon | the grid; shaded by the mean severity of the events inside, tooltip gives counts |
| dots | one per distinct `(lat, lon)` in `filtered_metrics.event_base` | size = number of matching events (log), colour = severity |
| halo | `filtered_metrics.event_decay.decay_state` | a wider translucent ring when ≥50% of the location's fitted events are still `growing` |

**Colour is absolute, not relative to the current filter.** The severity of an event is the frozen
spec v1.2 per-event harm weight `w(e)` (Goldstein + quad class + casualties, `SEV_EXPR` in
`app.py`), cut at `w < 0.34` green, `0.34 – 0.67` yellow, `w ≥ 0.67` red. Over all mappable events
that is roughly 66 / 21 / 13 %. A consequence worth knowing: filtering to root 14 (PROTEST) paints
the map nearly all amber, because protests really do all sit in that band — the colours compare
across filters, not within one.

## The metrics panel (right side)

Three modes, in narrowing focus. All of them are driven by the same tick boxes and calendar:

| mode | when | shows |
|---|---|---|
| **Selection** | default | KPI row + six graphs for every event matching the ticked codes |
| **Location** | you click a dot | the same graphs narrowed to that coordinate, plus the stored `geo_metrics` row for that geo key |
| **Event** | you click an event row in the left panel | that event's own values and its mention-decay curve with the fitted exponential |

The **timeline selector** (1–4 weeks, 1–3 months) sets the graph window, which always *ends* on
the selected calendar day. The map shows one day; the graphs show the run-up to it, and the
panel subtitle says so ("1 mo to 2026-07-31"). Event mode hides the selector — an event's decay
curve is its own lifetime.

Which metrics are cards and which are graphs, what each graph is for, what can be inferred from
one event, and the five limits worth knowing before quoting any of it:
**[METRICS.md](METRICS.md)**.

Chart colours are not free choices — the two categorical slots, both arms of the
cooperation/conflict ramp and the three severity steps were each run through the dataviz
validator against the panel surface and pass their gates. `static/charts.js` records the
measured numbers; changing a hex means re-validating.

## Which tables this reads

| table | role |
|---|---|
| **`filtered_metrics.event_base`, `geo_dim`, `geo_hour`, `geo_metrics`, `event_decay`** | **everything on the page.** The same five tables `build_metrics.py` produces, built over the reclassified events — so `eventrootcode`/`eventcode` already hold the extended thematic taxonomy (13–20 carried through from CAMEO, 22–39 from `classify_gdelt_events.py`), and codes and measurements sit in one schema at one grain |
| `filtered.filtered_table` | two things that exist only at mention grain: the article URLs/times behind the news panel with the per-event decay curve, and the classifier's audit trail (`matched_signals`, `alt_candidate_root`) |
| `raw.gkg` | one column, one purpose: the article `<PAGE_TITLE>`, which exists in no other table |
| `ref.cameo_event_code` | label fallback for codes the taxonomy JSON does not carry (root 20 and its children) |
| `Gdelt/GDELT_Event_code_Filter/New_json_test_2.json` | the taxonomy's own labels — roots 21–39 exist nowhere else |

**The UI's universe is `filtered_metrics.event_base`** — 3.28 M point-location events. Because the
codes and the numbers come from the same table, every tick-list count adds up to what the map
draws with no cross-schema join at all.

`filtered_table` is **mention-grain** (15 M rows), so the two places that still read it use
`LATERAL … LIMIT 1` or an id lookup, never a plain join — a join would multiply each event by its
mention count. Each event carries exactly one classification (verified: zero events have two).

### Indexes added

`filtered.filtered_table` shipped with no indexes, which made every lookup a 5–10 s sequential
scan. Two were created (with your go-ahead) — the only writes this directory has ever made:

```sql
CREATE INDEX filtered_gid_idx  ON filtered.filtered_table (globaleventid);
CREATE INDEX filtered_code_idx ON filtered.filtered_table
       (alteredeventrootcode, alteredeventcode, globaleventid);
```

Build time 5.6 s and 21.1 s. `filtered_metrics.*` arrived already indexed the same way
`metrics.*` is, so it needed nothing.

## Multi-select codes

Root codes and event codes are both **tick lists**, not single-choice dropdowns. Nothing ticked
means everything. The two are ANDed: tick roots 14 and 18, then codes 141 and 145, and you get
those two codes — the code list only ever offers codes that occur under the ticked roots on the
selected day, so no combination can come back empty. `all` / `none` are above each list.

## The calendar

The map opens on **the most recent day in the data** (currently 2026-07-31, a partial day — the
window ends 09:45 UTC, which is why it has fewer events than a full one). `‹ ›` step a day,
the picker jumps anywhere in the window, and *All dates in window* goes back to the full 90 days.

The day filter is on **`hour_bucket`, derived from DATEADDED — the detection time, never
`event_day`.** GDELT's `Day` column is the date of the event as the article tells it and reaches
back to 2016 in this window (D-014), so a calendar built on it would scatter one day's news
across a decade. Filtering on `hour_bucket` also uses `event_base_hour_idx`, which is why a
single day renders in ~0.3 s against ~5 s for the whole window.

The root/event-code dropdowns and their counts reload with the date, so they only ever offer
codes that have events on the day you are looking at.

## Borders and names

`static/vendor/borders_countries.geojson` (Natural Earth admin-0, 50 m) is always drawn;
`borders_states.geojson` (admin-1, 10 m) fades in from zoom 5. Labels are placed only for
features whose centre is on screen, largest first, and each label claims a rectangle later ones
may not overlap — so they never pile up. Both files are built by `prepare_basemap.py`, which
simplifies the 40 MB Natural Earth admin-1 source down to 3.4 MB (and the server gzips it to
1.0 MB on the wire).

## News panel

Clicking a location rings it on the map, lists its events, and fills the **News** panel at the
bottom of the sidebar with the coverage behind them. Clicking one event row narrows the panel to
that single event.

Headlines come from GKG's `V2EXTRASXML` `<PAGE_TITLE>`, joined to the article URLs in
`raw.mentions` along the one validated path
(`mentions.mentionidentifier = gkg.v2documentidentifier`). Both tables are indexed on the join
keys, so this stays an index lookup over 33 M mentions. `V2EXTRASXML` averages 397 KB/row and is
never selected whole — the title is extracted server-side by `substring(...)`. GDELT lists every
syndicated copy of a wire story separately, so identical titles are collapsed into one entry with
a `+N syndicated` count.

Not every event has an article: coverage only exists where a mention survived into `raw.*`.

**Only point locations are mapped** (`is_point_location`, i.e. ActionGeo types 3/4 — decision
D-009). Types 1/2/5 carry country and state centroids, which would stack thousands of unrelated
events onto one invented coordinate.

**lat/lon is location-grain, not event-grain.** One GDELT featureid is one coordinate, so a dot
is a place with N matching events behind it, not a single event. Click it for the top 40.

## Zoom → S2 level

`LEVEL_FOR_ZOOM` in `app.py` maps Leaflet zoom to S2 level (zoom 2 → level 3 ≈ 1250 km cells,
zoom 9 → level 9 ≈ 20 km, zoom 15 → level 15 ≈ 300 m), which keeps roughly 40–150 cells across
the viewport at every zoom. The current level and cell size are shown bottom-left.

## `s2.py`

A ~150-line stdlib implementation of the part of S2 this needs: sphere → cube face → quadratic
`(s,t)` → 30-bit `(i,j)` → Hilbert cell id, plus cell → corner polygon. Token output was checked
against the reference `s2sphere` package on 3,000 random lat/lon/level triples — 0 mismatches.
`python3 s2.py` reruns the built-in self-check.

## Performance

The heavy query is one `GROUP BY lat, lon` over `filtered_metrics.event_base` joined to `event_decay`.
Measured against the 5.2 M-event window:

| request | time |
|---|---|
| one day, whole world (the default) | ~0.3 s |
| one day, filtered to a code | ~0.1–0.5 s |
| all dates, filtered to a root or code | ~0.8–1.3 s |
| all dates, no filter, whole world | ~5.3 s |
| any repeat within 120 s | cached, ~0 |
| news for one location | ~0.4 s |
| roots / codes tick lists | ~0.4 s |
| graph series, 1 week | ~0.32 s |
| graph series, 1 month, code-filtered | ~0.37 s |
| graph series, 3 months, whole classified set | ~2.8 s (worst case; cached 120 s) |
| one event's decay curve | ~0.1 s (indexed on globaleventid) |

Two things paid for the graph timings above. The series window bounds are resolved in Python and
passed as parameters — inside a `WITH bounds AS (…)` CTE the planner stopped treating them as
constants and a month took 9.8 s. And the per-bucket `count(DISTINCT (lat, lon))` was dropped: it
cost 8.4 s of an 11 s three-month query, five times the rest of it put together, to fill a field
nothing on the page displayed.

A day-scoped request rides `event_base_hour_idx`; *All dates* has no usable index for
`eventrootcode`/`eventcode` and falls back to a sequential scan.
`CREATE INDEX ON filtered_metrics.event_base (eventrootcode, eventcode)` would fix that case too —
deliberately not created here, since this directory does not write to the database.

At most `MAX_POINTS` (4 000) dots are sent to the browser, ranked by severity × count; the cell
layer still accounts for every event behind the ones dropped, and the status line says when dots
were withheld.

## Files

```
app.py                 server: /api/meta /roots /codes /map /events /news /series /location /event
s2.py                  S2 geometry (no dependencies) + self-check
prepare_basemap.py     one-off: Natural Earth -> the two vendored border files
METRICS.md             schema analysis: static vs graphable, what each graph infers, the limits
static/index.html      filters + map + metrics panel
static/app.js          Leaflet wiring, labels, drawing, click-through, news and metrics panels
static/charts.js       hand-drawn SVG charts (validated palette, no chart library)
static/style.css
static/vendor/         leaflet 1.9.4, borders_countries.geojson, borders_states.geojson
```
