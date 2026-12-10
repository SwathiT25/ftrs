"""RoleVerifier: DeBERTa-v3 cross-encoder that re-decides the role of every GLiNER initiator/target candidate span.
Input pair: (main event = headline. summary, marked context with <a>mention</a> + GLiNER score hint) -> softmax over (initiator, target, none).
Used by FrameExtractor: raw_spans() -> annotate(raw) stores probabilities per span; frames_from_raw() -> rescore() replaces label+score before assemble()."""
import os, sys, pathlib
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("HF_HUB_OFFLINE", "1")
import torch
torch.set_num_threads(4)
from transformers import AutoTokenizer, AutoModelForSequenceClassification

ROLES = ["initiator", "target", "none"]
WIN = 220


def bucket(x):
    return "none" if x is None else "high" if x >= 0.6 else "mid" if x >= 0.3 else "low"


def candidate_inputs(r):
    """r: raw item dict (text, start, spans) -> [((s,e), event, context)] for every distinct initiator/target span in the body"""
    t, st = r["text"], r["start"]
    event = t[:st].strip() or t[st:st + 300]
    by = {}
    for s in r["spans"]:
        if s["label"] in ("initiator", "target") and s["start"] >= st:
            k = (s["start"], s["end"]); by.setdefault(k, {})[s["label"]] = max(s["score"], by.get(k, {}).get(s["label"], 0))
    out = []
    for (a, b), sc in sorted(by.items()):
        lo, hi = max(st, a - WIN), min(len(t), b + WIN)
        ctx = t[lo:a] + "<a>" + t[a:b] + "</a>" + t[b:hi]
        hint = f"[gliner initiator {bucket(sc.get('initiator'))} target {bucket(sc.get('target'))}] "
        out.append(((a, b), event, hint + ctx))
    return out


class RoleVerifier:
    def __init__(self, path, device="cuda"):
        self.tok = AutoTokenizer.from_pretrained(str(path))
        self.model = AutoModelForSequenceClassification.from_pretrained(str(path), dtype=torch.float32).to(device).eval(); self.dev = device

    @torch.no_grad()
    def probs(self, a, b, bs=64):
        out = []
        for i in range(0, len(a), bs):
            e = self.tok(a[i:i + bs], b[i:i + bs], truncation="longest_first", max_length=256, padding=True, return_tensors="pt").to(self.dev)
            with torch.autocast(self.dev if self.dev != "cpu" else "cpu", dtype=torch.bfloat16):
                out.append(torch.softmax(self.model(**e).logits.float(), -1).cpu())
        return torch.cat(out).tolist() if out else []

    def annotate(self, raw):
        jobs = [(i, k, ev, cx) for i, r in enumerate(raw) for k, ev, cx in candidate_inputs(r)]
        ps = self.probs([j[2] for j in jobs], [j[3] for j in jobs])
        for r in raw:
            r["role"] = {}
        for (i, k, _, _), p in zip(jobs, ps):
            raw[i]["role"][k] = p

    @staticmethod
    def rescore(spans, role, body_start):
        """initiator/target spans get the verifier's best actor role and its probability as score (a 'none' winner keeps a low score)"""
        out = []
        for s in spans:
            p = role.get((s["start"], s["end"])) if s["label"] in ("initiator", "target") else None
            if p is not None:
                lab = "initiator" if p[0] >= p[1] else "target"
                s = {**s, "label": lab, "score": float(max(p[0], p[1])), "gliner_score": s["score"]}
            out.append(s)
        return out
