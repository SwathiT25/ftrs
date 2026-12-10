# Satellite Imagery (GeoInt) in V.2: our own instance

The Satellite page frames GeoInt. V.2 runs its **own** GeoInt instead of framing the production one on 192.168.200.26
(that one allows only `http://192.168.200.26:8301` to frame it, and its ingest is production).

| What | Where |
|---|---|
| GeoInt code | Kavin's repo `Kavin-kavi/Fotress_SICD`, branch `kavin/dev-sync-20261203`, commit `6f1f606`, copied unchanged to `~/fortress-v2/geoint` (+ `patches/`) |
| Our files | this folder: `fc-v2.yml` (overlay), `gi.sh` (compose wrapper), `make_geoint_env.sh`, `restore_data_only.py`, `sso_smoke.py`, `patches/` |
| Settings | `~/fortress-v2/geoint-local/geoint.env` (mode 600, never committed) |
| Data | `~/fortress-v2/geoint-local/data/` (DuckDB `db/geoint_master.duckdb`, logs, caches) |
| Address | `http://<host>:8396` (UI; plain http on the LAN) |

## How it runs (fc-v2.yml)
- **App zone.** GeoInt's network is internal (no route out). Only the frontend is on one more network, to publish :8396.
  The GeoInt backend joins `fc-shadow_app-internal` by **container name only** (`gi.sh` runs `docker network connect`
  after `up`): compose would register the name `backend` there, and the Fortress frontend's `/api` would then reach GeoInt
  (seen 07/12 for ~4 min, fixed).
- **NAS read-only**, from the existing CIFS volume `fc-nas-medsat-ro` (no host mount, no sudo). The picture root is a small
  local folder with the NAS picture folder mounted inside it under both names: `All location images` (what production's
  share calls it, as stored in the restored catalog) and `All locations images` (this NAS, and what our crawler stores).
- **No GPU here**: GPU reservation removed; change detection does not run (no weights on the NAS either). Everything else runs.
- GeoInt's own `ingest` container is not started: our crawler-zone imagery lane does that job.
- Phoenix (tracing) is not started.

## Sign-in
People sign in once, in our Fortress. GeoInt's settings trust `http://<host>:8301` (browser address) and reach our backend
server-to-server at `http://fc-shadow-backend-1:8300`. Our Fortress backend has the provider (`news_backend/routers/sso.py`)
and needs `SNSF_SSO_GEOINT_URL` + `SNSF_SSO_GEOINT_SECRET` in `backend/.env`; the frontend needs
`VITE_SATELLITE_IMAGERY_URL=http://<host>:8396/` in the root `.env` and a rebuild.
`GEOINT_SSO_ROLE_MAP=fotress_admin=platform_admin` makes our admin a GeoInt admin; everyone else starts as a User and
an admin assigns places in GeoInt's admin console.

**Patch 0001 (to offer upstream):** GeoInt started a sign-in with the main SNSF's browser address but redeemed the code at
that same browser address instead of the server address, so a GeoInt without a route to the LAN could not finish a sign-in.

## Data
Restored from GeoInt's own nightly backup on the NAS (`Common_Team/GeoInt/db_backups/geoint-20261206-213000`, checksums
verified) with `restore_data_only.py`: the 64 data tables only. The 26 `access.*` tables (production accounts, sessions,
password history, MFA secrets) are **not** copied. Row counts match the backup manifest.
Missing: the ~900 Planet daily-scan pictures (stored on the .26 server's own disk, `/mnt/fortress-live-images`, not the NAS).

## Commands (on the host)
```bash
cd ~/fortress-v2/teamrepo/apps/geoint
sh make_geoint_env.sh ~/fortress-v2/geoint-local <host IP>     # once
sh gi.sh patch                                                  # once per fresh copy of the GeoInt code
sh gi.sh build backend frontend && for s in nl osm; do docker tag geoint-backend-mrs:v2 geoint-backend-$s:v2; done
sh gi.sh up -d        # also joins the backend to fc-shadow_app-internal
python3 sso_smoke.py fotress_admin                              # sign-in + places + one picture, like a browser
```

## Forwarder: crawler -> this GeoInt
`appside/importer/imagery_forward.py` in the container `fc-imagery-forward` (`forwarder.yml`, account from `make_forwarder_role.sh`),
every 120 s. It sends what the crawler-zone relay landed in `landing_imagery.imagery_in.units` to GeoInt's `/internal/v1/ingest/*`
(pictures and annotations to backend-mrs, night lights to backend-nl, OSM to backend-osm), and publishes GeoInt's reference documents
(known pictures / annotations / nights, OSM watch areas) to `control.reference`, which the relay serves to the crawler so that it
reads only what is new. Progress is kept in `appside.imagery_forwarded`; a unit is re-sent only when its content changes.
Checked 07/12: the catalog run's 7,498 new pictures (95 places) and the 160 annotation units all show up in GeoInt's
known-pictures / known-annotations lists after one cycle. GeoInt keys places by name with case and punctuation removed, so
`Nur_Khan_AirBase` = `nurkhanairbase`.
```bash
sh make_forwarder_role.sh && docker compose -p fc-imagery-forward -f forwarder.yml up -d
docker exec fc-shadow-imagery-1 python -m ingestion_service.main run-once --feed imagery_catalog   # or: annotations
```

## Not done yet
- The ~900 Planet pictures (only on the .26 server's disk).
- The GPU server: its own GeoInt (same files), with change detection once the weights are shared by Kavin.
