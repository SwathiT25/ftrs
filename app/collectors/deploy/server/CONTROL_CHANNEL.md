# Control channel: how the offline app asks the crawler zone for something

The app side has no route out and never connects into the crawler zone. The only thing both sides reach is the
landing database (landing-pg). So every "do something" from the app is a **row**, and a worker in the crawler zone does it.

```
 APP ZONE (no internet)                     LANDING DB (landing-pg)                    CRAWLER ZONE (internet via gateway)
 backend --app_controller--> INSERT control.requests  <--claim / finish-- relay/worker --HTTP--> crawler API / the internet
          (links:5432)       SELECT the answer back      (lane account)    (crawler net)
```

- **Who can do what (DB rights, control.sql):** `app_controller` may INSERT requests/targets and SELECT them, and may only
  *cancel* a queued request (trigger). It cannot read any crawl table. The lane account claims and finishes requests of its
  own lane only (one landing DB per lane, CHECK `lane = ...`). Payload <= 16 kB, answer <= 1 MB, deadline (`not_after`).
- **What is allowed:** a request kind exists only in code (`fortress_collect/control.py` `REQUEST_KINDS`); each has a
  validator. Anything else is finished as `refused` with the reason. Adding a kind is a code review, not a row.
- **Speed:** INSERT fires `NOTIFY control_requests`; the relay wakes at once (else polls every 2 s). Measured 05/12:
  ~0.15 s per call (0.6 s for the first, which logs in).
- **Housekeeping:** answers of relayed reads are pruned after 6 h (`control.prune_requests`, SECURITY DEFINER; the lane
  cannot DELETE otherwise). Expired queued requests are refused, never dropped silently.
- **Network:** pg_hba lets `app_controller` in only from the app network (172.25.0.0/16, via links) and the lane roles only
  from the crawler network (172.30.0.0/24). Nothing new is opened between the zones.

## 1. News Monitoring -> KeywordScout (trusted sites): LIVE on Chaisvr since 05/12

- App: `TS_CONTROL_DSN` (backend/.env, made by `make_control_dsns.py`) switches
  `newsmon_backend/trusted_source_client._request` to `control_transport.call` - same answers and errors as the HTTP path, so
  no page changed. `TS_SITES_STORE=api` makes the Sources tab use KeywordScout's own list (our KeywordScout, a copy of the
  live one, reads its own list, not `raw.trusted_source_sites`).
- Crawler side: `fc-control-relay-1` (`control-relay.yml`, 172.30.0.26, no proxy, read-only FS, 256 MB) runs
  `fortress_collect.control_relay` with its OWN KeywordScout account (`secrets-landing/control-relay.env`); the app holds no
  KeywordScout credential.
- Allowed (`KS_API_ROUTES`): GET stats/pipelines/sources/keywords + openapi; POST/PUT/PATCH/DELETE of one source or keyword;
  POST collect/search (starting a crawl). Refused: auth, users, bulk, anything else.
