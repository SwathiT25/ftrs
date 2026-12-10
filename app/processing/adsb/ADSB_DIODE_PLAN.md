# ADS-B one-way pipeline (Shreya's diode design) in V.2

Source: `shreyapaniyoor/Fotress_SNSF` Dev 67656ec (04/12), merged onto `v2/dev-sync` (clean merge).
Status: LIVE on Chaisvr since 06/12 01:09 IST (05/12 19:39 UTC); results in section 6.

## 1. Why

Today the ADS-B lane runs the whole ingestor in the crawler zone: it fetches from the internet AND holds a database
password AND runs every rule. Shreya's split makes the internet side dumb:

```
 CRAWLER ZONE (internet via gateway)        ONE-WAY MOVE                 PROCESSING ZONE (no internet)          LANDING DB
 diode_collector ── JSON.gz batches ──> spool-out/inbox ──> adsb-diode ──> spool-in/inbox ──> diode_consumer ──> landing_flight
 (fetch only, NO DB credential)               (no network at all, moves files)    (all rules, PoL, alerts)        (flight_tracking_adsb)
```

- The collector can be compromised without exposing the database: it has no credential and no DB route.
- Every DB-dependent step (watchlist/target watch, 7500 hijack watch, scope + commercial filters, anomalies,
  proximity, Pattern of Life, border/zone state, rollups, retention) runs in the consumer, in the processing zone.
- The mover is the place a hardware diode goes later: swap the container for the diode, nothing else changes.

## 2. Pieces

| Piece | Where | Image / command | Mounts | Network | Secrets |
|---|---|---|---|---|---|
| `adsb` lane, feed `diode-collector` | crawler | `fortress/collector-adsb`, `python -m adsb_backend.ingestor.diode_collector` | `fc-adsb-spool-out` rw at `/data/spool` | crawler (gateway, lane adsb) | `adsb-providers.env` only (FR24/OpenSky keys); the feed gets **no `adsb-db.env`** (placeholder `SHAKTI_DB_URL=postgresql:///no-db`, no host, because `ingest_shakti` will not import without one) |
| `spool-init` + `adsb-diode` (mover) | between zones | the lane image (nothing pulled), `processing/adsb/diode_move.sh`; init chowns both spools to 10001 | `adsb-spool-out` rw (deletes what it sent), `adsb-spool-in` rw | **none** (`network_mode: none`) | none |
| `adsb-consumer` | processing | `fortress/collector-adsb`, `python -m adsb_backend.ingestor.diode_consumer` | `adsb-spool-in` rw | `fc-processing` (internal) | `processing/adsb/adsb-consumer.env`: DB URL as `proc_adsb` |
| `proc_adsb` role | landing-pg | member of `adsb_crawl_owner`, CONNECT landing_flight, hba 172.32.0.0/24 only | | | `make_proc_adsb_role.sh` |

Settings: collector `ADSB_DIODE_MODE=spool`, `ADSB_DIODE_SPOOL_DIR=/data/spool`; consumer `ADSB_DIODE_OFFLINE=true`
(local India boundary, no FR24 click-handler / adsb.fi calls), same spool variable. Batches are gzip JSON, written atomically
(`.tmp_` then rename, fsync); the mover copies to `.part_<name>` then renames, so the consumer never sees half a file
(`list_inbox` skips dot-files). The consumer records every batch id in `flight_tracking_adsb.diode_ingest_log`, so a
batch delivered twice is applied once; failed batches go to `failed/` with an `.err.txt`; processed ones are kept
`ADSB_DIODE_PROCESSED_TTL_HOURS` (default 24) then pruned.

## 3. What does not move (and why)

- **Registry sync** (daily FAA/ADS-B, weekly OpenSky) still writes the DB from the crawler zone (`registry-sync-daily`,
  lane role), so the lane CONTAINER still has `adsb-db.env` mounted for that job (the collector feed is not given it). Her collector can spool a registry snapshot (`--registry-snapshot`) that the consumer applies; switching
  the job to that removes the last DB credential from the ADS-B lane. Step 2 (after this one runs clean for a day).
- **On-demand fetches from the app** (aircraft photos, FR24 lookups) stay on the control channel: a strict hardware
  diode has no return path. That is the one narrow way back (typed requests, logged, size-capped).
