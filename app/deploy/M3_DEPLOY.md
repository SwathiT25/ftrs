# M3 deployment - Fortress V.2 (this PR into `dev-crawler`)

For the person deploying on M3. Read this page first, then `deploy/README.md` (the full steps).

## What you get

| Item | Where | Secret? |
|---|---|---|
| Code | this repo, branch `dev-crawler` after the PR is merged | no |
| Settings: **85 files in one file** | `fortress-m3.env.enc` (AES-256, openssl pbkdf2), sent privately | **yes** |
| Passphrase for it | sent separately, through a different channel than the file | **yes** |
| Names only, no values | `deploy/fortress.env.example` (in the repo) | no |
| Redacted copy, for review | `fortress-m3.env.shared` (every secret is `__SECRET__`) | no |

Decrypt (do not print it):

```bash
umask 077
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in fortress-m3.env.enc -out fortress.env -pass file:<passphrase file>
sed -i "s|^FORTRESS_ROOT=.*|FORTRESS_ROOT=/srv/fortress-v2|; s|^HOST_IP=.*|HOST_IP=<M3 LAN IP>|" fortress.env
python3 deploy/env_split.py --in fortress.env --dry-run      # lists 85 files
python3 deploy/env_split.py --in fortress.env                # writes them, mode 600
```

## M3 settings (already in the file; check them after `env_split`)

Check by name only. Never print the values.

| File | Key | M3 value | Why |
|---|---|---|---|
| `teamrepo/.env` | `WRITE_MODE` | `landing` | the crawlers write to the landing DB (not shadow) |
| `teamrepo/.env` | `FR24_RECOVERY_ENABLED` | `true` | turns on ADS-B **"FR24 flight recovery"**. It spends paid FR24 credits, and the credit pool is shared with production. Only M3 sets it to `true`; Chaisvr and test servers stay `false` |
| `collectors/deploy/secrets-landing/adsb-providers.env` | `FR24_API_TOKEN` | set | used by the recovery. `OPENSKY_CLIENT_ID` / `OPENSKY_CLIENT_SECRET` are empty, which is fine |
| `processing/secrets/processing.env` | `SENTIMENT_SERVICE_URL`, `LID_SERVICE_URL`, `NER_SERVICE_URL`, `NER_API_KEY`, `GEMMA_URL`, `GEMMA_MODEL` | all set | the processing jobs (sentiment, language ID, NER, topic labels) |
| `backend/.env` | `PHOTO_LOOKUP_ENABLED`, `PHOTO_CONTACT_EMAIL`, `PHOTO_EXTERNAL_SENSITIVE` | set | ADS-B aircraft photos through the control relay |
| `backend/.env` | `LLM_API_KEY` | empty | the LLM endpoint needs no key today |

Check the FR24 switch the way the stack will read it:

```bash
docker compose -p fc-control --env-file .env -f collectors/deploy/server/control-relay.yml config | grep -E 'FR24_RECOVERY_ENABLED|WRITE_MODE'
#   FR24_RECOVERY_ENABLED: "true"
#   WRITE_MODE: landing
```

`deploy/stack.sh` passes the root `.env` to the control relay itself. Compose would otherwise look for `.env` in
`collectors/deploy/server/` and silently use `false`.

## Order

Follow `deploy/README.md`, "Steps". In short:
1. `bash deploy/images.sh load` (or `build`, see below), then `bash fortress.sh processing images`
2. `bash deploy/stack.sh up net landing`
3. `bash deploy/move_data.sh dbrestore`, then `infra/db/social_analytics_grants.sql` on `landing_social`
4. `bash deploy/stack.sh up` (now also starts GeoInt and the imagery forwarder: parts `geoint`, `forward`)
5. `bash deploy/stack.sh up factcheck scheduler` (by name only: the Fake News engine, and the processing scheduler that
   runs social analytics every 5 min; run the scheduler on ONE server only)
6. `bash deploy/stack.sh verify`

