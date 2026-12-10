"""Lightweight FastAPI microservice for fastText Language Identification (lid.176.bin).

Run locally:
    LID_MODEL_PATH=/path/to/lid.176.bin uvicorn lid_server:app --host 0.0.0.0 --port 8791
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import List, Optional

import numpy as np
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

# NumPy 2.0+ compatibility guard for fasttext-wheel C-extension
_orig_np_array = np.array


def _compat_np_array(obj, *args, **kwargs):
    if kwargs.get("copy") is False:
        kwargs["copy"] = None
    return _orig_np_array(obj, *args, **kwargs)


np.array = _compat_np_array

import fasttext  # noqa: E402

MODEL_PATH = os.getenv(
    "LID_MODEL_PATH",
    str(Path(__file__).resolve().parent / "models" / "lid.176.bin"),
)

app = FastAPI(title="Fortress fastText LID", version="1.0.0")
_model = None
_started_at = time.time()
_requests = 0
_texts = 0


def _get_model():
    global _model
    if _model is None:
        if not os.path.isfile(MODEL_PATH):
            raise FileNotFoundError(f"fastText model not found at {MODEL_PATH}")
        fasttext.FastText.eprint = lambda x: None
        _model = fasttext.load_model(MODEL_PATH)
    return _model


class LidRequest(BaseModel):
    text: Optional[str] = None
    texts: Optional[List[str]] = None
    k: int = 1


@app.on_event("startup")
def _startup():
    _get_model()


@app.get("/health")
def health():
    return {
        "status": "ok",
        "model": "fasttext-lid.176",
        "model_path": MODEL_PATH,
        "device": "cpu",
        "uptime_s": int(time.time() - _started_at),
        "requests": _requests,
        "texts": _texts,
    }


@app.post("/v1/lid")
def detect_language(req: LidRequest):
    global _requests, _texts
    items = req.texts if req.texts is not None else ([req.text] if req.text is not None else [])
    if not items:
        raise HTTPException(status_code=400, detail="Provide 'text' or non-empty 'texts'.")

    model = _get_model()
    k = max(1, min(req.k, 5))
    results = []
    for raw in items:
        clean = " ".join((raw or "").replace("\n", " ").split())
        if not clean:
            results.append({"language": "unknown", "confidence": 0.0})
            continue
        labels, probs = model.predict(clean, k=k)
        lang = labels[0].replace("__label__", "") if labels else "unknown"
        conf = round(float(probs[0]), 4) if len(probs) else 0.0
        results.append({"language": lang, "confidence": conf})

    _requests += 1
    _texts += len(items)
    return {"results": results}
