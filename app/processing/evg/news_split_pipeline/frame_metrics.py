"""Score Gemma actor frames + multi-domain tags against the blind Claude frame reviews.
Usage: frame_metrics.py <run_dir>            (e.g. run_v5)
Reference items = frame_blind/ref_items.json (majority Claude segmentation). Each Gemma item is matched to a reference item by
unit overlap (Jaccard >= 0.5). Frame fields are scored on matched pairs only; coverage is reported separately.
Reviewers: sonnet, opus. Gemma is scored against each separately; sonnet-vs-opus gives the human-like ceiling.
Label: Claude-verified, NOT human-validated."""
import json, re, sys, collections, itertools
import pandas as pd
import config
from validators import norm

RUN = sys.argv[1] if len(sys.argv) > 1 else "run_v5"
OUT = config.OUT
ref_items = json.loads((OUT / "frame_blind/ref_items.json").read_text())
idm = json.loads((OUT / "review/id_map.json").read_text())
gem = {r["article_id"]: r for r in json.loads((OUT / RUN / "all_results.json").read_text())}

rev = {"sonnet": {}, "opus": {}}
for r in rev:
    for d in range(1, 10):
        f = OUT / f"frame_out/frame_{r}_D0{d}.json"
        if not f.exists():
            continue
        for x in json.loads(f.read_text()):
            for it in x["items"]:
                rev[r][(x["id"], it["item_id"])] = it


def units(ranges):
    return {u for s, e in ranges for u in range(s, e + 1)}


def jacc(a, b):
    return len(a & b) / len(a | b) if a | b else 0.0


def empty(t):
    return t is None or norm(str(t)) in {"", "null", "none", "n/a"}


def tok(s):
    return set(re.findall(r"\w+", norm(s))) - {"the", "of", "and", "a", "an", "in", "for"}


def same_text(a, b):
    """name/location/date match: normalised containment either way or token Jaccard >= 0.6"""
    if empty(a) or empty(b):
        return False
    na, nb = norm(a), norm(b)
    if na in nb or nb in na:
        return True
    ta, tb = tok(a), tok(b)
    return bool(ta and tb) and len(ta & tb) / len(ta | tb) >= 0.6


def match_actors(pred, ref):
    """greedy one-to-one match of actor dicts by name; returns list of (pred, ref) pairs, unmatched pred, unmatched ref"""
    used, pairs = set(), []
    for p in pred:
        for j, r in enumerate(ref):
            if j not in used and same_text(p["name"], r["name"]):
                used.add(j); pairs.append((p, r)); break
    pm = {id(p) for p, _ in pairs}
    return pairs, [p for p in pred if id(p) not in pm], [r for j, r in enumerate(ref) if j not in used]


def score_pair(pred, ref):
    """pred/ref: dict(date, initiators, targets, domains). returns metric components for one item"""
    m = {}
    pd_, rd_ = pred.get("date"), ref.get("date")
    m["date_correct"] = (empty(pd_) and empty(rd_)) or same_text(pd_, rd_)
    m["date_pred"] = not empty(pd_); m["date_ref"] = not empty(rd_); m["date_tp"] = m["date_pred"] and m["date_ref"] and same_text(pd_, rd_)
    for role in ("initiators", "targets"):
        P, R = pred.get(role) or [], ref.get(role) or []
        pairs, fp, fn = match_actors(P, R)
        m[f"{role}_tp"], m[f"{role}_fp"], m[f"{role}_fn"] = len(pairs), len(fp), len(fn)
        lp = [(p, r) for p, r in pairs if not empty(r.get("location"))]            # matched actors where reference has a location
        m[f"{role}_loc_ref"] = len(lp); m[f"{role}_loc_hit"] = sum(1 for p, r in lp if same_text(p.get("location"), r.get("location")))
        lq = [(p, r) for p, r in pairs if not empty(p.get("location"))]            # matched actors where prediction has a location
        m[f"{role}_loc_pred"] = len(lq); m[f"{role}_loc_ok"] = sum(1 for p, r in lq if same_text(p.get("location"), r.get("location")))
    pdm = [d["domain"] for d in pred.get("domains") or []]
    rdm = [d["domain"] for d in ref.get("domains") or []]
    m["dom_primary_exact"] = bool(pdm and rdm and pdm[0] == rdm[0])
    m["dom_primary_in_ref"] = bool(pdm and pdm[0] in rdm)
    ps, rs = set(pdm), set(rdm)
    m["dom_set_jaccard"] = jacc(ps, rs)
    pa, ra = set(pdm[1:]), set(rdm[1:])
    m["add_tp"], m["add_fp"], m["add_fn"] = len(pa & ra), len(pa - ra), len(ra - pa)
    m["multi_pred"], m["multi_ref"] = len(pdm) > 1, len(rdm) > 1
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
    res["domain_primary_exact"] = round(A["dom_primary_exact"] / n, 3)
    res["domain_primary_in_ref_set"] = round(A["dom_primary_in_ref"] / n, 3)
    res["domain_set_jaccard"] = round(A["dom_set_jaccard"] / n, 3)
    res["additional_domains"] = prf(A["add_tp"], A["add_fp"], A["add_fn"])
    res["multi_domain_rate"] = {"predicted": round(A["multi_pred"] / n, 3), "reference": round(A["multi_ref"] / n, 3)}
    res["frame_fully_correct"] = round(A["frame_exact"] / n, 3)
    return res


