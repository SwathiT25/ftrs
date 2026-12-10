# Fortress V.2 — install on a new (production) server

Written 10/12/2026 for the move from Chaisvr (192.168.200.15) to a new server that runs the **whole** chain on its own:
crawlers → landing database → preprocessing → search index → app. **No secret is written in this file** (names only).

| You receive | How | Holds |
|---|---|---|
| **Git repo** `Crawler_Preprocessing` | `git clone` | all code, compose files, scripts, docs, the code of the crawler folders (`external/`) |
| **`fortress-prod-handoff-<date>.zip`** (private) | copied by hand | every settings/secret file in one file (`fortress.env`), `nas.env`, Telegram/X/Instagram logins, the **original crawler account/API config files** (`accounts.json`, Telegram `config.json` / `api.json`, Facebook `config.json`: git holds them with the secrets replaced by `<redacted>`), a copy of this MD |
| `fortress-browser-profiles-<date>.zip` (optional, several GB) | copied by hand | the Chrome logins of the browser crawlers (WhatsApp, Snapchat, Pinterest, BaiduVideo, Element, TikTok, Facebook-fallback) |
| `fortress-gtm-bge-m3-<date>.tar` (optional, ~2 GB) | copied by hand | GTM's offline copy of the bge-m3 model (no secrets) |
| *(nothing)* | — | databases, search indices, crawler output, logs: they refill on the new server, or are moved with `deploy/move_data.sh` (section 8) |

---------------------------------------------------------------------------------------------------------------------------------

## 1. What runs where (the wiring)

```
 internet ──► egress (squid/unbound/warp/dante, net "crawler")  ◄── the ONLY route out for crawlers
                    │
   crawlers (news, social, adsb, imagery, acled, factcheck, botasaurus, cloakbrowser)   net "crawler" 172.30.0.0/24
                    │ INSERT as lane roles (one DB role per lane)
                    ▼
   landing-pg  (pgvector pg18)  landing_news | landing_social | landing_flight | landing_imagery | landing_factcheck | landing_keywordscout
        │  :5432 (127.0.0.1)                                   ▲ read/write as `preproc`            ▲ read as `app_service`
        │  dbgate :15432 (nginx stream, LAN)  ◄────────────────┤                                    │
        │                                                       │                                    │
   processing (nets fc-processing 172.32.0.0/24, jobs `docker run --network host`)      app: links(nginx :8301) → backend :8300
        feeds.yaml scheduler (translate, NER, embed, social-analytics, trending, SATP bridge, EVG)         + frontend
        preproc indexer ──► app-os  (OpenSearch 2.19.1, 127.0.0.1:19200)  indices: full-articles-v1, social-posts, satp-v1
        gtm (GDELT topic metrics, host venv, hourly)  →  tmc.* tables in landing_news
   model servers on the LAN (not in this repo): bge-m3 :11450, reranker :11451, Gemma :30004, IndicTrans2 :8200, NER, LID, sentiment
   tiles :8091 (NAS), Night Light :8199, GeoInt (own instance) :8396, weather, monitoring (Grafana :3000)
```

Ports published on the host: **8301** app (UI), 15432 DB gateway, 127.0.0.1: 5432 (landing), 19200 (OpenSearch), 18048 (translate), 18020 (KeywordScout UI), 8199 (Night Light), 8396 (GeoInt), 8091 (tiles).

### Folder layout (stack.sh expects exactly this; `FORTRESS_ROOT` = the folder that holds `teamrepo`)
```
$FORTRESS_ROOT/
  teamrepo/                              <- the git clone (keep this name)
    external/…                           <- crawler/app CODE shipped in git; siblings.sh copies it to the folders below
    deploy/ collectors/ processing/ appside/ backend/ src/ infra/ apps/ docs/ …
  social-live-copy/social_media/         <- social crawlers (code from external/, logins from the zip)
  news-live-copy/                        <- website-scraper, acled_scraper, factcheck_scrape
  nightlight/nightlight_satellite/  nightlight/nl.env  nightlight/store/
  weather/   tiles/   geoint/   geoint-local/{geoint.env,data/}
  GDELT_Topic_Metrics_Pipeline/          <- built from teamrepo/processing/gtm (same code)
```

