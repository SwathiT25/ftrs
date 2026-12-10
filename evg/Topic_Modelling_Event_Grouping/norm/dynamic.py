"""Dynamic entities (casualties, weapons, vessels, money, groups, ...): the existing clean M2 GLiNER (t2_m2_s1) with the per-domain label table and per-type thresholds.
Runs on the item text in overlapping windows (M2 context limit), for the item's primary (+secondary) domain labels. No new training."""
import os, sys, json, pathlib
try:
    import torch
    _no_grad = torch.no_grad()
except ImportError:                                  # hosted client server (MODEL_BACKEND=remote): M2 runs on the model server, no torch needed
    torch = None
    def _no_grad(f):
        return f
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import config

M2 = config.MMT / "runs/t2_m2_s1/best"
_model = None
_CFG = {}


def _cfg():
    """label table (domain -> {type code: natural-language label}) and thresholds (tau_type_default, tau_type{code: thr}); read lazily so a remote-backend client never needs the M2 files"""
    if not _CFG:
        _CFG["LABELS"] = json.loads((config.MMT / "data/m2/labels.json").read_text())
        _CFG["THR"] = json.loads((config.MMT / "runs/t8_hybrid/eval/thresholds.json").read_text())
    return _CFG["LABELS"], _CFG["THR"]


def _load():
    global _model
    if _model is None:
        from gliner import GLiNER
        _model = GLiNER.from_pretrained(str(M2)).to("cuda").eval()
    return _model


def _windows(text, words=220, stride=180):
    toks = text.split(" ")
    if len(toks) <= words:
        return [(0, text)]
    out, offs = [], [0]
    for t in toks:
        offs.append(offs[-1] + len(t) + 1)
    i = 0
    while i < len(toks):
        j = min(len(toks), i + words)
        out.append((offs[i], " ".join(toks[i:j])))
        if j == len(toks):
            break
        i += stride
    return out


@_no_grad
def extract(texts, domains, batch=8):
    """texts: list[str]; domains: list[list[str]] (primary first). -> list of list[{type, text, start, end, score, domain}]"""
    if os.environ.get("MODEL_BACKEND", "remote") == "remote":                 # model server (serving/)
        from serving import client
        return client.dynamic_entities(texts, domains, batch=batch)
    LABELS, THR = _cfg()
    m = _load(); lo = min([THR["tau_type_default"]] + list(THR["tau_type"].values()))
    out = [[] for _ in texts]
    jobs = {}
    for i, (t, ds) in enumerate(zip(texts, domains)):
        for d in ds:
            if d in LABELS:
                for off, w in _windows(t):
                    jobs.setdefault(d, []).append((i, off, w))
    for d, lst in jobs.items():
        code_of = {v: k for k, v in LABELS[d].items()}; labs = list(LABELS[d].values())
        for b in range(0, len(lst), batch):
            ch = lst[b:b + batch]
            preds = m.batch_predict_entities([w for _, _, w in ch], labs, threshold=lo, flat_ner=False, multi_label=True, batch_size=batch)
            for (i, off, w), ps in zip(ch, preds):
                for e in ps:
                    code = code_of.get(e["label"])
                    if code is None or e["score"] < THR["tau_type"].get(code, THR["tau_type_default"]):
                        continue
                    out[i].append({"type": code, "text": e["text"].strip(), "start": off + e["start"], "end": off + e["end"], "score": float(e["score"]), "domain": d})
    for i in range(len(out)):                       # drop duplicates from overlapping windows
        seen, keep = set(), []
        for e in sorted(out[i], key=lambda e: -e["score"]):
            key = (e["type"], e["text"].lower())
            if key not in seen:
                seen.add(key); keep.append(e)
        out[i] = sorted(keep, key=lambda e: e["start"])
    return out
