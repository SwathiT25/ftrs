# Deploying GeoInt on any machine

One checkout, one env file, one script. Nothing in the compose file or the images is specific to a server; everything that differs lives in the env file.

```
cp .env.example .env && chmod 600 .env     # fill it in (section 2)
tools/geoint.sh doctor                     # what on THIS machine would stop the stack, and how to fix it
tools/geoint.sh fix                        # create the data folders with the right owner
tools/geoint.sh up                         # check, build if needed, start, wait until healthy, smoke test
```

`tools/geoint.sh help` lists every command. `--env FILE` points the script at another env file (a test copy, a second stack).

## 1. What you need

| Need | Why | Check |
|---|---|---|
| Docker Engine 24+ with the **compose v2** plugin (2.20+) | runs the stack | `docker compose version` |
| An NVIDIA GPU, driver and `nvidia-container-toolkit` | the change-detection engine. The rest of GeoInt runs without; doctor warns | `nvidia-smi`, `docker info` shows the nvidia runtime |
| The imagery and annotation shares **mounted on the host** | read-only inside the stack | `ls` them; an empty folder means the share is not mounted (doctor refuses it) |
| The **model weights** folder | change model + cloud model + snow model | `python3 tools/models.py verify` |
| A source for the private **Yukta** package | built into the backend image | `YUKTA_SRC_DIR=<copy>` or `export GITHUB_TOKEN=<read-only token>` |
| `python3` (3.9+), `bash`, `git` | the tools | |

`tools/doctor.py` checks all of this, plus: required settings, secret strength, ports free, subnets that clash with other Docker networks or the host's own routes (a clash can cut a server off from its LAN), free disk, and a damaged model file.

## 2. The env file

`.env.example` documents every setting. The ones that must be right on a new machine:

| Setting | Meaning |
|---|---|
| `COMPOSE_PROJECT_NAME`, `GEOINT_IMAGE_TAG` | the stack's identity. **Two stacks on one host need different values here and different ports, network names and subnets.** |
| `GEOINT_HOST` (or `FORTRESS_PUBLIC_BASE_URL`) | the address people open GeoInt at |
| `GEOINT_UI_PORT`, `GEOINT_TLS_PORT`, `GEOINT_BIND_HOST` | what the host publishes |
| `GEOINT_MOSAIC_MOUNT_HOST_PATH`, `GEOINT_ANNOTATIONS_MOUNT_HOST_PATH`, `FORTRESS_LIVE_IMAGE_ROOT_HOST_PATH` | the shares; the first two are read-only in the stack |
| `GEOINT_WEIGHTS_HOST_PATH` | the model weights |
| `GEOINT_DB_HOST_PATH` and the other `*_HOST_PATH` | where data lives on the host (default `./data/...`) |
| `ACCESS_PEPPER` | secret for password hashing. `openssl rand -hex 32`. **Changing it later invalidates every stored password; keep it with the database backup.** |
| `GEOINT_SSO_MODE` and the SNSF address | sign-in (`off`, `development`, `production`) |
| `GEOINT_INGEST_TOKEN`, `GEOINT_INGEST_CONTROL_TOKEN` | the two secrets between the backend and the ingestion container (`openssl rand -hex 32` each) |
| `GEOINT_SUBNET`, `GEOINT_INGEST_LINK_SUBNET`, `GEOINT_INGEST_EGRESS_SUBNET` | pin them: an auto-picked range once cut a server off from its LAN |
| `UID`, `GID` | the user the containers run as (`id -u`, `id -g`); it must own the data folders |
| `FORTRESS_PLANET_API_KEY`, SMTP settings | daily scan imagery, alert e-mail (optional) |

Never commit the env file. `tools/test_deploy_files.py` (part of CI) fails when a credential appears in a tracked file or a setting is used but not documented.

## 3. The containers

| Service | Image / Container | Does | Networks | Notes |
|---|---|---|---|---|
| `backend` | `geoint-backend-mrs:<tag>` (`geoint-<tag>-backend-mrs`) | Medium-res imagery, GPU change detection, borders, places, alerts, access engine, `geoint_master.duckdb` | `geoint-net`, `ingest-link` | read-only mounts for the shares and weights |
| `backend-nl` | `geoint-backend-nl:<tag>` (`geoint-<tag>-backend-nl`) | Night-light (VIIRS DNB) analytics, intensity/trend/RGB/maritime boat detection, `nightlight.duckdb` | `geoint-net`, `ingest-link` | introspects auth via `backend` |
| `backend-osm` | `geoint-backend-osm:<tag>` (`geoint-<tag>-backend-osm`) | OSM border monitoring (`/fortress/osm*`, `/fortress/osm-monitor*`), `osm.duckdb` | `geoint-net`, `ingest-link` | introspects auth via `backend` |
| `frontend` | `geoint-frontend:<tag>` (`geoint-<tag>-frontend`) | Web UI and Nginx reverse proxy (`/internal` blocked; night-light -> `backend-nl`, OSM -> `backend-osm`) | `geoint-net` | publishes the UI and HTTPS ports |
| `ingest` | `geoint-ingest:<tag>` (`geoint-<tag>-ingest`) | Ingestion container: OSM monitor, NAS catalog, annotations, NASA VIIRS night-light downloader (`:8780`) | `ingest-link` (internal), `ingest-egress` | read-only filesystem, non-root; only container on `ingest-egress` |
| `phoenix` | `arizephoenix/phoenix` (`geoint-<tag>-phoenix`) | Assistant tracing UI | `geoint-net` | listens on loopback only |

