**Full reference (all endpoints, env tables, supported files, troubleshooting): `HOSTED_MODELS_ENDPOINTS_AND_ENV.md`.**

# GTM with hosted models (no local model weights)

Every trained model of this pipeline runs on the model server **http://10.10.180.68:8400** (host chai-tower-02). This server needs no GPU, torch,
transformers, sentence-transformers or safetensors, and no `assets/hf_cache` (2.2 GB) or `assets/heads`.

| Model | Used for | Endpoint (POST JSON, header `X-API-Key`) |
|---|---|---|
| BAAI/bge-m3 (revision 5617a9f6, weights sha256 b5e0ce34..., the same snapshot this package used to ship) | the 8192-token fallback encode of articles with no stored OpenSearch vector | `http://10.10.180.68:8400/v1/embed`  `{"texts":[..],"max_len":8192}` |
| A0r: 5 frozen linear heads (seeds 42-46) over bge-m3 vectors | domain / topic / category / sub-topic probabilities | `http://10.10.180.68:8400/v1/a0/probabilities`  `{"shape":[n,1024],"dtype":"float32","data":<base64>}` |
| the same, end to end from text | convenience: text -> labels | `http://10.10.180.68:8400/v1/a0/classify`  `{"texts":["title\ncontent",..]}` |
| identity | head checksums + encoder revision/digest (recorded in the inference config) | `GET http://10.10.180.68:8400/v1/a0/info` |
| health (no key) | | `GET http://10.10.180.68:8400/health` |

The token is `TMC_MODEL_SERVER_KEY` in `.env` (this zip). Gemma is not used by this pipeline.

## Set up
```
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-hosted.txt
# edit .env: TMC_PG_DSN, TMC_OS_URL / TMC_OS_USER / TMC_OS_PASSWORD (not included), GTM_PRODUCTION stays 0 until cutover
curl http://10.10.180.68:8400/health
python scripts/classify_text.py --selftest        # 3 demo articles through the hosted models
```
`TMC_MODEL_BACKEND=remote` (set in `.env`) switches `tmc/classify/embed.py`, `tmc/classify/a0_model.py`, `tmc/assets.py` and `tmc/classify/input_identity.py` to
the model server (new file `tmc/remote.py`). Set `TMC_MODEL_BACKEND=local` to go back to in-process models (needs the weights and torch again).

## What was checked (2026-12-10)
* Labels and sub-topics identical to the original local code on 5 test articles (category confidence differs by <= 6e-4: GPU float16 batching).
* Head probabilities from the server are bit-identical (max abs diff 0.0) to the package's own `A0Ensemble` on 40 random vectors.
* `inference_config_id` is identical in hosted and local mode (18ec56a3d144...), so existing labels stay under the same configuration.
* The server verifies the heads against this package's `assets/CHECKSUMS.sha256` at load; the client refuses to run if the served digests differ from it.

## Notes
* The model server is plain HTTP on a private network; allow this server's IP on port 8400 (`sudo ufw allow from <ip> to any port 8400` on chai-tower-02).
* If the model server is down the client retries each request for up to 5 minutes (`TMC_MODEL_RETRY_WINDOW_S`), then raises; nothing is written for that batch.
* OpenSearch (stored vectors, the primary embedding source) and PostgreSQL are NOT models and are not hosted by this change. The OpenSearch on chai-tower-02
  (`fc-preproc-app-os-1`) listens on 127.0.0.1:19200 only.
* `tests/` that load the encoder or the heads need `TMC_MODEL_BACKEND=local` and the weights.
* Never share `.env`; it holds the model-server key.
