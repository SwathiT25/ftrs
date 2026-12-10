"""Lightweight FastAPI microservice for Multilingual Social Sentiment
using cardiffnlp/twitter-xlm-roberta-base-sentiment.

Defaults to CPU so it never contends with shared GPU VRAM (override with SENTIMENT_DEVICE=cuda:0).

Run locally:
    uvicorn sentiment_server:app --host 0.0.0.0 --port 8792
"""
from __future__ import annotations

import os
import time
from typing import List, Optional

import torch
import torch.nn.functional as F
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from transformers import AutoModelForSequenceClassification, AutoTokenizer

MODEL_ID = os.getenv("SENTIMENT_MODEL_ID", "cardiffnlp/twitter-xlm-roberta-base-sentiment")
DEVICE_NAME = os.getenv("SENTIMENT_DEVICE", "cpu")
MAX_LENGTH = int(os.getenv("SENTIMENT_MAX_LENGTH", "256"))
BATCH_SIZE = int(os.getenv("SENTIMENT_BATCH_SIZE", "32"))

app = FastAPI(title="Fortress Social Sentiment (XLM-RoBERTa)", version="1.0.0")
_tokenizer = None
_model = None
_device = None
_started_at = time.time()
_requests = 0
_texts = 0

LABELS = ("negative", "neutral", "positive")


def _load_model():
    global _tokenizer, _model, _device
    if _model is not None:
        return _tokenizer, _model, _device
    _device = torch.device(DEVICE_NAME if (DEVICE_NAME == "cpu" or torch.cuda.is_available()) else "cpu")
    local_only = os.getenv("HF_HUB_OFFLINE", "1").strip().lower() in ("1", "true", "yes")
    try:
        _tokenizer = AutoTokenizer.from_pretrained(MODEL_ID, local_files_only=local_only)
        _model = AutoModelForSequenceClassification.from_pretrained(MODEL_ID, local_files_only=local_only)
    except Exception:
        _tokenizer = AutoTokenizer.from_pretrained(MODEL_ID)
        _model = AutoModelForSequenceClassification.from_pretrained(MODEL_ID)
    _model.to(_device)
    _model.eval()
    return _tokenizer, _model, _device


class SentimentRequest(BaseModel):
    text: Optional[str] = None
    texts: Optional[List[str]] = None


@app.on_event("startup")
def _startup():
    _load_model()


@app.get("/health")
def health():
    return {
        "status": "ok",
        "model": MODEL_ID,
        "device": str(_device or DEVICE_NAME),
        "uptime_s": int(time.time() - _started_at),
        "requests": _requests,
        "texts": _texts,
    }


@app.post("/v1/sentiment")
def score_sentiment(req: SentimentRequest):
    global _requests, _texts
    items = req.texts if req.texts is not None else ([req.text] if req.text is not None else [])
    if not items:
        raise HTTPException(status_code=400, detail="Provide 'text' or non-empty 'texts'.")

    tokenizer, model, device = _load_model()
    results = []
    with torch.no_grad():
        for i in range(0, len(items), BATCH_SIZE):
            batch = [(t or "").strip()[:1000] for t in items[i : i + BATCH_SIZE]]
            enc = tokenizer(
                batch,
                padding=True,
                truncation=True,
                max_length=MAX_LENGTH,
                return_tensors="pt",
            ).to(device)
            logits = model(**enc).logits
            probs = F.softmax(logits, dim=-1).cpu().tolist()
            for p in probs:
                neg, neu, pos = float(p[0]), float(p[1]), float(p[2])
                tone_score = round(pos - neg, 4)
                top_idx = int(max(range(3), key=lambda idx: p[idx]))
                results.append(
                    {
                        "label": LABELS[top_idx],
                        "tone_score": tone_score,
                        "confidence": round(float(p[top_idx]), 4),
                        "scores": {
                            "negative": round(neg, 4),
                            "neutral": round(neu, 4),
                            "positive": round(pos, 4),
                        },
                    }
                )

    _requests += 1
    _texts += len(items)
    return {"model": MODEL_ID, "results": results}
