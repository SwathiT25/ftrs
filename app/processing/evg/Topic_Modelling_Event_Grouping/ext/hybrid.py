"""Inference-time hybrid: low-confidence T3 frames are re-extracted by Gemma (p2 enumerate-then-classify prompt, 1 sample, T=0, same grounding rules as
teacher/g6_frames.py), capped at CAP of the items. Gemma replaces initiators/targets/locations; the date stays from the span model."""
import os, sys, json, asyncio, pathlib
os.environ.setdefault("OMP_NUM_THREADS", "4")
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "teacher"))
import _gemma as G
import g6_frames as G6

CAP, CONF_TH = 0.15, 0.65


def select(frames, cap=CAP, conf_th=CONF_TH):
    """indices to send to Gemma: no initiator / no target / mean span score < conf_th, lowest confidence first, at most cap*len"""
    cand = []
    for i, f in enumerate(frames):
        none_i, none_t = not f["initiators"], not f["targets"]
        if none_i or none_t or f.get("conf", 0) < conf_th:
            cand.append((-1.0 if none_i else (f.get("conf", 0) - (0.2 if none_t else 0)), i))
    cand.sort()
    return [i for _, i in cand[: int(cap * len(frames) + 0.9999)]]


async def _run(rows, conc):
    pool = await G.make_pool("hybrid", conc); sem = asyncio.Semaphore(conc); out = {}

    async def one(r):
        async with sem:
            obj, _ = await G.ask(pool, G6.P2_SYSTEM, G6.user_msg(r), G6.P2Frame, temperature=0.0, sample=0, tag="hyb", max_tokens=1500, retries=2)
        if obj is not None:
            out[r.item_uid] = G6.merge([G6.to_votes(obj, "p2", r.text)], 1)
    await asyncio.gather(*[one(r) for r in rows.itertuples()])
    await pool.close()
    return out


def apply(frames, rows, conc=4, **kw):
    """frames: list of T3 frames aligned with dataframe `rows` (item_uid, text, headline, event_summary). Returns (new_frames, n_gemma)."""
    idx = select(frames, **kw)
    if not idx:
        return frames, 0
    sub = rows.iloc[idx].copy()
    for c in ("headline", "event_summary"):
        sub[c] = sub[c].fillna("")
    res = asyncio.run(_run(sub, conc))
    new = [dict(f) for f in frames]
    for i in idx:
        g = res.get(rows.iloc[i].item_uid)
        if g:
            new[i]["initiators"], new[i]["targets"] = g["initiators"], g["targets"]
            new[i]["hybrid"] = "gemma"
    return new, sum(1 for i in idx if new[i].get("hybrid"))


if __name__ == "__main__":     # dev evaluation of the hybrid
    import pandas as pd
    import config
    from eval import frame_score as FS
    from ext.predict import FrameExtractor
    I = pd.read_parquet(config.STORE / "items.parquet"); D = I[(I.set == "dev") & I.frame.notna()].reset_index(drop=True)
    ex = FrameExtractor(config.STORE / "ext_gliner/epoch2")
    fr = ex.predict_batch(list(D.text), list(D.headline.fillna("")), list(D.event_summary.fillna("")))
    base = FS.score_dev({u: f for u, f in zip(D.item_uid, fr)})
    new, n = apply(fr, D)
    hy = FS.score_dev({u: f for u, f in zip(D.item_uid, new)})
    f = lambda m: f"init {m['initiators']['f1']} | target {m['targets']['f1']} | date {m['date']['f1']} | init_loc R {m['initiators_location']['recall_on_matched']} P {m['initiators_location']['precision_on_matched']}"
    print("T3 only      :", f(base)); print(f"hybrid ({n}/{len(D)} items to Gemma):", f(hy))
    (config.STORE / "ext_eval_hybrid.json").write_text(json.dumps({"t3": base, "hybrid": hy, "n_gemma": n, "n": len(D)}, indent=1))
