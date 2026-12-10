# Fortress night-light database in JPSS NightLight: what was done

Source (read only, never edited): `Fotress_SICD/` (Fortress / GeoInt night-light module). Target: `src/jpss_live/fotress_store/` in this project.
Date: 2026-11-28.

## 1. What was already there

A first port existed before this work: the NASA downloader, the Fortress naming convention, and one table, `nightlight_nights` (which radiance file each night has). It is off unless
`JPSS_STORE=fotress` is set. This work builds on it and leaves it as it was.

## 2. What was added

### Database (simple, one file)

The same DuckDB file as before, `data/nightlight.duckdb` (`$JPSS_NIGHTLIGHT_DB` overrides it). New tables, created on first use with `IF NOT EXISTS`, so existing data is untouched:

| Table | What it holds |
|---|---|
| `nightlight_nights` | (existing) one row per night and satellite: radiance file, cells seen, bounds |
| `nightlight_place_stats` | a place's numbers on a night: mean, median, p90, peak, sum, Low / Average / High cell counts, cells seen of cells in the place |
| `monitoring_nightlight_regions` | the places (a circle, a square BBOX, a point or a polygon) and whether each one is watched |
| `monitoring_nightlight_settings` | thresholds (key / value) |
| `monitoring_nightlight_runs` | one row per night judged: places checked, alerts raised, quiet or not, errors |
| `monitoring_nightlight_events` | what was found: outage or surge, threat level, numbers, a sentence |
| `monitoring_nightlight_feedback` | a reviewer's confirm / reject per event, with a reason |

Table and column names are the same as in Fortress, so data and queries move between the two. Two columns are new on events (`level`, `message`): Fortress computes them when it reads.

**Kept simple on purpose (not ported):** region groups and their members, per-user region access, manual trends, reference layers, stored calibrations. They serve many users and reporting; this
project is one team. A calibration is a recommendation computed from the labels, not a stored record.

### Features taken from Fortress

1. **Watched places.** Draw or define a place once; it is measured on every night, with a windowed read of the GeoTIFF (the whole 21600 x 37200 grid is never loaded).
2. **"Seen %", so cloud is a gap, not darkness.** A place is trusted on a night only if enough of it carried usable light (default 50%).
3. **Judged against the place's own normal.** The night's mean against the median of its earlier observed nights (default 14 days, at least 3). Outage at -40% or worse, surge at +100% or more.
   No normal yet means no verdict, so there is no alert storm in the first days. A normal dimmer than 1 nW is too dim for a percentage to mean anything.
4. **Idempotent runs.** One run per night and file version, one event per place, night and rule. Running a night twice raises nothing twice (`force` repeats it).
5. **History is quiet.** A night older than 3 days (a back-fill) stores its numbers and events but raises no alert.
6. **Five threat levels** (INFO, AVERAGE, HIGH, FLOOD, BLACKOUT), raised by size of change and by a streak of consecutive nights.
7. **Reviewer feedback and accuracy.** Confirm or reject each event with a reason; the accuracy report gives precision and the false-alarm rate by rule and level and the rejection reasons.
8. **Threshold recommendation.** Once 6 events are labelled, the thresholds that would have kept the confirmed events and dropped the rejected ones are recommended (a replay shows the before / after).

### Code

| File | Role |
|---|---|
| `fotress_store/db.py` | the tables above (edited: DDL only) |
| `fotress_store/watch_rules.py` | pure rules: settings, normal, verdicts, levels, accuracy, calibration |
| `fotress_store/watch_store.py` | plain SQL reads and writes |
| `fotress_store/watch_engine.py` | measure a place, judge a night, run all watched places, series, accuracy |
| `fotress_store/watch_api.py` | the HTTP routes |
| `api.py` | one block mounting the router (additive; skipped with a log line if `duckdb` is missing) |
| `tests/test_fotress_watch.py` | 17 tests |

### HTTP routes (all new, under `/api/v1/watch`)

`GET /status` · `GET|PUT /settings` · `GET|POST /places` · `PUT|DELETE /places/{id}` · `GET /places/{id}/series` · `POST /run` (`{date}` for one night, `{}` for every recent night not judged
yet) · `GET /events` · `POST /events/{event_id}/feedback` · `GET /accuracy`.

```bash
curl -X POST localhost:8099/api/v1/watch/places -H 'content-type: application/json' \
  -d '{"name":"Bengaluru","kind":"bbox","lat":12.97,"lon":77.59,"radius_km":20,"watched":true}'
curl -X POST localhost:8099/api/v1/watch/run -H 'content-type: application/json' -d '{}'
curl localhost:8099/api/v1/watch/events
```

## 3. How it was checked

* 17 new tests pass (schema, settings, no verdict without history or on a cloudy night, an outage found once, a repeat changing nothing, quiet back-fill, streak escalation, feedback,
  calibration, place shapes, delete keeps history, every HTTP route). They use synthetic rasters and a temporary database.
* The real `api.py` imports, serves `/` and the existing endpoints, and answers `/api/v1/watch/status`.
* A run over the real `outputs/nightly` (31 nights, 20 km box around Bengaluru, throwaway database) took 6.7 s and matched an independent read of the raster.
* The rest of the test suite: 62 pass. 6 fail and 2 files cannot be collected (`polars` is not installed in this Python). **The same 6 fail with the new routes switched off**, so they are not caused by this work.
* The live `data/nightlight.duckdb` was not touched by any test or check, and the running service was not restarted.

## 4. Things to know before relying on it

* **The default "seen 50%" will reject most nights.** On this project's quality-screened data a 20 km box was only 4 to 38% seen even on its best nights, and 0% on the latest ones
  (cloud / moon). Lower `min_observed_percent` (for example 25) for city-sized places, or use larger places, then let the feedback tune it.
* The tables appear in the live database the next time the service starts or the schema is opened; the service must be restarted to mount the new routes.
* Nothing is sent anywhere: events are stored and served; the System Alerts bell in the ui is still a placeholder.

## 5. Not done yet (suggested next)

1. A ui panel: Places list on the map, the outage / surge events in the System Alerts popover, confirm / reject buttons, the accuracy card.
2. Call `POST /run` after the daily download chain (`fotress_store/chain.py`) so new nights are judged automatically.
3. E-mail or webhook for a night's events (Fortress sends one e-mail per night).
4. Fortress's run ledger for downloads (`runs`, `delivered_units`, `dead_letters`) if download retries need an audit trail.
5. Region groups and per-user access, only if more than one team will use this.
