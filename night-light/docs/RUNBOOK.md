# Runbook

Two groups of services, each with its own compose file and env files:

| Group | Services | Needs | Compose file |
|---|---|---|---|
| internet group | crawler, preprocessing | internet (crawler only), the NAS, the Earthdata credentials (crawler only) | `deploy/docker-compose.crawler-preprocessing.yml` |
| serving group | backend, frontend | the NAS only; **no internet** | `deploy/docker-compose.backend-frontend.yml` |

Both groups must mount the same NAS (`/mnt/satellite_nets_2`): that is how they exchange data and the `_handoff` folder (see `WIRING.md`).
Run every command below from the `deploy/` folder.

## 1. First setup

```bash
cd deploy
# internet group
cp env/ingest.env.example        env/ingest.env          # host user ids, optional path overrides
cp env/crawler.env.example       env/crawler.env         # NASA Earthdata token or username + password
cp env/preprocessing.env.example env/preprocessing.env
chmod 600 env/crawler.env
# serving group
cp env/serve.env.example         env/serve.env           # host user ids, published port
```

Fill in `env/crawler.env`. No credentials are needed anywhere else. Check the user ids with `id -u` and `id -g`.

## 2. Build the images where the internet is, ship them to the serving group

The serving group cannot download Python packages or base images, so its images are built on the internet group's server and copied over.

```bash
# on the server with internet
docker compose -f docker-compose.crawler-preprocessing.yml --env-file env/ingest.env build
docker compose -f docker-compose.backend-frontend.yml     --env-file env/serve.env   build
docker save nightlight-backend:latest nightlight-frontend:latest | gzip > nightlight-serve-images.tar.gz
# copy nightlight-serve-images.tar.gz to the server without internet (scp, USB, NAS), then there:
gunzip -c nightlight-serve-images.tar.gz | docker load
```

## 3. Start

```bash
# internet group
docker compose -f docker-compose.crawler-preprocessing.yml --env-file env/ingest.env up -d
# serving group (images are already loaded: no build)
docker compose -f docker-compose.backend-frontend.yml --env-file env/serve.env up -d --no-build
```

Open `http://<serving-server>:8099`. Start order does not matter: the services only meet through the NAS.

## 4. Day to day

```bash
docker compose -f docker-compose.crawler-preprocessing.yml --env-file env/ingest.env ps
docker compose -f docker-compose.crawler-preprocessing.yml --env-file env/ingest.env logs -f --tail=100 crawler
docker compose -f docker-compose.crawler-preprocessing.yml --env-file env/ingest.env logs -f --tail=100 preprocessing
docker compose -f docker-compose.backend-frontend.yml --env-file env/serve.env logs -f --tail=100 backend
curl -fsS localhost:8099/health
curl -fsS localhost:8099/api/v1/auto-pipeline/status | python3 -m json.tool | head -60    # shows the `services` block: alive, stage, last result
```

The UI's Data Hub shows the same status; its Run now / Stop / enable buttons send requests to the services through `_handoff/control`.

Look at the hand-off folder directly:

```bash
H=/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data/_handoff
ls $H/ready $H/processed          # one file per night
cat $H/state/crawler.json         # heartbeat, running / stage, log tail
cat $H/state/preprocessing.json
python3 -m json.tool $H/state/crawler/auto_pipeline_config.json | head -50        # the original manager's state: night_state, last_status, active_run, manual_stops
tail -50 $H/state/crawler/auto_pipeline.log $H/state/preprocessing/auto_pipeline.log
ls $H/state/crawler/pipeline_runs $H/state/preprocessing/pipeline_runs            # full command output per night and step
```

## 5. Common tasks

| Task | How |
|---|---|
| Re-download / re-process a night now | UI: Run now (the API takes an optional date). Or: `docker compose -f docker-compose.crawler-preprocessing.yml --env-file env/ingest.env exec crawler python -c "from nightlight_shared import handoff as h; h.post_request('run','crawler',night='2026-12-08')"` |
| Re-process a night that is already downloaded | same command with target `'preprocessing'` instead of `'crawler'` (its heavy steps are forced) |
| Pause the daily download / processing | UI toggle (it is kept in each service's state file) |
| Why a toggle from `*_ENABLED` has no effect | the variable only sets the value when the state file is first created; afterwards the UI switch (stored in `$H/state/<service>/auto_pipeline_config.json`) wins. Post a `toggle` request to change it |
| Change the daily time | `schedule_hour_ist` in `$H/state/crawler/auto_pipeline_config.json` (stop the crawler first), as before it is the original setting |
| Update the code | rebuild the images (step 2), `docker compose ... up -d` |
| Stop everything | `docker compose -f <file> --env-file <env> down` (data, outputs and the NAS are untouched) |

## 6. Troubleshooting

| Symptom | Check |
|---|---|
| UI shows "crawler service has not started" | `docker compose ... ps` in the internet group; `cat $H/state/crawler.json`; is the NAS mounted on both groups at the same path? |
| UI shows "not responding" | the container is up but stuck, or the NAS is slow: `docker compose ... logs crawler` |
| A night never appears | `ls $H/ready`; if missing, read `$H/state/crawler/pipeline_runs/<night>_download.log` (credentials, NASA publishing delay: the 6 h archive lag) |
| A night is ready but not processed | `tail $H/state/preprocessing/auto_pipeline.log`; the step output is in `$H/state/preprocessing/pipeline_runs/<night>_*.log`; a failed run stays as `active_run` and is retried after one hour (or use Run now after fixing the cause) |
| Night processed but not in the UI | `cat $H/processed/<night>.json` (status must be `ok` / `partial`); the backend registers it within 30 s; its log lines start with `[NIGHT-STORE]`, `Map cache pre-build` and `[VERIFY]` |
| Containers refuse to start | the NAS is not mounted (by design: nothing is written to local disk) |

## 7. Tests (run before shipping a change)

```bash
cd ..                                              # the repository root
python -m pytest tests -q                          # service isolation + verbatim-copy checks
(cd shared        && python -m pytest tests -q)
(cd crawler       && python -m pytest tests -q && PYTHONPATH=service python -m pytest service/tests -q)
(cd preprocessing && python -m pytest tests -q)
(cd backend       && python -m pytest tests -q && PYTHONPATH=service python -m pytest service/tests -q)
```

The tests need the packages of `crawler/`, `preprocessing/` and `backend/requirements.txt` (the backend's file is the superset). No network and no NAS are used.
