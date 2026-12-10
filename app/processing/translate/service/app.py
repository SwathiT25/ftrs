"""The :8048 translation service the news and social translation workers call (POST /translate).

It is the Fotress translator engine (backend/translator_backend/engine: language routing, IndicTrans2 / Gemma / Qwen chain, circuit
breaker) behind the small HTTP contract the workers' client already speaks (processing/translate/worker/translate_client.py):

  POST /translate  {"text": "...", "source_lang": "auto", "target_lang": "en"}
                -> {"translated_text", "detected_language", "model_used", "latency_ms", ...}
  GET  /health     {"status": "ok"|"degraded", "models": {...}}

No auth (it only listens on the processing zone's private network); no Redis unless TRANSLATE_REDIS_URL is set.
Run:  PYTHONPATH=<repo>/backend uvicorn app:app --host 0.0.0.0 --port 8048     (the container does this)
"""
from __future__ import annotations

import contextlib
import logging

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from translator_backend.engine.models.registry import registry
from translator_backend.engine.pipeline import translator_pipeline

log = logging.getLogger("translate-service")


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    # Same startup as Fotress translator_backend/main.py: without load_all() the registry is empty and every call is a 502.
    registry.load_all()
    log.info("translator registry loaded")
    yield


app = FastAPI(title="translate-service", docs_url=None, redoc_url=None, lifespan=lifespan)


class Req(BaseModel):
    text: str = Field(min_length=1, max_length=60_000)
    source_lang: str = "auto"
    target_lang: str = "en"


@app.post("/translate")
async def translate(r: Req) -> dict:
    try:
        res = await translator_pipeline.translate(r.text, r.source_lang or "auto", r.target_lang or "en")
    except Exception as e:  # noqa: BLE001  one bad row must not look like a crash to the worker: 502 = retry/skip
        log.warning("translation failed: %s", e)
        raise HTTPException(status_code=502, detail={"error": "translation_failed", "detail": str(e)[:300]}) from e
    return res.model_dump()


@app.get("/health")
async def health() -> dict:
    snap = await registry.health_snapshot()
    return {"status": "ok" if any(snap.values()) else "degraded", "models": snap}
