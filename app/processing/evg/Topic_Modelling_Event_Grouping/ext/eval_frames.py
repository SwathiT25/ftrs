"""Full-pipeline T3 evaluation (GLiNER + role verifier + location rules + linker) against the Claude-opus dev frames, with bootstrap 95% CIs.
python ext/eval_frames.py --tag v1 [--gliner store/ext_gliner/final] [--no-linker] [--no-role] [--tune] [--heldout]
Reports initiator / target P/R/F1, initiator / target location recall+precision on matched actors, date (not gated), full-frame exact,
an error breakdown (TP / below-threshold / role swap / boundary / missed / not verbatim), and optionally held-out key-entity recall.
--tune grid-searches th_i, th_t, th_link on dev (dev is the tuning set; held-out is the untouched check). Writes store/ext_eval_<tag>.json."""
import os, sys, json, itertools, pathlib, argparse, collections, random
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import pandas as pd, torch
torch.set_num_threads(4)
import config
from eval import frame_score as FS
from ext.predict import FrameExtractor

GATE = [("initiators", "f1"), ("targets", "f1"), ("initiators_location", "recall_on_matched"), ("targets_location", "recall_on_matched"), ("frame_fully_correct", None)]


def metric(agg, k, sub):
    v = agg.get(k)
    return v if sub is None else (v or {}).get(sub)


def bootstrap(rows, n=1000, seed=0):
    rng = random.Random(seed); out = collections.defaultdict(list)
    for _ in range(n):
        agg = FS.aggregate([rows[rng.randrange(len(rows))] for _ in rows])
        for k, sub in GATE:
            v = metric(agg, k, sub)
            if v is not None:
                out[f"{k}.{sub}" if sub else k].append(v)
    ci = {}
    for k, vs in out.items():
        vs.sort(); ci[k] = [round(vs[int(.025 * len(vs))], 3), round(vs[int(.975 * len(vs)) - 1], 3)]
    return ci


def errors(frames, refs, raw):
    """error categories per role (same definitions as the plan's analysis)"""
    C = collections.Counter()
    for f, ref, r in zip(frames, refs, raw):
        body = FS.norm(r["body"])
        for role, other in (("initiators", "targets"), ("targets", "initiators")):
            PN = [x["name"] for x in f[role]]; PO = [x["name"] for x in f[other]]
            low = [s["text"] for s in r["spans"] if s["label"] == role[:-1] and s["start"] >= r["start"]]
            for a in ref[role]:
                n = a["name"]
                if any(FS.same_text(x, n) for x in PN):
                    C[(role, "TP")] += 1
                elif FS.norm(n) not in body:
                    C[(role, "FN_not_verbatim")] += 1
                elif any(FS.same_text(x, n) for x in PO):
                    C[(role, "FN_role_swap")] += 1
                elif any(FS.tok(x) & FS.tok(n) for x in PN):
                    C[(role, "FN_boundary")] += 1
                elif any(FS.same_text(x, n) for x in low):
                    C[(role, "FN_below_threshold")] += 1
                else:
                    C[(role, "FN_missed")] += 1
            C[(role, "FP")] += sum(not any(FS.same_text(x, a["name"]) for a in ref[role]) for x in PN)
    return {role: {k: v for (r, k), v in sorted(C.items()) if r == role} for role in ("initiators", "targets")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True); ap.add_argument("--gliner", default=str(config.STORE / "ext_gliner/final"))
    ap.add_argument("--role-path", default=None); ap.add_argument("--no-linker", action="store_true"); ap.add_argument("--no-role", action="store_true")
    ap.add_argument("--tune", action="store_true"); ap.add_argument("--heldout", action="store_true"); ap.add_argument("--save-th", action="store_true")
    ap.add_argument("--th", default="", help='json override, e.g. {"th_i":0.5}')
    ap.add_argument("--window", default="", help="sliding windows over long items, e.g. 380,280 (words, stride)"); ap.add_argument("--split-lists", action="store_true")
    a = ap.parse_args()
    win = tuple(int(x) for x in a.window.split(",")) if a.window else None
    fx = FrameExtractor(a.gliner, role_path=a.role_path, use_linker=not a.no_linker, use_role=not a.no_role, window=win, split_lists=a.split_lists)
    print("gliner", a.gliner, "| linker", fx.linker is not None, "| role", fx.role is not None, flush=True)
    I = pd.read_parquet(config.STORE / "items.parquet").set_index("item_uid")
    R = pd.read_parquet(config.STORE / "refs_dev.parquet"); R = R[R.item_uid.notna() & R.opus_frame.notna() & R.item_uid.isin(I.index)].reset_index(drop=True)
    S = I.loc[list(R.item_uid)]
    raw = fx.raw_spans(list(S.text), list(S.headline.fillna("")), list(S.event_summary.fillna("")), batch_size=4)
    refs = [FS._ref(x) for x in R.opus_frame]
    th0 = {**fx.th, **json.loads(a.th or "{}")}

    def run(th):
        fr = fx.frames_from_raw(raw, th)
        return fr, [FS.score_pair(f, r) for f, r in zip(fr, refs)]

    best_th = th0
    if a.tune:
        best = None
        for ti, tt in itertools.product((0.3, 0.4, 0.5, 0.6, 0.7), (0.2, 0.3, 0.4, 0.5, 0.6)):
            _, rows = run({**th0, "th_i": ti, "th_t": tt})
            ag = FS.aggregate(rows); s = (ag["initiators"]["f1"] or 0) + (ag["targets"]["f1"] or 0)
            if best is None or s > best[0]:
                best = (s, {**th0, "th_i": ti, "th_t": tt})
        best_th = best[1]
        if fx.linker:
            bl = None
            for tl in (0.3, 0.4, 0.5, 0.6, 0.7, 0.8):
                ag = FS.aggregate(run({**best_th, "th_link": tl})[1])
                il, tl_ = ag["initiators_location"], ag["targets_location"]
                s = sum(2 * x["recall_on_matched"] * x["precision_on_matched"] / (x["recall_on_matched"] + x["precision_on_matched"])
                        for x in (il, tl_) if x["recall_on_matched"] and x["precision_on_matched"])
                if bl is None or s > bl[0]:
                    bl = (s, tl)
            best_th = {**best_th, "th_link": bl[1]}
    frames, rows = run(best_th)
    agg = FS.aggregate(rows)
    rep = {"tag": a.tag, "gliner": a.gliner, "linker": fx.linker is not None, "role": fx.role is not None, "th": best_th,
           "dev": agg, "dev_ci95": bootstrap(rows), "errors": errors(frames, refs, raw),
           "grounding_violations": sum(len(FS.grounding_violations(f, r["body"])) for f, r in zip(frames, raw)),
           "loc_basis": dict(collections.Counter(x.get("loc_basis") for f in frames for k in ("initiators", "targets") for x in f[k]))}
    if a.heldout:
        rep["heldout_key_entity_recall"] = heldout(fx, I, best_th)
    out = config.STORE / f"ext_eval_{a.tag}.json"
    out.write_text(json.dumps(rep, indent=1, default=str))
    if a.save_th:
        (config.STORE / "ext_thresholds.json").write_text(json.dumps({k: best_th[k] for k in ("th_i", "th_t", "th_d", "th_link")}))
    summary(rep)
    print("wrote", out)


