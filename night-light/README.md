# night_light_crawler

The NightLight application split into four services that talk only through files on the NAS (`<DATA_DIR>/_handoff`):

| Service | Job | Internet | Compose file |
|---|---|---|---|
| `crawler` | NASA download (the original scheduler's download half) | yes | `deploy/docker-compose.crawler-preprocessing.yml` |
| `preprocessing` | raw granules to processed layers (the original cycle's processing half) | no | same file |
| `backend` | API, database, map cache, hand-off bridge | no | `deploy/docker-compose.backend-frontend.yml` |
| `frontend` | web UI (nginx) | no | same file |

Crawler + preprocessing run on the server with internet; backend + frontend on the server without. All four share the NAS.
No NAS, `data/`, `outputs/` or database path and no feature code was changed: the scheduler and cycle are the original `auto_pipeline.py`, split in two by `scripts/generate_cycles.py`.

## Quick start

```bash
cd deploy
cp env/ingest.env.example env/ingest.env; cp env/crawler.env.example env/crawler.env; cp env/preprocessing.env.example env/preprocessing.env   # fill in NASA credentials in crawler.env
cp env/serve.env.example env/serve.env
docker compose -f docker-compose.crawler-preprocessing.yml --env-file env/ingest.env up -d --build     # server with internet
docker compose -f docker-compose.backend-frontend.yml --env-file env/serve.env up -d --build          # server without internet
```

## Tests

```bash
pip install -r requirements.txt
python scripts/generate_cycles.py --check
for d in shared crawler preprocessing backend; do PYTHONPATH=shared:$d:$d/service python -m pytest -q $d/tests; done
python -m pytest -q tests
```

## More

- `FOLDER_GUIDE.md`: what every folder and file is.
- `docs/WIRING.md`: how the services connect, the life of one night, failure behaviour.
- `docs/RUNBOOK.md`: setup, shipping images to the server without internet, day-to-day commands, troubleshooting.

Never commit `deploy/env/*.env` or `deploy/test/live*.env` (git-ignored): they hold credentials.
