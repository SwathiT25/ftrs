"""Fail fast, with one clear line, when the EVG model dependencies are not usable. Run before every evg-tick (see processing/feeds.yaml).

Why: on 2026-12-07 the live tick lost its MODEL_SERVER_KEY, got HTTP 401 from /v1/embed and retried a whole slice 44 times in a row
(15 min apart) before anyone noticed. A 401/403 is a configuration error, not an outage: stop immediately and say so.

  python preflight_models.py            exit 0 = ready, 2 = not ready (reason on stderr), nothing secret is printed
Env: MODEL_SERVER_URL, MODEL_SERVER_KEY (as serving/client.py); GEMMA_ENDPOINTS (comma list, optional check) ; PREFLIGHT_TIMEOUT (s, default 15)
"""
from __future__ import annotations

import os
import sys

import requests

T = float(os.environ.get("PREFLIGHT_TIMEOUT", "15"))


def check_model_server(url: str, key: str) -> str | None:
    if not url:
        return "MODEL_SERVER_URL is not set"
    try:
        h = requests.get(url.rstrip("/") + "/health", timeout=T)
    except requests.RequestException as e:
        return f"model server {url} unreachable: {type(e).__name__}"
    if h.status_code != 200:
        return f"model server {url} /health returned HTTP {h.status_code}"
    if not key:
        return "MODEL_SERVER_KEY is not set (the server answers 401 without it)"
    try:   # authenticated, cheapest real call: embed one short text
        r = requests.post(url.rstrip("/") + "/v1/embed", json={"texts": ["preflight"], "max_len": 16, "token_budget": 64},
                          headers={"X-API-Key": key}, timeout=T * 4)
    except requests.RequestException as e:
        return f"model server {url} /v1/embed failed: {type(e).__name__}"
    if r.status_code in (401, 403):
        return f"model server rejected MODEL_SERVER_KEY (HTTP {r.status_code}): fix the key, do not retry"
    if r.status_code != 200:
        return f"model server /v1/embed returned HTTP {r.status_code}"
    return None


def check_gemma(endpoints: str) -> str | None:
    for ep in [e.strip() for e in endpoints.split(",") if e.strip()]:
        base = ep.rstrip("/")
        try:
            r = requests.get(base + ("/models" if base.endswith("/v1") else "/v1/models"), timeout=T)
        except requests.RequestException as e:
            return f"Gemma endpoint {ep} unreachable: {type(e).__name__}"
        if r.status_code >= 500:
            return f"Gemma endpoint {ep} returned HTTP {r.status_code}"
    return None


def main() -> int:
    problems = [p for p in (check_model_server(os.environ.get("MODEL_SERVER_URL", ""), os.environ.get("MODEL_SERVER_KEY", "")),
                            check_gemma(os.environ.get("GEMMA_ENDPOINTS", ""))) if p]
    for p in problems:
        print(f"preflight FAILED: {p}", file=sys.stderr)
    if not problems:
        print("preflight ok: model server + Gemma ready")
    return 2 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
