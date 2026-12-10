"""Daily event grouping (+ optional storylines) on any items parquet in the items_enriched shape (store/SCHEMA.md) or store/items.parquet (dev).
  python -m group.run_daily --items store/items.parquet --as-of 2026-11-23 --window-days 90 --stories --out-prefix store/events
Modes: batch (default) = cluster the whole window; incremental = pass --prev-events: items already in previous events keep their event, new items join the best event
(score >= tau, no same-article member) or form new ones; --recluster-days N additionally re-clusters the last N days (nightly pass) and keeps event ids stable by Jaccard.
Resource budget: <= 4 threads; GPU never used when the monitor says gpu_full (reranker/embedder fall back to CPU)."""
import os, sys, json, argparse, time, datetime as dt, pathlib
for _k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_k, "4")
import numpy as np, pandas as pd
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import group; group.cap_threads()
import config
from group.prep import Prep
from group.emb import embed_hs, hs_text
from group.dedup import near_duplicate_groups
from group.blocking import candidate_pairs
from group.pipeline import score_candidates
from group.score import Scorer
from group.features import FEATS
from group.cluster import cluster_pairs, build_events, remap_event_ids, assign_incremental


def fit_scorer(P, C, E, Etxt, use_rerank):
    """use Gemma labels (teacher_g2_pairs / group_g2_spotcheck) when they cover candidate pairs of this run; else the uncalibrated rule."""
    labs = []
    srcs = [pathlib.Path(os.environ["G2_LABELS"])] if os.environ.get("G2_LABELS") else [config.STORE / f for f in ("teacher_g2_pairs.parquet", "group_g2_spotcheck.parquet")]
    for p in srcs:
        if p.exists():
            labs.append(pd.read_parquet(p, columns=["id_a", "id_b", "same_event"]).dropna(subset=["same_event"]))
    if not labs:
        return Scorer("rule")
    L = pd.concat(labs); key = {(min(a, b), max(a, b)): int(s) for a, b, s in zip(L.id_a, L.id_b, L.same_event)}
    ua, ub = P.item_uid.values[C.a.values], P.item_uid.values[C.b.values]
    y = np.array([key.get((min(a, b), max(a, b)), -1) for a, b in zip(ua, ub)])
    if (y >= 0).sum() < 40 or len(set(y[y >= 0])) < 2:
        return Scorer("rule")
    F = score_candidates(P, E, Etxt, C[y >= 0].reset_index(drop=True), Scorer("rule"), use_rerank)
    return Scorer.fit_from_labels(F, y[y >= 0])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", default=str(config.STORE / "items.parquet")); ap.add_argument("--emb-txt", default=None, help="item-text embeddings (npy) indexed by the items' emb_row")
    ap.add_argument("--prev-events", default=None); ap.add_argument("--as-of", default=None); ap.add_argument("--window-days", type=int, default=90)
    ap.add_argument("--tau", type=float, default=None); ap.add_argument("--no-rerank", action="store_true"); ap.add_argument("--allow-undated", action="store_true")
    ap.add_argument("--stories", action="store_true"); ap.add_argument("--name-stories", type=int, default=0); ap.add_argument("--recluster-days", type=int, default=0)
    ap.add_argument("--verify-band", type=int, default=0, help="max uncertain-band pairs (score in [band_low, tau)) to verify with Gemma (cross prompt, 2 concurrent); True -> score 0.99, False -> 0")
    ap.add_argument("--band-low", type=float, default=None); ap.add_argument("--out-prefix", default=str(config.STORE / "events"))
    a = ap.parse_args()
    t0 = time.time()
    tau = a.tau if a.tau is not None else (json.loads((config.STORE / "group_tau.json").read_text())["tau"] if (config.STORE / "group_tau.json").exists() else 0.5)
    I = pd.read_parquet(a.items)
    if "emb_row" not in I.columns:
        I["emb_row"] = np.arange(len(I))
    I = I[I.primary_domain.notna()].reset_index(drop=True)
    P = Prep().run(I, I.emb_row.values)
    as_of = dt.date.fromisoformat(a.as_of) if a.as_of else max(d for d in P.pub if d is not None)
    keep = np.array([(p is not None and not pd.isna(p) and 0 <= (as_of - p).days <= a.window_days) or (a.allow_undated and (p is None or pd.isna(p))) for p in P.pub])
    P = P[keep].reset_index(drop=True)
    E = embed_hs(P.item_uid.tolist(), [hs_text(h, s) for h, s in zip(P.headline, P.summary)])
    Etxt = np.load(a.emb_txt).astype(np.float32)[P.emb_row.values] if a.emb_txt else None
    P["dup"] = near_duplicate_groups(P.text.tolist())
    prev = pd.read_parquet(a.prev_events) if a.prev_events else None
    new_mask = None; prev_labels = None
    if prev is not None:
        member = {u: k for k, r in enumerate(prev.itertuples()) for u in json.loads(r.member_item_uids)}
        prev_labels = np.array([member.get(u, -1) for u in P.item_uid]); new_mask = prev_labels < 0
    C = candidate_pairs(P, E, allow_undated=a.allow_undated, only_new=new_mask)
    scorer = fit_scorer(P, C, E, Etxt, not a.no_rerank)
    F = score_candidates(P, E, Etxt, C, scorer, not a.no_rerank)
    band_low = a.band_low if a.band_low is not None else (json.loads((config.STORE / "group_tau.json").read_text()).get("band_low", 0.05) if (config.STORE / "group_tau.json").exists() else 0.05)
    if a.verify_band:
        from group.spotcheck import label_pairs
        band = F[(F.score >= band_low) & (F.score < tau)].sort_values("score", ascending=False).head(a.verify_band)
        if len(band):
            res = label_pairs(P, band[["a", "b"]].reset_index(drop=True), None, conc=2)
            res.assign(score_before=band.score.values).to_parquet(a.out_prefix + "_band_verified.parquet", index=False)
            ok = {(P.item_uid.iloc[x], P.item_uid.iloc[y]): v for x, y, v in zip(band.a, band.b, res.same_event)}
            F["score"] = [(0.99 if ok[(P.item_uid.iloc[x], P.item_uid.iloc[y])] else 0.0) if (P.item_uid.iloc[x], P.item_uid.iloc[y]) in ok and ok[(P.item_uid.iloc[x], P.item_uid.iloc[y])] is not None else sc
                          for x, y, sc in zip(F.a, F.b, F.score)]
            print(f"band verification: {len(band)} pairs checked, {int(res.same_event.fillna(False).sum())} judged same event")
    print(f"items {len(P)} eligible {int(P.eligible.sum())} candidate pairs {len(C)} scorer={scorer.mode} tau={tau} ({time.time() - t0:.0f}s)")
    if prev is None:
        labels = cluster_pairs(len(P), F[["a", "b", "score"]], tau, P.article_id.values)
    else:
        labels = assign_incremental(P, F[["a", "b", "score"]], prev_labels, new_mask, tau, P.article_id.values)
        if a.recluster_days:
            win = np.array([p is not None and (as_of - p).days <= a.recluster_days for p in P.pub])
            sub = F[win[F.a.values] & win[F.b.values]]
            idx = np.where(win)[0]; pos = {i: k for k, i in enumerate(idx)}
            s2 = sub.assign(a=sub.a.map(pos), b=sub.b.map(pos))
            lab2 = cluster_pairs(len(idx), s2[["a", "b", "score"]], tau, P.article_id.values[idx]) + labels.max() + 1
            labels[idx] = lab2
    ev, cent = build_events(P, labels, E, P.dup.values, scorer.mode)
    ev, reused = remap_event_ids(ev, prev)
    ev.to_parquet(a.out_prefix + ".parquet", index=False); np.save(a.out_prefix + "_emb.npy", cent)
    F.assign(uid_a=P.item_uid.values[F.a.values], uid_b=P.item_uid.values[F.b.values]).to_parquet(a.out_prefix + "_pairs.parquet", index=False)
    print(f"events {len(ev)} (multi-mention {int((ev.n_items > 1).sum())}, ids reused {reused}) -> {a.out_prefix}.parquet")
    if a.stories:
        from story.build import build_stories
        _op = pathlib.Path(a.out_prefix); sp = str(_op.parent / _op.name.replace("events", "stories", 1))     # only the file name, never a directory called "events..."
        prev_s = pd.read_parquet(sp + "_events.parquet") if pathlib.Path(sp + "_events.parquet").exists() else None
        S, SE, L = build_stories(ev, cent, as_of=as_of, window_days=min(a.window_days, 90), prev_story_events=prev_s, log_path=config.STORE / "stories_log.jsonl")
        if a.name_stories and len(S):
            from story.name import name_stories
            S = name_stories(S, ev, a.name_stories)
        S.to_parquet(sp + ".parquet", index=False); SE.to_parquet(sp + "_events.parquet", index=False)
        print(f"stories {len(S)} story_events {len(SE)} -> {sp}.parquet")
    print(f"done in {time.time() - t0:.0f}s")


def run(out):
    """Entry point for run_daily.py (stage group): events (+ storylines) for <out>/items_enriched.parquet -> <out>/events.parquet, events_emb.npy, events_pairs.parquet, stories.parquet, stories_events.parquet."""
    out = pathlib.Path(out)
    argv = ["group.run_daily", "--items", str(out / "items_enriched.parquet"), "--out-prefix", str(out / "events"), "--stories"]
    if (out / "emb_items.npy").exists():
        argv += ["--emb-txt", str(out / "emb_items.npy")]
    if os.environ.get("GROUP_AS_OF"):
        argv += ["--as-of", os.environ["GROUP_AS_OF"]]
    if os.environ.get("GROUP_WINDOW_DAYS"):
        argv += ["--window-days", os.environ["GROUP_WINDOW_DAYS"]]
    if os.environ.get("STORY_NAME_N"):
        argv += ["--name-stories", os.environ["STORY_NAME_N"]]
    old = sys.argv
    try:
        sys.argv = argv; main()
    finally:
        sys.argv = old
    ev = pd.read_parquet(out / "events.parquet")
    return f"{len(ev)} events ({int((ev.n_items > 1).sum())} multi-mention)"


if __name__ == "__main__":
    main()