def gemma_item_as_pred(it):
    f = it.get("frame") or {}
    doms = [{"domain": d["domain"]} for d in (it.get("domains") or [])]
    return {"date": (f.get("date") or {}).get("text") if f.get("date") else None,
            "initiators": f.get("initiators", []), "targets": f.get("targets", []), "domains": doms}


results, detail = {}, []
ref_keys = {(tid, it["item_id"]): units(it["ranges"]) for tid, lst in ref_items.items() for it in lst}
n_ref = len(ref_keys)
matched = {}                        # (tid, ref_item_id) -> gemma item
for tid, lst in ref_items.items():
    g = gem.get(idm[tid]["article_id"], {})
    gits = [(it, units(it["ranges"])) for it in g.get("items", []) if it.get("frame") is not None]
    used = set()
    for it in lst:
        ru = units(it["ranges"])
        best = max(((jacc(ru, gu), j) for j, (gi, gu) in enumerate(gits) if j not in used), default=(0, None))
        if best[0] >= 0.5:
            used.add(best[1]); matched[(tid, it["item_id"])] = gits[best[1]][0]
results["coverage"] = {"reference_items": n_ref, "matched_to_gemma_item": len(matched), "rate": round(len(matched) / n_ref, 3),
                       "gemma_items_total": sum(len(r.get("items", [])) for r in gem.values())}

for rname in ("opus", "sonnet"):
    rows = []
    for key, git in matched.items():
        if key not in rev[rname]:
            continue
        m = score_pair(gemma_item_as_pred(git), rev[rname][key])
        rows.append(m)
        detail.append({"reviewer_ref": rname, "tid": key[0], "item": key[1], **m})
    results[f"gemma_vs_{rname}"] = aggregate(rows)

# ceiling: sonnet predicted vs opus reference, on ALL reference items both reviewed
rows = [score_pair(rev["sonnet"][k], rev["opus"][k]) for k in ref_keys if k in rev["sonnet"] and k in rev["opus"]]
results["ceiling_sonnet_vs_opus"] = aggregate(rows)
# consensus-only view: restrict to items where sonnet and opus agree exactly on the frame
cons = [k for k in matched if k in rev["sonnet"] and k in rev["opus"] and score_pair(rev["sonnet"][k], rev["opus"][k])["frame_exact"]]
results["gemma_vs_opus_on_items_where_reviewers_agree"] = aggregate([score_pair(gemma_item_as_pred(matched[k]), rev["opus"][k]) for k in cons])
results["run"] = RUN
results["label"] = "Claude-verified (2 blind reviewers), NOT human-validated"
(OUT / f"frame_metrics_{RUN}.json").write_text(json.dumps(results, indent=1))
pd.DataFrame(detail).to_excel(OUT / f"frame_per_item_{RUN}.xlsx", index=False)
print(json.dumps(results, indent=1))
