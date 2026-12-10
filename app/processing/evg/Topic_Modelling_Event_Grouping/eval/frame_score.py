"""Frame scoring with the semantics of news_split_pipeline/frame_metrics.py (copied: that file runs as a script on import).
same_text / match_actors / score_pair / aggregate are verbatim copies; domain fields are ignored here (pred domains = []).
score_dev(preds) scores {item_uid: frame dict} against the Claude blind frame references of the dev set (store/refs_dev.parquet).
Label: Claude-verified reference, NOT human-validated."""
import json, re, sys, collections, unicodedata, pathlib
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config


def norm(s: str) -> str:                      # copy of validators.norm
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = s.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'").replace("…", "...")
    s = re.sub(r"\[s\d+\]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"^(\.\.\.|\s)+", "", s)
    return s.rstrip(".… ")


def jacc(a, b):
    return len(a & b) / len(a | b) if a | b else 0.0


def empty(t):
    return t is None or norm(str(t)) in {"", "null", "none", "n/a"}


def tok(s):
    return set(re.findall(r"\w+", norm(s))) - {"the", "of", "and", "a", "an", "in", "for"}


def same_text(a, b):
    if empty(a) or empty(b):
        return False
    na, nb = norm(a), norm(b)
    if na in nb or nb in na:
        return True
    ta, tb = tok(a), tok(b)
    return bool(ta and tb) and len(ta & tb) / len(ta | tb) >= 0.6


def match_actors(pred, ref):
    used, pairs = set(), []
    for p in pred:
        for j, r in enumerate(ref):
            if j not in used and same_text(p["name"], r["name"]):
                used.add(j); pairs.append((p, r)); break
    pm = {id(p) for p, _ in pairs}
    return pairs, [p for p in pred if id(p) not in pm], [r for j, r in enumerate(ref) if j not in used]


def score_pair(pred, ref):
    m = {}
    pd_, rd_ = pred.get("date"), ref.get("date")
    m["date_correct"] = (empty(pd_) and empty(rd_)) or same_text(pd_, rd_)
    m["date_pred"] = not empty(pd_); m["date_ref"] = not empty(rd_); m["date_tp"] = m["date_pred"] and m["date_ref"] and same_text(pd_, rd_)
    for role in ("initiators", "targets"):
        P, R = pred.get(role) or [], ref.get(role) or []
        pairs, fp, fn = match_actors(P, R)
        m[f"{role}_tp"], m[f"{role}_fp"], m[f"{role}_fn"] = len(pairs), len(fp), len(fn)
        lp = [(p, r) for p, r in pairs if not empty(r.get("location"))]
        m[f"{role}_loc_ref"] = len(lp); m[f"{role}_loc_hit"] = sum(1 for p, r in lp if same_text(p.get("location"), r.get("location")))
        lq = [(p, r) for p, r in pairs if not empty(p.get("location"))]
        m[f"{role}_loc_pred"] = len(lq); m[f"{role}_loc_ok"] = sum(1 for p, r in lq if same_text(p.get("location"), r.get("location")))
    m["frame_exact"] = (m["date_correct"] and m["initiators_fp"] == 0 and m["initiators_fn"] == 0 and m["targets_fp"] == 0 and m["targets_fn"] == 0
                        and m["initiators_loc_hit"] == m["initiators_loc_ref"] and m["targets_loc_hit"] == m["targets_loc_ref"])
    return m


def prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    f = 2 * p * r / (p + r) if p and r else (0.0 if p is not None and r is not None else None)
    return {"precision": None if p is None else round(p, 3), "recall": None if r is None else round(r, 3), "f1": None if f is None else round(f, 3)}


def aggregate(rows):
    A = collections.Counter()
    for m in rows:
        for k, v in m.items():
            A[k] += float(v)
    n = len(rows)
    res = {"n_items": n}
    if not n:
        return res
    res["date_accuracy"] = round(A["date_correct"] / n, 3)
    res["date"] = prf(A["date_tp"], A["date_pred"] - A["date_tp"], A["date_ref"] - A["date_tp"])
    for role in ("initiators", "targets"):
        res[role] = prf(A[f"{role}_tp"], A[f"{role}_fp"], A[f"{role}_fn"])
        res[f"{role}_location"] = {"recall_on_matched": round(A[f"{role}_loc_hit"] / A[f"{role}_loc_ref"], 3) if A[f"{role}_loc_ref"] else None,
                                   "precision_on_matched": round(A[f"{role}_loc_ok"] / A[f"{role}_loc_pred"], 3) if A[f"{role}_loc_pred"] else None,
                                   "n_ref_locations": int(A[f"{role}_loc_ref"])}
    res["frame_fully_correct"] = round(A["frame_exact"] / n, 3)
    return res


def grounding_violations(frame, text):
    """actor names and the date text must be verbatim (normalised) spans of the item text; locations may also come via demonym."""
    nt = norm(text); bad = []
    for role in ("initiators", "targets"):
        for a in frame.get(role) or []:
            if norm(a["name"]) not in nt:
                bad.append((role, a["name"]))
    d = frame.get("date")
    if d and norm(d) not in nt:
        bad.append(("date", d))
    return bad


def _ref(frame_json):
    f = json.loads(frame_json)
    return {"date": f.get("date"), "initiators": f.get("initiators") or [], "targets": f.get("targets") or []}


def score_dev(preds, refs_path=None, reviewer="opus"):
    """preds: {item_uid: {'date': str|None, 'initiators': [{'name','location'}], 'targets': [...]}} -> aggregate dict (matched dev items only)."""
    R = pd.read_parquet(refs_path or config.STORE / "refs_dev.parquet")
    R = R[R.item_uid.notna() & R[f"{reviewer}_frame"].notna()]
    rows = [score_pair(preds.get(r.item_uid) or {"initiators": [], "targets": [], "date": None}, _ref(getattr(r, f"{reviewer}_frame"))) for r in R.itertuples()]
    return aggregate(rows)


def ref_vs_ref():
    """human-like ceiling: sonnet scored against opus on the same items"""
    R = pd.read_parquet(config.STORE / "refs_dev.parquet"); R = R[R.item_uid.notna() & R.opus_frame.notna() & R.sonnet_frame.notna()]
    return aggregate([score_pair(_ref(r.sonnet_frame), _ref(r.opus_frame)) for r in R.itertuples()])


def gemma_dev():
    """Gemma's own frames scored the same way (sanity check: should reproduce frame_metrics ~ init F1 .76, date .75, target .53)"""
    I = pd.read_parquet(config.STORE / "items.parquet"); I = I[(I.set == "dev") & I.frame.notna()]
    preds = {}
    for r in I.itertuples():
        f = json.loads(r.frame)
        preds[r.item_uid] = {"date": (f.get("date") or {}).get("text") if f.get("date") else None, "initiators": f.get("initiators", []), "targets": f.get("targets", [])}
    return score_dev(preds)


if __name__ == "__main__":
    print("Gemma vs opus:", json.dumps(gemma_dev()))
    print("sonnet vs opus:", json.dumps(ref_vs_ref()))
