"""Propaganda span encoder (prop_span_v1), inference only.

A ModernBERT encoder (initialised from the Laya multilingual base) with a linear token-level head over the merged PTC technique classes.
Trimmed from the FNP project's scripts/23_train_span_encoder.py and fnp/llm/propaganda_enc.py: nothing here trains, scores or needs
the datasets. The checkpoint holds every encoder weight, so only Laya's encoder config and tokenizer are read from the base model.
"""
from __future__ import annotations

import functools
import os
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from transformers import AutoTokenizer, ModernBertConfig, ModernBertModel

MODELS = Path(os.environ.get("EDUI_MODELS_DIR", "/models"))
BASE = MODELS / "laya" / "multilingual"                 # encoder/config.json + tokenizer/ (Laya revision e333cb7c)
CKPT = MODELS / "prop_span_v1" / "model.pt"
MAX_LEN = 512
MIN_TOKENS = 12     # shorter texts are reported as too_short (the encoder over-fires on them)
STRONG_P = 0.5      # a span is "strong" if its mean token probability >= max(class threshold, STRONG_P)


class SpanTagger(nn.Module):
    def __init__(self, n_classes: int):
        super().__init__()
        cfg = ModernBertConfig.from_pretrained(str(BASE / "encoder"))
        self.encoder = ModernBertModel(cfg)
        self.drop = nn.Dropout(0.1)
        self.head = nn.Linear(cfg.hidden_size, n_classes)

    def forward(self, ids, mask):
        h = self.encoder(input_ids=ids, attention_mask=mask).last_hidden_state
        return self.head(self.drop(h))


@functools.lru_cache(maxsize=1)
def load():
    # mmap: the 1.2 GB checkpoint is mapped, not copied, so the peak stays near the size of the model itself
    ck = torch.load(CKPT, map_location="cpu", mmap=True)
    classes = list(ck["classes"])
    model = SpanTagger(len(classes))
    model.encoder.load_state_dict(ck["encoder"])
    model.head.load_state_dict(ck["head"])
    model.eval()
    tok = AutoTokenizer.from_pretrained(str(BASE / "tokenizer"))
    thr = [float(x) for x in ck["thr"]]
    del ck
    return model, tok, thr, classes


def _windows(n_tokens: int, size: int, stride: int):
    out, s = [], 0
    while True:
        out.append((s, min(n_tokens, s + size)))
        if s + size >= n_tokens:
            return out
        s += stride


@torch.no_grad()
def _probs(model, tok, text: str, n_classes: int):
    enc = tok(text, add_special_tokens=False, return_offsets_mapping=True)
    ids, offs = enc["input_ids"], enc["offset_mapping"]
    acc = np.zeros((len(ids), n_classes), dtype=np.float32)
    cnt = np.zeros(len(ids), dtype=np.float32)
    for a, b in _windows(len(ids), MAX_LEN - 2, (MAX_LEN - 2) // 2):
        t = [tok.cls_token_id] + ids[a:b] + [tok.sep_token_id]
        x = torch.tensor([t])
        lg = model(x, torch.ones_like(x))
        p = torch.sigmoid(lg.float())[0, 1:1 + (b - a)].cpu().numpy()
        acc[a:b] += p
        cnt[a:b] += 1
    return acc / np.maximum(cnt, 1)[:, None], offs


def _decode(probs, offs, thr, classes):
    spans = []
    for k, c in enumerate(classes):
        on = probs[:, k] >= thr[k]
        i = 0
        while i < len(on):
            if on[i]:
                j = i
                while j + 1 < len(on) and on[j + 1]:
                    j += 1
                spans.append((offs[i][0], offs[j][1], c))
                i = j + 1
            else:
                i += 1
    return spans


def analyse(text: str) -> dict:
    """{spans: [{start, end, technique, confidence, strong}], techniques: {class: max prob}, p_prop, n_tokens, too_short}.
    Offsets are Unicode code points. p_prop is an uncalibrated signal score (highest mean probability among strong spans), None when too short."""
    model, tok, thr, classes = load()
    probs, offs = _probs(model, tok, text, len(classes))
    cidx = {c: i for i, c in enumerate(classes)}
    n_tok = len(offs)
    out = []
    for s, e, t in _decode(probs, offs, thr, classes):
        k = cidx[t]
        while s < len(text) and text[s].isspace():        # snap to whole words, no stray spaces
            s += 1
        while s > 0 and text[s - 1].isalnum() and text[s].isalnum():
            s -= 1
        while e > s and text[e - 1].isspace():
            e -= 1
        while e < len(text) and text[e - 1].isalnum() and text[e].isalnum():
            e += 1
        if e <= s:
            continue
        sel = [i for i, (a, b) in enumerate(offs) if b > s and a < e]
        conf = float(probs[sel, k].mean()) if sel else 0.5
        out.append({"start": s, "end": e, "technique": t, "confidence": conf, "strong": conf >= max(thr[k], STRONG_P)})
    spans = sorted(out, key=lambda x: (x["start"], x["end"]))
    tp = {c: (round(float(probs[:, k].max()), 4) if n_tok else 0.0) for c, k in cidx.items()}
    too_short = n_tok < MIN_TOKENS
    strong = [x["confidence"] for x in spans if x["strong"]]
    return {"spans": spans, "technique_probs": tp, "n_tokens": n_tok, "too_short": too_short,
            "p_prop": None if too_short else round(max(strong, default=0.0), 4)}