### Where the settings live (all written by `env_split.py` from `fortress.env`, mode 600, git-ignored)
`teamrepo/.env` (root: ports, `LINKS`, `VITE_*`, NAS names, `GITHUB_*`), `teamrepo/backend/.env` (≈97 app keys),
`teamrepo/collectors/deploy/secrets-landing/*` (≈40 files: DB roles, OpenSearch, lane secrets, provider keys),
`teamrepo/processing/secrets/*.env`, `teamrepo/processing/adsb/…`, `teamrepo/processing/evg/evg.env`,
`teamrepo/infra/monitoring/{.env,secrets/}`, `nightlight/nl.env`, `geoint-local/geoint.env`,
`social-live-copy/social_media/**/.env` (≈25), `news-live-copy/**/.env` (the Telegram `api.json` of the fact-check scraper and the crawler `accounts.json` files are not `.env`: they come as originals in the zip), `GDELT_Topic_Metrics_Pipeline/.env`.
Templates with names only: `.env.example`, `backend/.env.template`, `deploy/fortress.env.example`.

---------------------------------------------------------------------------------------------------------------------------------

## 2. Before you start (new server)
- Ubuntu 22.04/24.04, a sudo user in the `docker` group. Docker ≥ 27, Compose ≥ 2.30 (BuildKit), Python ≥ 3.10 + `python3-venv`, git, rsync, unzip, curl.
- ≥ 150 GB free disk, 64 GB RAM recommended, `vm.max_map_count ≥ 262144` (OpenSearch). NVIDIA driver + container toolkit **only** if you run EVG / GPU NER.
- A GitHub login that can read the repo (token or SSH key) and a login on Chaisvr only if you copy images over ssh (step 6A).
- The server must reach the LAN services in section 4 (`deploy/preflight.sh` tests them).

## 3. Install, step by step
All commands run on the **new** server. `export FORTRESS_ROOT=/srv/fortress-v2` (any folder; keep it in your shell for every step).

```bash
# 1  folder + code
sudo mkdir -p $FORTRESS_ROOT && sudo chown "$USER" $FORTRESS_ROOT && cd $FORTRESS_ROOT
git clone https://github.com/sharanraj369/Crawler_Preprocessing.git teamrepo        # must be named teamrepo
cd teamrepo

# 2  checks (read-only). Fix every FAIL before going on.
bash deploy/preflight.sh

# 3  crawler/app code that lives outside the repo folders (copies external/* and processing/gtm into $FORTRESS_ROOT)
bash deploy/siblings.sh sync            # prints a `sudo chown` line for the crawler folders - run it after step 5
bash deploy/siblings.sh check

# 4  settings: unzip the hand-off privately, set the two host lines, write every file
mkdir -m 700 ~/handoff && unzip fortress-prod-handoff-*.zip -d ~/handoff        # (copy the zip here first)
$EDITOR ~/handoff/handoff/fortress.env          # ONLY the first two lines: FORTRESS_ROOT=<this folder>  HOST_IP=<this server's LAN address>
python3 deploy/env_split.py --in ~/handoff/handoff/fortress.env --dry-run       # names + key counts only
python3 deploy/env_split.py --in ~/handoff/handoff/fortress.env
cp -a ~/handoff/handoff/sessions/. $FORTRESS_ROOT/                              # logins + the ORIGINAL crawler account/API .json files (overwrites the redacted git copies: keep this AFTER step 3)
# optional: browser logins   unzip fortress-browser-profiles-*.zip -d $FORTRESS_ROOT
# optional: GTM model        tar -xf fortress-gtm-bge-m3-*.tar -C $FORTRESS_ROOT
sudo chown -R "$(sed -n 's/^SOCIAL_LIVE_UID=//p' .env):$(sed -n 's/^SOCIAL_LIVE_GID=//p' .env)" $FORTRESS_ROOT/social-live-copy $FORTRESS_ROOT/news-live-copy
#   (if this server's user id differs, change SOCIAL_LIVE_UID / SOCIAL_LIVE_GID in teamrepo/.env to `id -u` / `id -g` first)

# 5  NAS read-only volumes (tiles, satellite imagery, Night Light). nas.env is only used here, then delete ~/handoff.
python3 collectors/deploy/server/make_nas_volume.py ~/handoff/handoff/nas.env fc-nas-medsat-ro
python3 collectors/deploy/server/make_nas_volume.py ~/handoff/handoff/nas.env fc-nas2-medsat-ro nets_2 Medium_Satellite_Image   # Night Light share
#   the volume named IMAGERY_NAS_VOLUME (root .env) is fc-nas-medsat-ro as well; nothing else to create.
```

