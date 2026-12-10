# ADS-B ingestor: FR24 hex fix, steps for the DB server

**Where:** the server that runs the ADS-B ingestor next to `shaktidb_flight` (10.10.180.241:13388).
The ingestor does **not** run on IS4T-X6-G, so a fix committed in this repo does nothing until it is
deployed there.

## Why

`scrapers/fr24_scraper.py` stored FR24's own flight id (the feed's dict key, e.g. `420AE555`) as the
aircraft `hex`. It never read `f[0]`, which holds the aircraft's real 24-bit ICAO address.

The effects:
- Every FR24 flight became a new "aircraft".
- About 72 % of recent history rows had 8-character ids.
- An aircraft seen by both feeds was counted twice.
- Pattern of Life could never build history for those aircraft.

The fix reads `f[0]` when it is a valid 6-character address. FR24's id moves to `fr24_id`
(`ingest_shakti.py` now passes it through).

The same files also carry the **rule-severity fix**:
- Every anomaly's severity now comes from `rules_config`, the Rule Builder's table. Before, it was
  hardcoded "critical".
- The ingestor reloads that table every 60 s.
- Emergency squawks 7500/7600/7700 are checked for every non-Indian aircraft, before the
  location/route exclusion. None have been recorded since 30/09/2026.

## Files that must travel together

`rules.py` imports `india_geo.py`, which reads `geo/india_official_states.json` (India's official
outline, used for the "over India" exclusion and India-entry checks). `nationality.py` and
`pol_engine.py` use it too.

**Copy all of these together:** `rules.py`, `india_geo.py`, `geo/india_official_states.json`,
`nationality.py` and `pol_engine.py`, all in the `adsb_backend` directory above the ingestor.

If `rules.py` is copied without them, its import fails and the ingestor silently runs with
`rules = None`, so no rule-based alerts are raised. After the restart, check:

```bash
grep -i "rules\|india_geo\|ImportError" ingestor.log | tail
```

## 0. Check the server's version first, before copying anything

**The server does not run this repo's code.**
- In this repo, `rules.py` and `ingest_shakti.py` both end their `should_exclude_flight_from_rules`
  in an unconditional `return True`. With that code, MIL-003 ("military moving within its own
  country") can never fire.
- On the live DB it fires about 91 times a day, and with severity `critical`, while `rules_config`
  says `high`.

**So copying the repo's `rules.py` / `ingest_shakti.py` over the server's would change which
alerts fire.** Compare them first and send the output back:

```bash
cd "$(readlink /proc/$(pgrep -f ingest_shakti.py)/cwd)"
git -C .. status --short 2>/dev/null; git -C .. log -1 --format='%h %ad %s' 2>/dev/null
md5sum ../rules.py ingest_shakti.py scrapers/fr24_scraper.py
grep -n "^    return True$\|^    return False$" ../rules.py ingest_shakti.py | tail -4
```

- **If the server's files match the repo** (same md5 as the repo at commit `7078b02` or later),
  deploy all three as in the steps below.
- **If they differ:** deploy **only `scrapers/fr24_scraper.py`**, plus the one `fr24_id` line in
  `ingest_shakti.py` (step 3). Do not replace the server's `rules.py`/`ingest_shakti.py` until the
  two versions have been merged on IS4T-X6-G. Copy both server files back for that merge, for
  example `scp server:…/rules.py /tmp/rules.server.py`.

## Steps

```bash
# 1. Find the running ingestor; save its environment. The start script does not recreate
#    the FR24/OpenSky credentials.
PID=$(pgrep -f ingest_shakti.py); echo "$PID"
DIR=$(readlink /proc/$PID/cwd); echo "$DIR"
tr '\0' '\n' < /proc/$PID/environ \
  | grep -E 'SHAKTI|FR24|OPENSKY|TRAJECTORY|ZONE_|DB_URL' > ~/ingestor.env
chmod 600 ~/ingestor.env          # contains secrets

# 2. Back up
cd "$DIR"
cp scrapers/fr24_scraper.py scrapers/fr24_scraper.py.bak-20261009
cp ingest_shakti.py        ingest_shakti.py.bak-20261009

# 3. Update. Either:
#    - git pull on the Dev branch, if $DIR is a checkout of this repo; or
#    - copy backend/adsb_backend/ingestor/scrapers/fr24_scraper.py and
#      backend/adsb_backend/ingestor/ingest_shakti.py over from the repo.
#    If the server's ingest_shakti.py differs from the repo's, copy only fr24_scraper.py and add
#    one line to the FR24 ac_dict in fetch_fr24_worldwide():  "fr24_id": f.get("fr24_id"),
diff ingest_shakti.py.bak-20261009 ingest_shakti.py      # should show only that line

# 4. Restart with the saved environment
bash stop_ingestor.sh
set -a; . ~/ingestor.env; set +a
bash start_ingestor.sh
tail -f ingestor.log      # wait for "FR24 data-cloud sweep complete: N live flights fetched"
```

## Verify (read-only, about 5 min after the restart)

```sql
SELECT length(hex) AS len, count(*) AS rows, count(fr24_id) AS with_fr24_id
FROM flight_tracking_adsb.tactical_flight_history
WHERE timestamp > now() - interval '5 minutes' AND last_seen_source = 'FR24'
GROUP BY 1;
```

- **Expected:** almost all FR24 rows have `len = 6`, with `fr24_id` filled in.
- **Before the fix:** every FR24 row had `len = 8` and `fr24_id` NULL.
- **Also check:** the "N live flights" count in the log should be about the same as before the
  restart.

## Rollback

```bash
bash stop_ingestor.sh
cp scrapers/fr24_scraper.py.bak-20261009 scrapers/fr24_scraper.py
cp ingest_shakti.py.bak-20261009        ingest_shakti.py
set -a; . ~/ingestor.env; set +a; bash start_ingestor.sh
```

## After deploying

1. **Tell the IS4T-X6-G side the time of the restart.** The history backfill
   (`backend/adsb_backend/scripts/backfill_fr24_hex.py`: 8-character id → real hex, by registration,
   with the old id kept in `fr24_id`) is then re-run for the days between 09/10/2026 and the
   restart. It can run from any host that reaches the DB:
   `ADSB_DATABASE_URL=… python backfill_fr24_hex.py --start 2026-10-09 --end <restart day + 1>`.
2. **Rotate the database password, as a separate change.** `start_ingestor.sh` has the `adsb_admin`
   password committed as a default value.
   - Set `SHAKTI_DB_URL` / `SHAKTI_DB_PASSWORD` in the environment instead.
   - Then rotate the password.
   - Rotating breaks `ADSB_DATABASE_URL` in the platform backend on IS4T-X6-G until it is updated
     there too, so coordinate the two.