Every container has a health check, a restart policy and a capped log (3 x 10 MB). The ingestion container never opens DuckDB directly: it delivers medium-res findings to `backend` and night-light products to `backend-nl` over `ingest-link` using `GEOINT_INGEST_TOKEN`.

## 4. Everyday operation

| Task | Command |
|---|---|
| Start / stop | `tools/geoint.sh up` / `down` |
| Is it healthy? | `tools/geoint.sh status` (containers, image revision, smoke test) |
| Logs | `tools/geoint.sh logs [backend\|frontend\|ingest]` |
| Backup now | `tools/geoint.sh backup` (verified, from inside the running backend; the nightly backup is separate and unchanged) |
| Upgrade | `git pull`, then `tools/geoint.sh update`: backup, build, start, smoke test; **if the new version is not healthy it rolls back to the previous images by itself** |
| Roll back by hand | `tools/geoint.sh rollback` |
| Check models | `python3 tools/models.py verify` (after copying weights to a new machine; `manifest` records a new set) |
| Check a deployment end to end, through a login | `E2E_BASE=... E2E_SNSF_BASE=... E2E_USER=... E2E_PW=... node frontend/geoint/e2e/feature-check.mjs` (read-only; needs `npm ci` and `npx playwright install chromium` once) |
| Everything that must be green before a release | `tools/ci.sh` |

### Triggering the ingestors

Administrators: `GET /fortress/feeds` lists every feed (state, schedule, next run). `POST /fortress/feeds/<feed>/run` with `{"options": {"dry_run": true, "places": ["Place"]}}` starts one and returns a request id; poll `GET /fortress/feeds/requests/<id>`; `POST .../runs/<id>/cancel` stops it. `imagery_catalog` and `annotations` run only when triggered; `osm_sync` also runs daily. See `docs/INGESTION_CONTAINER_PLAN.md`.

## 5. Moving to a new server, with the data

1. On the old server: `tools/geoint.sh backup`, then stop the backend (`docker compose stop backend`) so the database is flushed.
2. Copy `data/db/` (and `data/backups/` if you want the history) to the new server. Copy the **same `ACCESS_PEPPER`** into the new env file; without it users cannot sign in.
3. Copy the weights; run `python3 tools/models.py verify --dir <weights>` there.
4. Mount the shares, fill the env file, `tools/geoint.sh doctor`, `tools/geoint.sh fix`, `tools/geoint.sh up`.
5. `E2E...feature-check.mjs` with a real login. Done.

The database migrates itself on the first start of a newer version (idempotent, verified by row counts). After a migration the **older version cannot read the database**: roll back the code AND restore the backup taken just before (`tools/geoint.sh update` takes it for you).

## 6. When something is wrong

| Symptom | Likely cause and fix |
|---|---|
| `doctor` says a share is empty | the share is not mounted; mount it first. Never start with an empty mount: GeoInt would look empty |
| backend `unhealthy` | `tools/geoint.sh logs backend`; the in-container preflight prints FAIL lines with the fix; `GEOINT_PREFLIGHT=warn` starts anyway |
| the UI loads but the map pages say "ingestion service not connected" | tokens missing or different between `GEOINT_INGEST_*` and the container: `doctor` warns; set both and `up` |
| `compose up` fails on a network | a subnet clash: `doctor` names it; pick unused ranges |
| the ingestion container is `Restarting` | `tools/geoint.sh logs ingest`; a missing mount path is reported plainly |
| sign-in loops after a move | a different `ACCESS_PEPPER`, or the SNSF address is not trusted |
| a build fails fetching Yukta | set `YUKTA_SRC_DIR` or `GITHUB_TOKEN` (doctor checks this before building) |

## 7. What is deliberately not in the stack

Secrets (the env file is yours), TLS certificates (self-signed until you mount real ones at `data/tls`), the shares themselves, the GPU driver, and a database server: GeoInt uses DuckDB, which has one writer, so the backend is one container and scaling is vertical.

## Weather database

The weather layers read the separate `weather` database container (PostGIS rasters, fed by the GeoCast weather backend's scheduler). `FORTRESS_WEATHER_DB_DSN` uses the host name `weather`, so that container must share a network with the backend. `tools/geoint.sh up|update` joins it to the stack network automatically (`GEOINT_WEATHER_CONTAINER`, default `weather`; set it empty to skip). If the weather layers show "Weather data is not connected", run `tools/geoint.sh up` again or `docker network connect --alias weather <stack>-net weather`. The feature check (`frontend/geoint/e2e/feature-check.mjs`) includes a weather step.