### Step 6 — Images (pick ONE)
```bash
# 6A  copy the exact images from Chaisvr over ssh (same LAN, no internet, ~20 GB). Needs an ssh login on Chaisvr.
ssh <login>@192.168.200.15 'cd <path-to>/teamrepo && bash deploy/images.sh list' > /tmp/images.txt
bash deploy/images.sh pull <login>@192.168.200.15 $(cat /tmp/images.txt)
#   !! the FRONTEND image has the old server's address baked in (VITE_NIGHTLIGHT_URL, VITE_SATELLITE_IMAGERY_URL are compiled into the page).
#      After step 4 the root .env holds the new HOST_IP, so rebuild it once (needs internet or an npm mirror for `npm ci`):
docker compose --profile app build frontend

# 6B  build everything from source (needs internet: Docker Hub, PyPI, npm, GitHub for yukta, Hugging Face for NER) - slower
bash deploy/images.sh build && bash fortress.sh processing images
```
`images.sh build` needs `GITHUB_USER` / `GITHUB_TOKEN` in the root `.env` (the backend clones the yukta agent framework with them).

### Step 7 — Start
```bash
bash deploy/stack.sh up net landing              # network + landing DB; waits are inside compose. Check: docker ps | grep landing-pg
# (optional) bring the old data over now - see section 8 (Moving the data)
bash deploy/stack.sh up                          # everything, in order: net landing egress crawlers app wire dbgate relays processing preproc gtm tiles nightlight geoint forward weather
#   DRY_RUN=1 bash deploy/stack.sh up   prints the plan without starting anything
```
`wire` creates the `preproc` DB role on an empty database (`deploy/fresh_db_roles.sh`, only if it is missing) and opens the processing roles' rights (`processing_open.sh`).
`dbgate` publishes the landing DB on `:15432` for the processing jobs (their `PGHOST` is `HOST_IP:15432`). Narrow who may connect:
`DBGATE_ALLOW="<HOST_IP>/32 172.16.0.0/12" bash deploy/stack.sh up dbgate`.

### Step 8 — After the first start (once)
```bash
# search indices for social posts and SATP (the news index is created by `preproc`)
set -a; . collectors/deploy/secrets-landing/preproc-indexer.env; set +a
OPENSEARCH_URL=https://127.0.0.1:19200 OPENSEARCH_USER=admin bash processing/tools/create_social_satp_indices_fp16.sh
# OpenSearch k-NN memory cap (set again whenever app-os is re-created)
curl -sk -u "admin:$OPENSEARCH_PASSWORD" -XPUT https://127.0.0.1:19200/_cluster/settings -H 'Content-Type: application/json' \
     -d '{"persistent":{"knn.memory.circuit_breaker.limit":"2gb"}}'
# first admin of the app (an empty DB has none)
bash collectors/deploy/server/create_app_admin.sh
# the processing scheduler (translate, NER, embeddings, social analytics, trending, SATP bridge) - ONE server only, never two
bash fortress.sh processing up
bash deploy/stack.sh up factcheck                # Evidence Desk (the app's fact-check page calls it); `evg` only with a GPU
# backfill of the social / SATP indices (resumable; ~5 min social, ~1 h SATP on Chaisvr): see docs/v2/RUNBOOK_monitoring_pipeline.md
```
Then `bash deploy/stack.sh verify` (isolation checks, internet proof, "is every DB growing"). Open `http://<HOST_IP>:8301`.

---------------------------------------------------------------------------------------------------------------------------------

## 4. LAN services the new server calls (not in this repo)
Same addresses as today; if any moves, change the key in the file shown and restart that part.

| Service | Address | Setting (file: key) |
|---|---|---|
| bge-m3 embeddings | 192.168.200.22:11450 | `.env: LINKS`, `processing.env: EMBEDDING_URL`, `backend/.env` embedding keys |
| reranker | 192.168.200.22:11451 | `.env: LINKS`, `backend/.env` |
| Gemma LLM | 10.10.180.241:30004 | `.env: LINKS`, `processing.env: GEMMA_URL`, `backend/.env: RAG_LLM_ENDPOINT / LLM_*` |
| IndicTrans2 | 10.10.180.68:8200 | translate service env (`processing/translate`) |
| NER / LID / sentiment | 10.10.180.68:8790, 192.168.200.23:8791, :8792 | `processing.env: NER_SERVICE_URL, LID_SERVICE_URL, SENTIMENT_SERVICE_URL` |
| factcheck reranker / encoder | 192.168.200.23:8772, 10.10.180.241:8771 | `.env: LINKS` |
| tiles | 10.10.180.241:8091 (or the local `tiles` part) | `.env: LINKS`, `APP_TILES_UPSTREAM` |
| GeoInt (production, read by the app) | 192.168.200.26:8096 | `.env: LINKS` |
| NAS (CIFS read-only) | 10.10.180.51 | `nas.env` → `make_nas_volume.py`; `.env: IMAGERY_NAS_*`; `geoint.env: GEOINT_MOSAIC_SMB_SERVER` |

