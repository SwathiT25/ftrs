import os
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("MKL_NUM_THREADS", "4")
import os, sys, pathlib
os.environ.setdefault("HF_HUB_OFFLINE", "1")
import torch
torch.set_num_threads(4)
from transformers import AutoTokenizer, AutoModelForSequenceClassification
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config


class Linker:
    """actor -> candidate location scorer (DeBERTa cross-encoder trained by ext/train_link.py)"""
    def __init__(self, path=None, device="cuda"):
        path = str(path or config.STORE / "ext_link")
        self.tok = AutoTokenizer.from_pretrained(path)
        self.model = AutoModelForSequenceClassification.from_pretrained(path, dtype=torch.float32).to(device).eval(); self.dev = device

    @torch.no_grad()
    def score(self, actors, xs, bs=64):
        out = []
        for i in range(0, len(xs), bs):
            e = self.tok(actors[i:i + bs], xs[i:i + bs], truncation="only_second", max_length=224, padding=True, return_tensors="pt").to(self.dev)
            with torch.autocast("cuda", dtype=torch.bfloat16):
                out.append(torch.softmax(self.model(**e).logits.float(), -1)[:, 1].cpu())
        return torch.cat(out).tolist() if out else []
