<div align="center">

# GeoInt · Fortress

**A self-hosted satellite-intelligence workstation: browse medium-resolution & night-light imagery, detect and review change, monitor borders & maritime activity, get alerts, and ask questions in plain language.**

`GeoInt` = the platform · `Fortress_SICD` = the customer module that runs on it · signed in through **SNSF**

[Quick start](#quick-start) · [Deployment & migration](#deployment--database-migration-guide) · [Configuration](#configuration) · [SNSF sign-in](#sign-in-with-snsf) · [Architecture](#architecture) · [Development](#development) · [Documentation](#documentation)

</div>

---

## What it is

| | |
|---|---|
| **GeoInt (platform)** | A cloud-native GIS in the browser: 2D / 3D map, dual view and swipe, vector digitizing, attribute tables, spatial SQL (DuckDB-WASM), client-side geoprocessing, raster tools, plugins, and Python backends for heavy processing, mosaics, alerts, an AI assistant, GPU change detection, and night-light analytics. GeoInt itself has **no login and no customer data**. |
| **Fortress_SICD (customer module)** | Monitoring places, the mosaic timeline, change detection, alerts, trend analysis, border and region operations, OSM monitoring, aircraft counting, the night-light workspace (intensity, trends, temporal RGB, maritime boat detection), the review viewer and polygon editor, assistant context, and the administration console. It brings its own access engine (sign-in, roles, place grants, and audit). |
| **SNSF sign-in** | People are identified by SNSF. In production, GeoInt is used inside SNSF (`?workspace=imagery` for Satellite Imagery, `?workspace=nightlight` for Night-Light) and signs the person in automatically; what they may see is decided in GeoInt. |

---

## Quick start

One checkout, one `.env` file, one operator CLI (`tools/geoint.sh`). See **[docs/DEPLOY.md](docs/DEPLOY.md)** for the full runbook.

```bash
cp .env.example .env && chmod 600 .env   # or place the .env file shared with you
tools/geoint.sh doctor                   # check Docker, GPU, NAS mounts, weights, ports, and subnets
tools/geoint.sh fix                      # create data directories with the right owner
tools/geoint.sh up                       # build if needed, start all 5 containers, wait until healthy, run smoke
```

---

## Deployment & Database Migration Guide

Follow this guide to deploy GeoInt on a new host or update an existing deployment while preserving the DuckDB databases, users, access roles, and historical scans.

### 1. Deploying on a New Server (With Database Copy)

#### Step 1: Mount the NAS Storage Shares on the Host
GeoInt reads imagery, mosaics, annotations, and night-light products directly from host CIFS/SMB mounts. Mount them before starting Docker Compose:

```bash
# Option A: Mount automatically if entries exist in /etc/fstab:
sudo mount -a

# Option B: Manual mount commands:
sudo mkdir -p <nas-mount> <mosaic-mount> <nightlight-mount>

sudo mount -t cifs //<nas-ip>/Nets <nas-mount> \
  -o username=<nas-user>,password=<nas-password>,uid=$(id -u),gid=$(id -g),vers=3.0

sudo mount -t cifs //<nas-ip>/Data_Annotations <mosaic-mount> \
  -o username=<nas-user>,password=<nas-password>,uid=$(id -u),gid=$(id -g),vers=3.0
```

#### Step 2: Copy Database & Model Weights from Existing Server
The complete state (places, imagery catalog, scan history, alerts, approved reviews, users, roles, and audit records) resides in `data/db/geoint_master.duckdb` (and night-light trends/alerts in `data/db/nightlight.duckdb`).

1. **Take a verified backup and stop the backend** on the source server to flush WAL writes cleanly:
   ```bash
   cd <prod-repo>
   tools/geoint.sh backup
   docker compose stop backend backend-nl
   ```
2. **Copy `data/db/`** to the new server:
   ```bash
   rsync -avP data/db/ <user>@<new-server>:/path/to/geoint/data/db/
   ```
3. **Copy model weights** (`services/satellite_imagery_service/geoint/weights/`):
   ```bash
   rsync -avP services/satellite_imagery_service/geoint/weights/ <user>@<new-server>:/path/to/geoint/services/satellite_imagery_service/geoint/weights/
   python3 tools/models.py verify
   ```
4. **Restart the source backend** (if it must remain running):
   ```bash
   docker compose start backend backend-nl
   ```

#### Step 3: Configure `.env` on the New Server
Place your `.env` in the repository root (or copy from `.env.example`) and lock its permissions (`chmod 600 .env`). Ensure these settings match the target host:

```ini
# Stack identity & image tag (e.g. prod or test)
COMPOSE_PROJECT_NAME=geoint_fortress
GEOINT_IMAGE_TAG=prod

# Server host and port binding
GEOINT_UI_PORT=8096
GEOINT_HTTPS_PORT=8443
PHOENIX_BIND_HOST=127.0.0.1
PHOENIX_PORT=6096

# CRITICAL: Must match the original server's ACCESS_PEPPER exactly
# (A different pepper will invalidate all existing password hashes and sessions)
ACCESS_PEPPER=your-original-access-pepper-string

# NAS & Storage mounts
GEOINT_MOSAIC_MOUNT_HOST_PATH=/mnt/nas/mosaics
GEOINT_ANNOTATIONS_MOUNT_HOST_PATH=/mnt/nas/annotations
FORTRESS_LIVE_IMAGE_ROOT_HOST_PATH=/mnt/nas/imagery
GEOINT_NIGHTLIGHT_HOST_PATH=/mnt/nas/nightlight
GEOINT_NIGHTLIGHT_RAW_HOST_PATH=/mnt/nas/nightlight

# Ingestion service secrets (generate with: openssl rand -hex 32)
GEOINT_INGEST_TOKEN=...
GEOINT_INGEST_CONTROL_TOKEN=...

# SNSF SSO Integration
GEOINT_SSO_MODE=production
GEOINT_SSO_SNSF_URLS=http://<server-ip>:9002,http://<server-ip>:8301
GEOINT_EMBED_ORIGINS=http://<server-ip>:9002 http://<server-ip>:8301
```

#### Step 4: Set File Permissions
Ensure the runtime user owns `data/` and `.env` is restricted:

```bash
sudo chown -R $(id -u):$(id -g) data/
chmod 600 .env
```

#### Step 5: Verify, Build, and Launch Containers
```bash
tools/geoint.sh doctor      # must report 0 blocking problems
tools/geoint.sh fix         # creates any missing data/ subfolders
tools/geoint.sh build       # builds geoint-backend-mrs, geoint-backend-nl, geoint-frontend, geoint-ingest
tools/geoint.sh up          # starts all 5 containers, waits for healthy, runs smoke checks
```

---

### 2. Updating / Redeploying on an Existing Server

To apply UI or backend updates on a server where the database is already running:

```bash
git pull
tools/geoint.sh update      # backs up DB -> builds images -> starts stack -> runs smoke (auto-rolls back on failure)
```

Or rebuild and check status manually:

```bash
tools/geoint.sh build
tools/geoint.sh up
tools/geoint.sh status
```

---

### 3. Post-Deployment Verification

Verify end-to-end stack health and SNSF integration:

```bash
# HTTP smoke checks across frontend, backend-mrs, backend-nl, and ingest
tools/geoint.sh smoke

# Automated pre-flight & SSO verifier from inside the stack
docker compose exec backend python -m geoint.ops.verify
```

**Expected output:** `verify: 0 failure(s), 0 warning(s) -> SNSF people can sign in to GeoInt.`

1. **Start-up check:** `tools/geoint.sh logs backend` shows `preflight: 0 failure(s)`. Every line it prints says in plain words what is wrong (a NAS share not mounted, weights missing, a folder not writable, or an unreachable SNSF).
2. **Sign-in check:** `data/logs/backend/verify.log` (appears about a minute after start) ends with `verify: 0 failure(s)`.
3. **Open the page:** `http://<server>:<port>/` shows the "used inside SNSF" page with service health (`production` mode) or the sign-in form (`development` mode).
4. **Sign in through SNSF** (*Satellite Imagery* or *Night-Light*) as a Super admin: the map loads, and *Administration → Overview* says *Everything is working*.
5. **Overview details:** the NAS stores say *Working*, the place count is right, and the latest backup says *Verified*.
6. **Scans:** *Scans & data → Automatic scanning* is **Off** by default. Nothing scans until an Admin switches it on with their own password.
7. **One real User:** test with a scoped User assigned to one place, verify they see only that place and no Administration, then delete them (see [docs/USER_TESTING.md](docs/USER_TESTING.md)).

If a check fails, fix the named line in `.env` or on the host, then run `tools/geoint.sh up` again.

---

### 4. Release, Roll Back, and Back Up

`tools/geoint.sh update` automatically saves the running images as `:<tag>-previous`, takes a verified DB backup, builds and starts the new version, and **rolls back by itself** if health or smoke checks fail.

To roll back manually:

```bash
tools/geoint.sh rollback
```

Database backups are **on by default** (nightly, run by `backend` with no downtime). Set `GEOINT_BACKUP=off` only if the database truly never changes, and point `GEOINT_BACKUP_MIRROR_DIR` at a separate disk or share. To take an immediate backup:

```bash
tools/geoint.sh backup
```

---

## Configuration

Server-specific settings and secrets live in `.env` (git-ignored; mode `600`). Start from `.env.example` (or use the `.env` provided to you) and adjust values for the deployment:

| Section | What | Key Variables |
|---|---|---|
| Stack identity | project name, image tag, container names | `COMPOSE_PROJECT_NAME`, `GEOINT_IMAGE_TAG` |
| Address `[server]` | where people reach this server & ports | `GEOINT_HOST`, `GEOINT_UI_PORT`, `GEOINT_HTTPS_PORT`, `PHOENIX_BIND_HOST`, `PHOENIX_PORT` |
| Subnets | isolated Docker bridge ranges | `GEOINT_SUBNET`, `GEOINT_INGEST_LINK_SUBNET`, `GEOINT_INGEST_EGRESS_SUBNET` |
| Product & access | customer module, UI profile, sign-in enforcement | `GEOINT_CUSTOMER`, `GEOINT_CUSTOMER_BUILD`, `GEOINT_UI_PROFILE`, `GEOINT_ACCESS_MODE` |
| Secrets | new for a new DB; copied DB keeps its original | `ACCESS_PEPPER`, `GEOINT_INGEST_TOKEN`, `GEOINT_INGEST_CONTROL_TOKEN` |
| Build only | read access to the private Yukta package | `YUKTA_SRC_DIR` (local) or `GITHUB_USER` + `GITHUB_TOKEN` |
| Folders `[server]` | host paths mounted into the containers | `GEOINT_WEIGHTS_HOST_PATH`, `GEOINT_MOSAIC_MOUNT_HOST_PATH`, `GEOINT_ANNOTATIONS_MOUNT_HOST_PATH`, `FORTRESS_LIVE_IMAGE_ROOT_HOST_PATH`, `GEOINT_NIGHTLIGHT_HOST_PATH`, `GEOINT_NIGHTLIGHT_RAW_HOST_PATH`, `UID`, `GID` |
| External services | LLM, OSM, NASA Earthdata, e-mail, Planet | `LLM_BASE_URL`, `GEOINT_OSM_*`, `NASA_TOKEN`, `INGEST_NIGHTLIGHT_ACQUIRE`, `GEOINT_SMTP_*`, `GEOINT_ALERT_TO_EMAILS`, `FORTRESS_PLANET_*` |
| SNSF sign-in | SSO mode, trusted SNSF origins, role map | `GEOINT_SSO_MODE`, `GEOINT_SSO_SNSF_URLS`, `GEOINT_EMBED_ORIGINS`, `GEOINT_SAT_DB_DSN`, `GEOINT_SSO_ROLE_MAP` |

Nothing in the code or `docker-compose.yml` hardcodes a server, path, or credential. `tools/doctor.py` and the backend pre-flight gate verify `.env` on every start without printing secrets.

---

## Sign in with SNSF

One setting decides how people get in: `GEOINT_SSO_MODE`.

| Mode | Behaviour |
|---|---|
| `development` | GeoInt shows its own login page (tabs *SNSF account* / *GeoInt account*); sign-out works; refresh asks again. |
| `production` | No login page. GeoInt is used **inside SNSF**, follows SNSF's light/dark theme, and ends when the person signs out of SNSF. Opened directly, it shows a short "used inside SNSF" status page. |
| `off` | No SNSF sign-in; GeoInt's own accounts only. |

**Workspace iframe routes for SNSF:**
- **Satellite Imagery (default):** `https://<geoint-host>/` or `https://<geoint-host>/?workspace=imagery`
- **Night-Light:** `https://<geoint-host>/?workspace=nightlight` (persists per iframe tab across SNSF SSO redirects)

Details: **[docs/SICD_ACCESS_VIA_SNSF.md](docs/SICD_ACCESS_VIA_SNSF.md)**.

---

## Architecture

```
 browser ──► frontend (nginx)  :GEOINT_UI_PORT / :GEOINT_HTTPS_PORT
                │  static UI + same-origin proxy (/internal blocked)
                ├──► backend      (geoint-backend-mrs)  :8765  medium-res, GPU CD, borders, access, geoint_master.duckdb
                ├──► backend-nl   (geoint-backend-nl)   :8766  night-light (VIIRS DNB), RGB, maritime, nightlight.duckdb
                └──► backend-osm  (geoint-backend-osm)  :8767  OSM border monitor, changesets, diffs, osm.duckdb
                                                                 ▲
 ingest (geoint-ingest)  ──[ingest-link + GEOINT_INGEST_TOKEN]───┘
   OSM monitor, NAS imagery/annotations scanner, NASA VIIRS downloader (:8780, only container on ingest-egress)

      ┌─────────┴──────────────────────────┐
      ▼                                    ▼
 DuckDB (data/db/)                    NAS (CIFS, read-only) + Sakthi PostgreSQL
 geoint_master.duckdb                 imagery, mosaics, night-light, satellite_users ⇄ SNSF
 nightlight.duckdb

 phoenix (arizephoenix/phoenix)  ──[geoint-net, loopback only]──  assistant LLM tracing UI (:PHOENIX_PORT)
```

### Containers & Images (`GEOINT_IMAGE_TAG` = `test` | `prod` | `local`)

| Service | Image | Container |
|---|---|---|
| `backend` | `geoint-backend-mrs:<tag>` | `geoint-<tag>-backend-mrs` |
| `backend-nl` | `geoint-backend-nl:<tag>` | `geoint-<tag>-backend-nl` |
| `backend-osm` | `geoint-backend-osm:<tag>` | `geoint-<tag>-backend-osm` |
| `frontend` | `geoint-frontend:<tag>` | `geoint-<tag>-frontend` |
| `ingest` | `geoint-ingest:<tag>` | `geoint-<tag>-ingest` |
| `phoenix` | `arizephoenix/phoenix` | `geoint-<tag>-phoenix` |

### Repository Layout

```
frontend/
  geoint/                                      Platform shell (React · TypeScript · MapLibre · Cesium)
  fortress/                                    Fortress_SICD UI (borders, OSM, night-light, admin)
services/
  satellite_imagery_service/
    geoint/src/geoint/modules/                 Platform modules: assistant, imagery, medium_resolution, nightlight, osm
    fortress/src/fortress/modules/             Customer modules: assistant, imagery, medium_resolution, nightlight, osm
  ingestion_service/                           Standalone collector (OSM, NAS catalog/annotations, NASA VIIRS night-light)
tools/                                         geoint.sh, doctor.py, smoke.py, run-tests.sh, models.py, test_deploy_files.py
docs/                                          Documentation (index at docs/README.md)
```

---

## Operations

| | |
|---|---|
| **Deploy / upgrade / roll back** | `tools/geoint.sh up` · `tools/geoint.sh update` · `tools/geoint.sh rollback` |
| **Backups** | Nightly by default (`GEOINT_BACKUP=on`). Immediate backup: `tools/geoint.sh backup`. |
| **Logs** | `tools/geoint.sh logs [backend\|backend-nl\|frontend\|ingest]` and `data/logs/` |
| **Checks** | `tools/geoint.sh doctor` · `tools/geoint.sh status` · `tools/geoint.sh smoke` · `data/logs/backend/verify.log` |
| **Health** | `/healthz` (web) · `/sidecar/health` (backend-mrs) · `/rag/api/v1/health` (assistant) |
| **Temporary scan files** | Review files live under `FORTRESS_CHANGE_OUTPUT_ROOT` for `FORTRESS_CHANGE_OUTPUT_TTL_HOURS` (48 h); DuckDB holds the permanent record |

---

## Development

```bash
node --version                          # Node.js 22+
npm ci                                  # frontend dependencies
npm run dev                             # frontend dev server
npm run lint                            # ESLint / react-hooks rules
node frontend/run-tests.mjs             # frontend unit tests
npx tsc -p frontend/geoint/tsconfig.json --noEmit
npm --prefix frontend/geoint run build

# Deployment & .env.example consistency check
python3 tools/test_deploy_files.py

# Backend tests inside the built container image (read-only mount, temporary DuckDB)
tools/run-tests.sh geoint
tools/run-tests.sh fortress
tools/run-tests.sh ingestion
```

Real-browser E2E checks against a running stack: `frontend/geoint/e2e/` (`snsf-flow.mjs` production, `snsf-dev.mjs` development; credentials via environment variables only).

---

## Documentation

Full index: **[docs/README.md](docs/README.md)**

| Document | Covers |
|---|---|
| [docs/DEPLOY.md](docs/DEPLOY.md) | Deployment runbook on any machine (`tools/geoint.sh`, `.env`, backups, upgrades, troubleshooting) |
| [docs/SICD_ACCESS_VIA_SNSF.md](docs/SICD_ACCESS_VIA_SNSF.md) | SNSF SSO integration, databases, keys, and embedded iframe flow |
| [docs/NIGHTLIGHT.md](docs/NIGHTLIGHT.md) | Night-light workspace, passes, intensity, trend, RGB composites, maritime, and Data Hub |
| [docs/NIGHTLIGHT_ALGORITHMS.md](docs/NIGHTLIGHT_ALGORITHMS.md) | Valid pixel threshold, 3×3 median filter, temporal RGB (`B=T-2, G=T-1, R=T`), manual trends, water masking |
| [docs/BORDERS.md](docs/BORDERS.md) | Border scan corridors and scan operations |
| [docs/OSM_MONITOR.md](docs/OSM_MONITOR.md) | OpenStreetMap area monitoring, diffs, and analytics |
| [docs/FLIGHT_DETECTION.md](docs/FLIGHT_DETECTION.md) | Aircraft detection models and counting |
| [docs/ACCESS.md](docs/ACCESS.md) & [docs/ROLES.md](docs/ROLES.md) | Access engine, roles, region/place grants, and audit |
| [docs/CUSTOMER_MODULES.md](docs/CUSTOMER_MODULES.md) | How a customer module plugs into GeoInt |
| [docs/USER_TESTING.md](docs/USER_TESTING.md) | Manual QA guide for the testing team |

---

## Security notes

* `.env`, `.env.*`, and `docs/*.local.md` may contain secrets and are git-ignored; never commit them. Only `.env.example` belongs in Git.
* Use a fresh `ACCESS_PEPPER` for a brand-new database. Keep the matching `ACCESS_PEPPER` with any database backup or migration; without it, stored passwords cannot be verified.
* `backend`, `backend-nl`, `ingest`, and `phoenix` stay on private Docker networks; only `frontend` publishes `GEOINT_UI_PORT` / `GEOINT_HTTPS_PORT`, and `/internal` routes are blocked at Nginx.