def heldout(fx, I, th):
    H = pd.read_parquet(config.STORE / "refs_heldout.parquet"); H = H[H.item_uid.notna() & H.item_uid.isin(I.index)].reset_index(drop=True)
    S = I.loc[list(H.item_uid)]
    fr = fx.frames_from_raw(fx.raw_spans(list(S.text), list(S.headline.fillna("")), list(S.event_summary.fillna("")), batch_size=4), th)
    c = collections.Counter()
    for r, f in zip(H.itertuples(), fr):
        for e in json.loads(r.key_entities):
            key = {"ACT_INITIATOR": "initiator", "ACT_TARGET": "target"}.get(e["type"])
            if key:
                c[(key, "n")] += 1; c[(key, "hit")] += any(FS.same_text(x["name"], e["text"]) for x in f[key + "s"])
    return {k: {"recall": round(c[(k, "hit")] / c[(k, "n")], 3), "n": c[(k, "n")]} for k in ("initiator", "target") if c[(k, "n")]}


def summary(rep):
    d, ci = rep["dev"], rep["dev_ci95"]
    print(f"== {rep['tag']}  th={ {k: rep['th'][k] for k in ('th_i', 'th_t', 'th_link')} }")
    for k in ("initiators", "targets"):
        print(f"  {k:11s} P {d[k]['precision']}  R {d[k]['recall']}  F1 {d[k]['f1']}  CI {ci.get(k + '.f1')}")
        L = d[k + "_location"]
        print(f"  {k[:-1]+' loc':11s} recall {L['recall_on_matched']}  precision {L['precision_on_matched']}  n_ref {L['n_ref_locations']}  CI {ci.get(k + '_location.recall_on_matched')}")
    print(f"  date F1 {d['date']['f1']} (not gated) | frame fully correct {d['frame_fully_correct']} | violations {rep['grounding_violations']}")
    print("  errors", json.dumps(rep["errors"])); print("  loc_basis", rep["loc_basis"])
    if "heldout_key_entity_recall" in rep:
        print("  heldout key-entity recall", rep["heldout_key_entity_recall"])


if __name__ == "__main__":
    main()
