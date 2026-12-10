# Production = the GPU server: how V.2 runs there

Status: plan, 05/12. Proven piece by piece on Chaisvr (one server, same compose files). Nothing here has run on the GPU
server yet; access comes from the lead.

## 1. The rule: data flows one way

```
 internet ──> CRAWLER ZONE ──writes──> LANDING DB (one per lane) <──reads/writes own schema── PROCESSING ZONE (GPU)
                                            │
                                            └──reads (SELECT only)──> APP ZONE (backend + frontend, no internet) ──> analysts
```

- **One database per lane, no separate "processed" copy** (lead, 05/12). Processing writes back into the landing DB, but
  only into its own schema (`evg_implementation_testing`, `tmc`), as its own role. Crawlers never see those schemas; the
  app reads them as `app_service` with SELECT only.
- The app asks the crawler zone for things ("crawl this site", "photo of this aircraft") only through rows in
  `control.*` (see `CONTROL_CHANNEL.md`). No zone connects into another.

## 2. Three zones on one host

| Zone | Docker network | Route out | Runs | Compose |
|---|---|---|---|---|
| Crawler | `crawler` 172.30.0.0/24, internal | only via the gateway (squid allowlists per lane, unbound DNS) | 4 lane collectors, relays, Night Light fetch | `crawler.yml`, `control-relay.yml`, `nightlight.yml`, `infra/egress` |
| Landing DB | on `crawler`, `fc-processing`, `lan` | none | `landing-pg` (landing_news / social / flight / imagery) | `compose.yaml` (profile app) |
| Processing (GPU) | `fc-processing` 172.32.0.0/24, internal | **none** | EVG worker, topic metrics (tmc), OpenSearch indexer, embedder + reranker, Gemma | `processing/evg/evg.yml`, `preproc.yml` |
| App | `app-internal`, internal | **none** | backend, frontend, tiles, OpenSearch (read) | `compose.yaml` (profile app), `tiles.yml` |

"Separate network" means a Docker network with `internal: true`: containers on it have no default route, so nothing
inside can reach the internet whatever the code tries. The image does not matter (the same image could run in any
zone); the network a container is attached to does. Checked by `check_app_isolation.sh` and `internet_proof.sh`; the
processing zone gets the same check (`docker run --network fc-processing ... curl` must fail).

## 3. The GPU

One GPU host, shared by three consumers, all in the processing zone:

| Consumer | What | Note |
|---|---|---|
| Gemma (LLM) | EVG's teacher / labeller (`GEMMA_ENDPOINTS`) | served locally (vLLM or the team's endpoint) on `fc-processing`; the app chatbot's LLM is left out for now |
| EVG worker | bge-m3, bge-reranker-v2-m3, IndicTrans2, classifier `t2_m2_s1` | `torch 2.14.1` CUDA 13 wheels: needs an NVIDIA driver for CUDA 13 and the NVIDIA container toolkit |
| Embedder (indexer, Social chat) | bge-m3 | can share the EVG worker's copy later; today separate |

Memory per model is not measured yet: the first run on the GPU host records `nvidia-smi` per container and sets
`mem_limit` / `CUDA_VISIBLE_DEVICES` from that (`evg.yml` now says 48 GB RAM, one GPU, as a placeholder).

## 4. The models zip (~25 GB, from Sharan)

Do not run it until the team says so. Placement only:

```
/srv/evg-models/            read-only bind mount -> /models in evg-worker (EVG_MODELS)
  hf/                       HF_HOME: bge-m3, bge-reranker-v2-m3, IndicTrans2 (offline: HF_HUB_OFFLINE=1)
  store/                    Topic_Modelling_Event_Grouping/store/* (linked in by docker-entrypoint.sh)
  mmt_runs/t2_m2_s1/        Multi_model_Training/runs/t2_m2_s1 (classifier backbone)
  geonames/                 Topic_Modelling_Event_Grouping/external/geonames
```

Steps: copy the zip, `sha256sum` against the sender's value, unzip into `/srv/evg-models`, `chmod -R a-w`. If the zip
layout differs, change only `docker-entrypoint.sh` (the links), never the code. Not on the NAS unless the user agrees.

## 5. Deploy order (first time)

1. Host: Docker, NVIDIA toolkit, `nvidia-smi` inside a test container.
2. `git clone` dev-crawler; secrets from the vault into each `*.env` by script (`make_*_env.py`, nothing typed or printed).
3. Gateway: `infra/egress` (squid, unbound). Run `internet_proof.sh`.
4. Landing DB: `compose.yaml --profile app` up `landing-pg`; `control.sql` per lane DB.
5. Crawlers: `--profile crawler`, then relays (`control-relay.yml`). Check each in `CRAWLER_TRACKER.md`.
6. Processing: `processing/evg/make_proc_evg_role.sh`, then `evg-migrate` (schema only), `preproc.yml` (OpenSearch +
   indexer). With models in place and the team's OK: `--profile gpu up -d evg-worker`.
7. App: backend + frontend + tiles. Run `check_app_isolation.sh`.
8. Browser check on every page; the EVG page shows "no runs yet" until the worker has run once.

## 6. Rollback

- Every image is tagged by date before a rebuild (`pre-<change>-<ddmm>`); rollback = run the previous tag.
- Processing writes only its own schema: stop the worker and the app keeps showing the last good data.
  `DROP SCHEMA evg_implementation_testing CASCADE` removes EVG entirely without touching crawler data.
- `.env` files are backed up before any change (`*.bak-<date>`).

## 7. What connects by itself on the production server

- **Satellite (GeoInt):** GeoInt already allows `http://10.10.180.241:8301` (`GEOINT_SSO_SNSF_URLS`) and its SSO checks
  users against production `shaktidb_news`: on the production host the page works with no change by Kavin. Only the
  Chaisvr test address (192.168.200.15:8301) is missing, and that matters only for Chaisvr.
- **Imagery relay (D2):** the SICD feeds first ask their owner (GeoInt) what it already has; on Chaisvr there is no owner
  to ask (and we must not write into Kavin's .26 instance). On production, set the app-side forwarder's owner address to
  GeoInt there and mount the NAS read-only into the imagery collector (`INGEST_IMAGERY_ROOT` = `.../Common_Team/GeoInt/...`,
  `INGEST_ANNOTATIONS_ROOT`, `INGEST_NIGHTLIGHT_ROOT`).
- **LLM, OpenSearch, geocoder, tiles** on 10.10.180.241 / .48: reachable from the production host; on Chaisvr we replaced
  tiles with our own TileServer GL and left the LLM out.
- **NASA (Night Light):** from Chaisvr only CMR and Earthdata Cloud answer; `ladsweb`, `nrt3.modaps` and `urs.earthdata`
  time out (network), which makes searches slow (the downloader retries the LAADS archive listing before using CMR).
  Check these three hosts from the production network; if they also time out, take them off the imagery allowlist so the
  gateway refuses at once instead of letting each try wait 90 s.
- **Port clash:** production already runs Thrisha's Night Light on :8099 and GeoInt on :8096; ours must use other host
  ports (Night Light UI on `NL_PORT`, default 8199) or replace theirs at cut-over.

## 8. Still needed

- GPU server access, OS / driver / GPU model and memory (lead).
- Models zip + checksum (Sharan). Gemma endpoint or weights for local serving.
- Euphoric's Fake News repo: runs as its own service (app shows "not connected" until then).
- Diode decision: a strict diode removes the control channel (CONTROL_CHANNEL.md, "Diode note").
- Team contact address for `PHOTO_CONTACT_EMAIL`.