`move_data.sh folders` now also copies `geoint` (GeoInt code) and `geoint-local` (its settings and DuckDB data; stop
GeoInt on the old server first, `bash deploy/stack.sh down geoint`, so the DuckDB copy is consistent).

- **Run only one copy of the crawlers.** Stop the Chaisvr stack before `stack.sh up crawlers` on M3 (sessions get
  logged out, and the paid APIs are charged twice).
- **Images from source:** `bash deploy/images.sh build`. The social-live image takes `sitecustomize.py` from a named
  build context (`--build-context site=...`, needs BuildKit) and sends only `requirements*.txt` as its context
  (`collectors/deploy/server/social-live/Dockerfile.dockerignore`). Without that ignore file the build tried to copy
  33 GB.
- **ADS-B rules** are written into the database by the backend at its first start (23 core rules). Nothing to do by hand.
- **Processing feeds** (`processing/feeds.yaml`) are off: `trusted-pubmeta`, `translate-news`, `social-topics`,
  `index-social-satp` and `gtm`. Each one waits for a DBA grant or a team OK, listed in `deploy/RUNBOOK_UNIFIED.md`.
  Every other feed is on.

## Added on 09/12 (after the first pack)

These were found while checking Chaisvr page by page against production. All are in this PR and in the env pack.

| Area | What changed | What Swathi does on M3 |
|---|---|---|
| Report Generator (Summarizer) | It used a dead OpenSearch default (`.48`). `backend/.env` now carries `SUMMARIZER_OPENSEARCH_URL`, `_USER`, `_PASSWORD`, `_INDEX`. Also a `connect_timeout` TypeError fix in `summarizer_service.py` | nothing: the keys are in the pack; the image is built from this PR |
| Social analytics (Trending, Sentiment, Viral, Spread, Entity Tracking) | Nothing ran `processing/social_analytics`, so its 17 tables did not exist and the pages showed 0. Image `fortress/social-analytics:dev` (`fortress.sh processing images`), `pandas` added, posts read per platform in bounded batches (a single transaction was killed after 5 min) | 1. run `infra/db/social_analytics_grants.sql` on the **landing social DB we create** (not production) as its owner; 2. `bash fortress.sh processing images`; 3. `bash fortress.sh processing up` (the scheduler runs it every 5 min); 4. optional first catch-up: `SOCIAL_ANALYTICS_POST_LIMIT=2000 SOCIAL_ANALYTICS_SINCE_DAYS=30 bash processing/jobs/social_analytics.sh --stage posts` until it reports 0 new posts |
| `processing.env` | `processing/tools/make_processing_env.py` used to overwrite the file and drop the 6 team keys (sentiment, LID, NER, Gemma). It now keeps keys it does not generate | nothing |
| Night Light | V.2 reads **only** production's NAS folder `Common_Team/Night_Light_data` (Trisha, 09/12). New service `nightlink` in `nightlight.nas.yml` links its processed nights, PNGs and `manifest.csv` into the app every 10 min (read-only NAS, no network). The old `Geoint_Night_Light` links are removed | nothing; it starts with the Night Light stack |
| GeoInt pictures | The catalogue points at `/mnt/fortress-live-images/zoom_15/...`. `apps/geoint/fc-v2.yml` now mounts NAS `Common_Team/GeoInt/locations` there, read-only (Kavin, 09/12). 829/829 catalogue files found on Chaisvr | nothing |

## Production data that V.2 does not have (decide before go-live)

V.2 runs on **new databases we created**. It never reads production's. So everything below starts empty or from
03/12/2026, and users will see it. Counted on Chaisvr on 09/12:

| What | Production | V.2 now | Where it lives |
|---|---|---|---|
| Accounts, roles, module permissions | all analysts | 2 accounts, 0 permission rows | `app_users`, `user_module_permissions`, `global_module_settings` (news DB) |
| S2 alert rules (old + v4.1), priority sources | users' rules | 0 | `alerts.rules`, `alerts_v41.rules`, `user_source_priority` |
| Report Generator alert sessions (News, Social) | users' sessions | 0 | `alert_sessions` (+ runs), `sm_alert_sessions` |
| ADS-B watchlist, user areas/geofences, zone rules, personal rule versions, custom rules, alert recipients and preferences | users' setup | 0 | `adsb_watchlist`, `user_areas`, `user_zone_alert_rules`, `user_rule_overrides`, `custom_rules`, `alert_recipients`, `user_alert_preferences`, `alert_subscriptions` (flight DB) |
| Chat history (News, Social, unified, ADS-B) | months | test rows only | `news_*`, `social_*`, `unified_chat_*`, `chat_sessions` |
| Feedback, article validations | rows | 0 | `app_feedback`, `feedback_items`, `article_validation` |
| Flight history, GDELT events | months/years | from 03/12/2026 | flight DB, news DB |
| Social Monitoring keyword/channel files | edited in the UI | the checked-in copies | `backend/social_media/` (JSON on disk) |
| Night Light nights | 43 | 28 (the 15 oldest are only on production's local disk) | NAS `Night_Light_data` |

So "sign in with your usual Fortress account" is **not** true on M3 until accounts are copied. Two ways, both need
the team's decision and a DBA (we do not touch production):
1. **Copy at cutover:** the DBA exports the tables above from production and loads them into the M3 databases once,
   just before the switch (accounts first, then the rest). Password hashes copy as they are.
2. **Start clean:** users are created again in User Management; their alerts, areas and watchlists are set up again.

History depth (flights, GDELT) only grows from 03/12; a backfill from production is a separate DBA job.

## Check after start

- `bash deploy/stack.sh verify`: isolation PASS, every landing DB growing (once the crawlers run).
- App `http://<M3>:8301` and Night Light `http://<M3>:8199`: open every page.
- ADS-B: open an aircraft and use "FR24 flight recovery". It should answer. A 503 that says "gated off" means
  `FR24_RECOVERY_ENABLED` did not reach the relay (check `docker logs fc-control-relay-adsb-1`).

## Known, not blockers

- The unified chat can take over 5 minutes (shared Gemma endpoint under load).
- These social sources are down for reasons outside the code:
  - Instagram, Pinterest, BaiduImage and the old Twitter use proxies that point at `127.0.0.1:1080`, which is dead;
  - Reddit (www) is blocked;
  - the Matrix token has expired;
  - Tieba needs a captcha.
- GeoInt: OSM run status (`/internal/v1/ingest/osm-status`) returns 500, because GeoInt's main backend keeps a
  permanent write lock on `geoint_master.duckdb` and the OSM backend writes its alerts into that same file. This is
  in GeoInt's code (reported to Kavin), not the deploy. OSM pictures are still delivered; their run status stays pending.
- Crawler Night Light delivery: `INGEST_NIGHTLIGHT_DELIVERY_BASE_URL` is not set in
  `collectors/deploy/secrets-landing/imagery-delivery.env`, so Night Light pictures stay in the crawler's DuckDB
  and are not pushed to GeoInt. To be set once the imagery relay's Night Light route is confirmed. Do not point the
  crawler straight at GeoInt's ports (Kavin's list): that crosses the crawler/app zone wall; the relay and forwarder
  already send each kind to its GeoInt owner (8765 / 8767 / 8766).
- Night Light daily check: `nas_copy` FAILS for 08/12 because production copied that night into
  `Geoint_Night_Light`, not `Night_Light_data/nights`. That is production's job, not ours.

## Rules

- Never connect to the production databases (10.10.180.241:13355/13366, 10.10.116.215:13388).
- Never print, paste or commit a secret.
- `NER_API_KEY` was shared in chat once. Ask the NER service owner to rotate it before go-live.

Rollback: `bash deploy/stack.sh down` on M3, then `bash deploy/stack.sh up` on Chaisvr (everything is still there).