- Verified 05/12: 269 sources, 57 keywords, overview, pipelines through the relay; `/api/auth/me` refused.
- Writes (add/edit/delete a site or keyword) use the same path but were not exercised on Chaisvr (they would change the
  copy's crawl list); covered by tests (`collectors/kit/tests/test_control.py`, `backend/tests/test_newsmon_control_transport.py`).
- Not covered yet: News Monitoring's log-folder views (SATP_LOG_DIR / GDELT_LOG_DIR) - those folders are in the crawler zone.

## 2. Social Monitoring targets: decided 05/12 - direct writes while there is one landing DB

Team Dev already has `socialmon_backend/services/monitor_targets_service.py`: 10 platforms' settings pages read and write
`public.monitor_targets` (the table the social crawler reads) directly. With one shared landing DB (the lead's call,
05/12) that is the simplest correct path, so the app does not add a second one. **Done 05/12:** the 10 platforms that
still wrote JSON files on the app disk (facebook, instagram, linkedin, reddit, snapchat, telegram, truecaller, twitter
profiles, whatsapp, youtube) now write `monitor_targets` too (Pazil's tested services from Social-Media-Centralization;
truecaller written here as `phone_number` rows, the way the scraper's `load_db_targets` reads them). All 22 platforms'
settings pages now reach the crawler. Verified on Chaisvr: every list reads through the app (e.g. facebook 178 keywords /
150 profiles, twitter 322 accounts).
Ready for later: the relay's `social` lane copies `control.targets` -> `monitor_targets` (switch on/off, add in group
"app", never delete). It is in `control-relay.yml` under profile `split-db` and is used only if the app gets its own DB
or the zones are split; then `monitor_targets_service` writes `control.targets` instead (`CONTROL_SOCIAL_DSN`).
Hardening done 05/12 (`app_service_social_grants.sql`): `app_service` was a member of `social_crawl_owner` (it could
alter or drop any crawler table). Now: full rights on its own tables (users, chat history, sm_*), SELECT on crawler
tables, writes only `monitor_targets` + 5 app bookkeeping tables (alert_emails, sent_pipeline_alerts, translation_logs,
scraper_runs, weibo_pipeline_runs). Checked: DELETE/ALTER on a crawler table refused. Rollback: `GRANT social_crawl_owner
TO app_service`. (It is still a member of `adsb_crawl_owner`: the ADS-B app writes the flight DB by design.)

## 3. ADS-B aircraft photos (LIVE on Chaisvr since 05/12) and FR24 flight recovery (relayed, gated)

- App: with `ADSB_CONTROL_DSN` set, `aircraft_photos.PhotoService` keeps its cache, budgets and privacy rules but does not
  call the internet: a cache miss queues `aircraft_photo {what: airframe|type, key, ...}` and answers "none" at once (the
  map never waits, nothing cached); the next look takes the relay's answer and caches it.
- Crawler side: `fc-control-relay-adsb-1` (172.30.0.27, lane adsb in the gateway) runs the SAME photo code from the ADS-B
  lane image, one worker (budgets are per process).
- Verified: request -> relay -> Wikimedia in 0.5 s. **Blocked on a contact address:** Wikimedia (and Planespotters) refuse
  clients whose User-Agent has no contact (HTTP 403 "respect our robot policy"). Set `PHOTO_CONTACT_EMAIL` to a TEAM address
  (not a person's) on the relay; production has the same gap.
- FR24 flight recovery (paid credits) IS relayed: requests `fr24_search` / `fr24_tracks` go to the same relay
  (`collectors/kit/fortress_collect/control_relay.py`), which calls the FR24 API with `FR24_API_TOKEN` from
  `secrets-landing/adsb-providers.env`. It is **gated**: it answers 503 "gated off" unless `FR24_RECOVERY_ENABLED=true`
  and `WRITE_MODE` is not `shadow` (both from the root `.env`; `deploy/stack.sh` passes that file to compose). Chaisvr:
  off. M3: on (`deploy/M3_DEPLOY.md`). The FR24 key is shared with production, and so is the credit pool: only one server
  may have it on. Each call is logged in `flight_tracking_adsb.fr24_recovery_audit_log`.
- Registry "sync now" (admin): becomes a request to the lane's scheduled sync. Not built.

## Diode note

Shreya's ADS-B design (fork `shreyapaniyoor/Fotress_SNSF` Dev 67656ec, not in team Dev): `diode_collector` only fetches
and writes JSON batch files (no database credential at all), the files move one way, `diode_consumer` on the offline side
runs every DB-dependent step (watchlist, 7500, filters, anomalies, PoL, rollups) and writes the DB. That is the same
one-way flow as here (collect -> landing -> processing -> DB -> app) with a FILE spool as the landing point, and it is
stricter on the collector (no DB password to steal). It works with a hardware diode; this control channel does not:
requests travel app -> crawler. With a strict diode, requests must cross by a separate audited path (an operator-approved
file), and on-demand features (photos, FR24 lookups, "crawl this site now", target edits) become "next scheduled run".
Proposal: take her collector/consumer split as the ADS-B data path (spool folder in the crawler zone, consumer in the
processing zone writing landing_flight) and keep this channel as the one narrow, typed, logged return path.
