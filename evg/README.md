# EVG with all trained models hosted (no local models)

Built 2026-12-10. This package runs the EVG pipeline on **any server without a GPU, torch, transformers or model weights**.
Every trained model runs on the model server **http://10.10.180.68:8400** (host chai-tower-02). Gemma stays on its own servers.

## What is in here
```
env/evg.env                      settings + tokens (SECRET: DB password, Gemma keys, model-server key)  -> keep chmod 600
run_evg.sh                       loads env/evg.env and starts the EVG worker (live tick by default)
requirements.txt                 CPU-only Python packages (no torch/transformers/gliner)
evg_worker/                      EVG tick, stages, DB code (reads/writes landing_news on the Chaisvr landing DB)
Topic_Modelling_Event_Grouping/  pipeline code + small data files (taxonomy, geonames, ACLED, severity tables) + teacher/ and vendor/pipe/ (the Gemma helper code). NO model weights.
reference/s2.py                  S2 grid helper
HOSTED_MODELS_ENDPOINTS_AND_ENV.md  ALL endpoints (request/response), env tables, file list, troubleshooting (read this first)
```

## Set up and run
```
python3.12 -m venv venv && . venv/bin/activate
pip install -r requirements.txt
chmod 600 env/evg.env
curl http://10.10.180.68:8400/health                       # must answer {"status":"ok", ... "loaded":[...]}
PYTHON=$PWD/venv/bin/python ./run_evg.sh --from 2026-12-10T09:00 --to 2026-12-10T09:30 --cap 25 --no-gemma   # one slice, smoke test
PYTHON=$PWD/venv/bin/python ./run_evg.sh                    # live tick (every :00/:30 + 3 min)
```

## What this server must be able to reach
| Target | Address | Used for |
|---|---|---|
| Model server (all trained models) | http://10.10.180.68:8400 | segmenter, BGE-M3, T2 classifier, frames, M2, reranker |
| Landing DB gateway (Chaisvr) | 192.168.200.15:15432 | EVG reads `landing_news.raw.*`, writes schema `evg_implementation_testing` |
| Gemma | http://10.10.180.241:30004/v1 and http://192.168.200.29:11650/v1 | review band, hybrid frames (the second endpoint was unreachable on 2026-12-10) |

The model-server port must allow this server's IP (`sudo ufw allow from <this-ip> to any port 8400` on chai-tower-02). The DB gateway
allows only listed client addresses (`DBGATE_ALLOW`) and listed accounts.
The model server speaks plain HTTP: use it on the private network only.

## Important
* **Only ONE EVG tick may write the database.** Stop the live worker on chai-tower-02 (the `evg-live` job of `processing/feeds.yaml`) before you
  start this one, otherwise two writers run against the same schema.
* No local fallback exists in this package. If the model server is down the worker retries for up to 5 minutes per request
  (`MODEL_SERVER_RETRY_WINDOW`) and then fails the slice; the watermark does not advance, so the next tick repeats it.
* The `dyn` stage of `run_daily.py` needs a multi-day history (it skips with fewer observations).