- **Alert e-mail/SMS** leave from the consumer, which has no internet. In landing mode the kit already points every mail host at the Mailpit
  sink `shadow-mail` (the feed's `SMTP_HOST=relay` is overridden), so on Chaisvr no real alert leaves; the role script joins
  that sink to `fc-processing` and the consumer env names it. On production a mail relay must be joined to `fc-processing` as the alerts' only exit.

## 4. Cut-over (Chaisvr)

1. Merge 67656ec; copy the ingestor files into the lane's vendored copy (`collectors/lanes/adsb/upstream/...`).
2. `make_proc_adsb_role.sh` (role, hba, env file 600).
3. Build the lane image (`fortress/collector-adsb:dev`, previous tag kept as `:pre-diode-0612`).
4. Start `adsb-consumer` + `adsb-diode` first (they wait on an empty inbox), then recreate the `adsb` lane with the new
   feeds: the old in-process ingestor stops, the collector starts.
5. Check: files flow (`spool-out` empty-ish, `diode_ingest_log` grows), `tactical_flights` fresh (< 15 s), the ADS-B page
   shows a normal flight count, no `failed/` batches, consumer log clean.

Rollback: `docker tag fortress/collector-adsb:pre-diode-0612 fortress/collector-adsb:dev`, recreate `adsb`, stop
`adsb-consumer` + `adsb-diode`. The old feed is unchanged code (`ingest_shakti.py` with `ADSB_DIODE_MODE=legacy`).

## 5. Risks

- Her default `ADSB_DIODE_MODE=spool` changes `ingest_shakti.py` for anyone who runs it without setting the mode: our
  feeds set the mode explicitly; the rollback feed says `legacy`.
- Latency: collector poll 5 s + mover 1 s + consumer poll 1 s; measured in section 6.
- Spool growth if the consumer stops: the mover keeps moving, `spool-in` grows (~small gz per poll); alarm = inbox count.

## 6. Result

Offline (laptop, 06/12):
- Shreya's tests `tests/test_diode_pipeline.py`: 3 passed.
- `feeds.yaml` loads; the kit's landing/shadow guard passes the collector (no DB host, no mail host, only the providers
  secret) and still gives the registry job its secret.
- The collector's fetch functions (`fetch_adsb_sources`, `fetch_fr24_worldwide`, `fetch_opensky_api`, `_emg_fetch_fi`)
  call nothing that opens a DB connection (call graph checked).
- Mover: a finished batch moved, a `.tmp_` file left alone. `adsb-diode.yml` passes `docker compose config`.

On Chaisvr (cut-over 05/12 19:39 UTC; lane image = layer over `pre-diode-0612` with the 4 ingestor files + feeds.yaml):
- Files flow: spool-out and spool-in inboxes empty between polls, every batch in `processed/`, none in `failed/`;
  `diode_ingest_log` grows one row per batch.
- Live table: 639-644 aircraft (baseline 640). Newest update 20-35 s old (baseline ~10 s): the collector fetches ADS-B
  every 30 s and FR24 on its own cadence, where the old ingestor polled every 5 s. Tunable later in the collector.
- History: FR24 2,402 rows / 259 aircraft in the first 6.5 min vs 2,469 / 282 in the 10 min before (higher rate).
  OpenSky 0 after: the restart hit OpenSky's 429 and it backs off until 00:02 UTC (same code path as before; not the design).
- Fix during cut-over: `proc_adsb` first had `SET role adsb_crawl_owner`; the group has no sequence grants, so history and
  area-visit inserts failed ("permission denied for sequence"). The role now acts as itself, like `collector_adsb`.
- Seen before the switch too (same code): "rules_config not loaded; using built-in severities"; on the consumer
  "platform user lookup failed: No module named 'app'" (alert_config tries the web app's user list; the lane never had it).
- The lane's collector holds no DB secret; the consumer has no route out (fc-processing is internal).

Tuning (06/12 03:09 IST, image `:dev`, rollback tag `:pre-tune-0612`):
- The collector slept a full 5 s tick AFTER fetching ADS-B and FR24 one after the other, so the nominal 15 s FR24 cycle
  took 22-25 s. Now: fixed 5 s tick (sleeps only the rest of it), ADS-B and FR24 fetched side by side, cadence from env
  (`ADSB_DIODE_TICK_SEC` 5, `ADSB_DIODE_ADSB_EVERY` 6 = 30 s, `ADSB_DIODE_FR24_EVERY` 3 = 15 s). Request rate to the
  providers unchanged from the nominal one.
- Measured: one batch every ~16 s (was 22-25 s); live table 679-680 aircraft; newest update 15-30 s old (was 20-35 s).
- What remains is real work, the same as in the old ingestor: FR24 sweep ~5 s (14.7k flights) + consumer rules/persist
  ~9 s per batch. The old "~10 s" figure came from the old ingestor rewriting the same cached positions every 5 s.
  Faster still = FR24 every 2 ticks (10 s, +50% FR24 requests) or a lighter consumer pass; not done without an OK.
