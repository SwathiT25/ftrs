"""Turn GLiNER span predictions into an ActorFrame-like dict: {date, initiators[{name,location,score}], targets[...]} (all names verbatim spans of the item text)."""
import re
from eval.frame_score import norm


def _dedupe(spans):
    """same normalised text -> keep best score; a span contained in another (same role) is dropped unless it scores higher"""
    best = {}
    for s in spans:
        k = norm(s["text"])
        if k not in best or s["score"] > best[k]["score"]:
            best[k] = s
    out = sorted(best.values(), key=lambda s: -s["score"])
    keep = []
    for s in out:
        ks = norm(s["text"])
        if any(ks != norm(o["text"]) and ks in norm(o["text"]) and o["score"] >= s["score"] - 0.15 for o in out if o is not s):
            continue
        keep.append(s)
    return keep


def assemble(spans, body_start=0, th_i=0.5, th_t=0.5, th_d=0.5, max_i=3, max_t=3, labels=("initiator", "target", "location", "date"), lab_map=None):
    """spans: [{start,end,text,label,score}] over the full model input; spans that start before body_start (the headline/summary prefix) are ignored."""
    lm = lab_map or {}
    sp = [{**s, "label": lm.get(s["label"], s["label"])} for s in spans if s["start"] >= body_start]
    by = {l: [s for s in sp if s["label"] == l] for l in labels}
    ini = [s for s in _dedupe(by["initiator"]) if s["score"] >= th_i][:max_i]
    ini_keys = {norm(s["text"]) for s in ini}
    tar = [s for s in _dedupe(by["target"]) if s["score"] >= th_t and norm(s["text"]) not in ini_keys][:max_t]
    dts = [s for s in sorted(by["date"], key=lambda s: -s["score"]) if s["score"] >= th_d]
    return {"date": dts[0]["text"] if dts else None,
            "date_score": dts[0]["score"] if dts else None,
            "initiators": [{"name": s["text"], "location": None, "score": round(s["score"], 3), "start": s["start"], "end": s["end"]} for s in ini],
            "targets": [{"name": s["text"], "location": None, "score": round(s["score"], 3), "start": s["start"], "end": s["end"]} for s in tar],
            "locations": [{"name": s["text"], "score": round(s["score"], 3), "start": s["start"], "end": s["end"]} for s in _dedupe(by["location"])]}