Values that carry **this server's own address** are rewritten automatically by `env_split.py` (`@@HOST_IP@@`): `processing.env` (`PGHOST`, `DB_HOST`, `PROC_ALLOWED_DB_HOSTS`),
`.env` (`VITE_NIGHTLIGHT_URL`, `VITE_SATELLITE_IMAGERY_URL`, `SNSF_SSO_GEOINT_URL`), `geoint.env` (`GEOINT_HOST`, `GEOINT_SSO_*`).
`APP_HOST_CIDR` (root `.env`) is the lan network Docker picks for `fc-shadow_lan`; `stack.sh wire` adds the right `pg_hba` line for whatever range the new server gets.

## 5. Cut-over (two servers must never run the same crawlers)
The same social/X/Telegram logins on two servers at once get accounts banned and write every row twice.
1. Install and test the new server first (steps above) **with the crawlers stopped** (`docker stop` the lanes, or do not run `stack.sh up crawlers`), or simply with separate accounts.
2. When you switch: on Chaisvr stop our own lanes `bash deploy/stack.sh down crawlers scheduler gtm` (this stops only the V.2 containers named `fc-*`).
3. On the new server `bash deploy/stack.sh up crawlers` and `bash fortress.sh processing up`.
4. Keep exactly **one** `processing/feeds.yaml` scheduler and **one** `gtm` supervisor in the whole network.

## 6. What to expect / checks
- `docker ps` shows `fc-shadow-*`, `fc-preproc-*`, `fc-control-*`, `fc-adsb-diode-*`, `fortress-egress-*`, `fc-dbgate-*`, `fc-tiles-*`, `fc-nightlight-*`, `fc-weather-*`, GeoInt `geoint-*`.
- App: `curl -s -o /dev/null -w '%{http_code}\n' http://<HOST_IP>:8301/` → 200; backend health `docker exec fc-shadow-backend-1 python -c "import urllib.request as u;print(u.urlopen('http://localhost:8300/health').status)"`; sign in with the admin made in step 8 (`AUTH_BOOTSTRAP_ADMIN_*` in `backend/.env`, e-mail `AUTH_BOOTSTRAP_ADMIN_EMAIL` or `admin@fortress.local`).
- Indices: `GET _cat/indices` on app-os → `full-articles-v1`, `social-posts`, `satp-v1`. Recall check and memory figures: `docs/v2/RUNBOOK_monitoring_pipeline.md`.
- Crawlers fill the landing DB from the first hour (`stack.sh verify` prints rows written per DB in 60 s; imagery and factcheck are slow lanes).

## 7. Known issues (read before blaming the install)
- **Frontend bakes addresses at build time** (`VITE_*`). Rebuild it whenever the root `.env` changes (step 6A note).
- `fortress.sh processing up` starts `app-os` again with `processing/compose/app-os-small.yml` (5 GB limit, 2 GB heap) on top of `preproc.yml` (8 GB / 4 GB). Harmless; re-set the k-NN breaker afterwards.
- News is indexed twice: the `preproc` loop and the `index-news-gdelt` feed both write `scraped_articles` (same ids, different checkpoints) — extra embedding load, no duplicates.
- Social/SATP kNN: on OpenSearch 2.19.1 `on_disk` 16x vectors score flat 0.001, so the indices use faiss hnsw fp16. SATP recall drops with size (61/80 at 339k docs); query-time `method_parameters.ef_search=800` gives 76/80 — not sent by the app yet.
- Translation: Gemma is slow, IndicTrans2 handles Indic languages, Google Translate in the router needs Node.js (not in the image), Qwen is not hosted. Details in `docs/v2/RUNBOOK_monitoring_pipeline.md`.
- GeoInt here has no GPU: change detection does not run. Night Light has no scheduler by default.
- `deploy/stack.sh` parts `factcheck`, `scheduler`, `evg` start only when named.
- GTM needs its bge-m3 model offline (`GDELT_Topic_Metrics_Pipeline/assets/hf_cache`): unpack the optional tar, or download once with internet (`HF_HUB_CACHE=$FORTRESS_ROOT/GDELT_Topic_Metrics_Pipeline/assets/hf_cache huggingface-cli download BAAI/bge-m3`), then check with `cd $FORTRESS_ROOT/GDELT_Topic_Metrics_Pipeline && ./gtm.sh doctor` (after `stack.sh up gtm` has built its venv).
- **Two files could not be exported** (mode 600, owned by the crawler container user): `news-live-copy/website-scraper/config/keywords.json` and `urls.json` (the trusted-sites scraper's keyword and URL lists). Copy them yourself from Chaisvr with sudo, e.g. `sudo tar -C <ROOT>/news-live-copy/website-scraper/config -cf - keywords.json urls.json | ssh <new> 'tar -C <ROOT>/news-live-copy/website-scraper/config -xf -'`, then `chown` to `SOCIAL_LIVE_UID:GID` (step 4). Without them that scraper has nothing to crawl.
- Browser logins in the profiles zip were copied while crawlers ran; if one is refused, log in again on the new server (`save_session.py` in the crawler folder).
- **Change the bootstrap admin password.** The first admin (`AUTH_BOOTSTRAP_ADMIN_*` in `backend/.env`) and the shadow-stack login were created with a weak, guessable password. Sign in once, change it in User Management, then replace the value in `backend/.env`. Do this before the server is reachable by anyone else.
- Some crawler sources still contain DB logins of the **old production** servers as examples (`social-media` user, hosts :13366). They are blanked in this repo (`<redacted>`), but the logins themselves were visible in old copies of those files: rotate them (section 10).
- `DRY_RUN=1 bash deploy/stack.sh up` prints what each part would do and runs no script that changes anything (it only needs the Docker group). It is a plan, not a test of the images.
- Tests that fail on a clean checkout too (nothing to do with the install): 3 in `social_media_service/modules/social/tests` (`test_opensearch.py` x2, `test_session_store.py` x1), 12 Python files that do not compile on 3.10 (three crawler `__init__*.py` files that are really `.env` files, one Night Light tool using 3.12 f-strings).
- CI (`.github/workflows/ci.yml`) runs on GitHub-hosted runners after the first push; it may need fixing before it is green.

## 8. Moving the data (optional)
Without it the new server starts empty: crawlers refill the DBs, indexers rebuild the indices (SATP/social backfill hours, news longer).
With it: `bash deploy/move_data.sh dbdump <folder>` on Chaisvr and `bash deploy/move_data.sh dbrestore <folder>` on the new server (before `stack.sh up`, after `up net landing`),
`bash deploy/move_data.sh folders <user@newhost:/path>` for the crawler folders (that copies their data and sessions too, ~45 GB). Details: `deploy/README.md`. The OpenSearch volume can also be copied; simpler to re-index.

## 9. Stop / roll back
`bash deploy/stack.sh down` stops every V.2 part (volumes are kept). Nothing here touches Chaisvr or any production database; the new server only **reads** the LAN model servers and the NAS.

## 10. Credentials to rotate (names only)
The old repo history (`IITMPravartak-Chai/Fotress_SNSF`) contains an old `backend/.env` DSN and DB passwords in a few old files, and `backend/app/ingestion/migrate_linkedin_gap.py` once held a source-DB login (now read from `LINKEDIN_GAP_SRC_*`).
Treat as exposed and rotate when convenient: the DB logins behind those, the shared `app_service` password (it is used by the backend, the ADS-B URL and a client on another host: rotate together),
`GITHUB_TOKEN` (root `.env`, use a fine-grained read-only token), the Social-Monitoring shared account (`VITE_SOCIAL_APP_*`, its password is visible in the page's JS by design), and the Telegram/X sessions if the zip was copied insecurely.
Production DB logins for `social-media` (hosts :13366) appeared in the old crawler code (comments and a DSN); they are removed from this repo but rotate them with the rest.
Delete `~/handoff` and the zips from every machine when the install is done. On the old server, delete the leftover work folders `<ROOT>/_export/*` and `<ROOT>/_scratch_verify` once the push is checked.

## 11. Repo map
`backend/` FastAPI apps (news, social, summarizer, S2 grid, ADS-B, unified chat, …) · `src/` React frontend · `collectors/` crawler lanes (`lanes/`), kit, deploy/compose + server/*.yml, secrets generators ·
`processing/` feeds.yaml, jobs, translate, gtm, evg, trending, social_analytics, tools · `appside/` indexer + OpenSearch bundle · `infra/` egress, monitoring, db grants · `apps/` GeoInt overlay, factcheck ·
`deploy/` this install tooling (`stack.sh`, `env_collect/env_split`, `images.sh`, `siblings.sh`, `fresh_db_roles.sh`, `preflight.sh`, `export_repo.py`, `make_prod_zip.py`, `move_data.sh`) ·
`external/` code of the crawler/app folders that sit beside the repo (copied by `siblings.sh`) · `docs/` architecture (`docs/v2/v2-architecture.html`, `v2-code-map.html`) and runbooks.
