"""Daily runner: articles -> distinct items -> classification -> frame + entities -> normalisation -> events -> stories -> severity -> metrics.
Input parquet columns: article_id, title, text, published_date (ISO, may be null), source.
Usage: python run_daily.py --input store/stream_articles.parquet --out store/run_demo [--stages seg,cls,ext,group,story,sev,dyn] [--limit N]
Every stage writes its parquet into --out, so stages can be re-run independently; heavy stages check store/resmon_status.json before using the GPU."""
import argparse, json, os, sys, time, pathlib
import numpy as np, pandas as pd
ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import config
sys.path.insert(0, str(config.PIPE))
from preprocess import span_text


REMOTE = os.environ.get("MODEL_BACKEND", "remote") == "remote"     # remote: segmenter, BGE-M3, frame extractor, M2 and reranker run on the model server (serving/)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def wait_gpu(need_gb=2.0):
    """block while the shared GPU has less than need_gb free (training jobs may hold it)"""
    if REMOTE:                                       # no local GPU use; the model server serialises GPU work itself
        return
    while True:
        try:
            s = json.loads((config.STORE / "resmon_status.json").read_text())
            if s["gpu_total_gb"] - s["gpu_used_gb"] >= need_gb and not s["flags"]["ram_low"]:
                return
        except Exception:  # noqa: BLE001
            return
        log("waiting for GPU/RAM headroom ..."); time.sleep(30)


def stage_seg(A, out):
    """T1: units -> distinct items. Low-confidence articles are flagged for the Gemma fallback (light production)."""
    from seg.units import prepare_units
    if REMOTE:
        from serving.client import RemoteSegmenter as Segmenter
    else:
        from seg.predict import Segmenter
    wait_gpu(3.0)
    seg = Segmenter(); rows, units_rows = [], []
    for r in A.itertuples():
        text, units = prepare_units(r.text)
        if not units:
            continue
        res = seg.predict(units)
        for k, it in enumerate(res["items"], 1):
            body = " ".join(span_text(units, s, e, text) for s, e in it["ranges"]).strip()
            first = units[it["ranges"][0][0] - 1]["text"]
            rows.append({"item_uid": f"{r.article_id}#{k}", "article_id": r.article_id, "item_id": k, "published_date": r.published_date, "source": getattr(r, "source", None),
                         "title": r.title, "headline": (r.title if k == 1 and len(res["items"]) == 1 else first[:140]), "event_summary": body[:300], "text": body,
                         "ranges": json.dumps([list(x) for x in it["ranges"]]), "seg_conf": it["confidence"], "needs_gemma_seg": bool(res["low_confidence"])})
        units_rows.append({"article_id": r.article_id, "units": json.dumps([{"id": i + 1, "text": u["text"]} for i, u in enumerate(units)])})
    I = pd.DataFrame(rows); I.to_parquet(out / "items_seg.parquet", index=False); pd.DataFrame(units_rows).to_parquet(out / "units.parquet", index=False)
    log("seg:", len(A), "articles ->", len(I), "items;", int(I.needs_gemma_seg.sum()), "items from low-confidence articles")
    return I


def stage_cls(I, out):
    """T2: BGE-M3 embeddings -> domain/topic/category, multi-label secondary paths with evidence, D00 three-zone gate.
    Remote mode: the whole step (embeddings + T2 heads + gate) runs on the model server (/v1/classify); local mode loads the models in-process."""
    def item_text(r):                                  # same as cls.embed.item_text (kept here so remote mode never imports torch/transformers)
        return (r["headline"] + "\n" + r["text"]).strip()
    wait_gpu(3.0)
    U = pd.read_parquet(out / "units.parquet").set_index("article_id").units
    units_emb = []
    for r in I.itertuples():
        us = json.loads(U[r.article_id]); rg = json.loads(r.ranges)
        sel = [us[i - 1]["text"][:1200] for s, e in rg for i in range(s, e + 1) if i - 1 < len(us)]
        units_emb.append(sel)
    if REMOTE:
        from serving import client
        recs = I.to_dict("records")
        rows, E = client.classify([{"headline": r["headline"], "text": r["text"], "embed_text": item_text(r), "units": u} for r, u in zip(recs, units_emb)])
        L = pd.DataFrame(rows)
    else:
        from cls.embed import embed
        from cls.predict import T2
        E = embed([item_text(r) for r in I.to_dict("records")], max_len=1536)
        flat = [t for sel in units_emb for t in sel]; EU = embed(flat, max_len=192, token_budget=60000) if flat else np.zeros((0, 1024), np.float16)
        pos, per_item = 0, []
        for sel in units_emb:
            per_item.append(EU[pos:pos + len(sel)].astype(np.float32)); pos += len(sel)
        L = T2().predict(I, E.astype(np.float32), per_item)
    O = pd.concat([I.reset_index(drop=True), L], axis=1)
    O["emb_row"] = np.arange(len(O)); np.save(out / "emb_items.npy", E)
    O.to_parquet(out / "items_cls.parquet", index=False)
    log("cls zones:", O.zone.value_counts().to_dict(), "| primary:", O.primary_domain.value_counts().to_dict())
    return O


def stage_ext(O, out):
    """T3 frame + normalisation (date/geo/actors) + dynamic entities (M2) for in-scope and review items; writes frames.parquet, entities.parquet and the assembled
    items_enriched.parquet (store/SCHEMA.md). Same normalisation as ext/run_stream.py (country hint for geocoding, geocoded location mentions, anchor = publish date)."""
    if REMOTE:
        from serving.client import RemoteFrameExtractor as FrameExtractor
    else:
        from ext.predict import FrameExtractor
    from norm.geo import Geo
    from norm.actors import Actors
    from norm.dates import normalise_date
    from norm import dynamic as DY
    from assemble_items import assemble
    wait_gpu(4.0)
    fx = FrameExtractor(); geo = Geo(); act = Actors(geo)
    live = O[O.zone != "auto_d00"].reset_index(drop=True)
    frames = []
    for i in range(0, len(live), 32):                # batches of 32, as in ext/run_stream.py
        b = live.iloc[i:i + 32]
        frames += fx.predict_batch(list(b.text), list(b.headline.fillna("")), list(b.event_summary.fillna("")))
    rows = []
    for r, f in zip(live.itertuples(), frames):
        for role in ("initiators", "targets"):
            for a in f.get(role, []):
                cid, typ, iso = act.canonical(a["name"], a.get("location"))
                a["canonical_id"], a["actor_type"], a["country"] = cid, typ, iso
                a["geo"] = geo.geocode(a["location"], iso) if a.get("location") else None
        for l in f.get("locations", []):
            l["geo"] = geo.geocode(l["name"])
        f["date_norm"] = normalise_date(f.get("date"), anchor=r.published_date)
        rows.append({"item_uid": r.item_uid, "frame": json.dumps(f, default=str), "date_text": f.get("date"), "iso_start": f["date_norm"]["iso_start"], "iso_end": f["date_norm"]["iso_end"],
                     "date_granularity": f["date_norm"]["granularity"], "n_initiators": len(f.get("initiators", [])), "n_targets": len(f.get("targets", [])), "conf": f.get("conf")})
    FR = pd.DataFrame(rows, columns=["item_uid", "frame", "date_text", "iso_start", "iso_end", "date_granularity", "n_initiators", "n_targets", "conf"])
    FR.to_parquet(out / "frames.parquet", index=False)
    ex = DY.extract(list(live.text), [[r.primary_domain] + [p["domain"] for p in json.loads(r.secondary)] for r in live.itertuples()]) if len(live) else []
    pd.DataFrame({"item_uid": live.item_uid, "entities": [json.dumps(e) for e in ex]}).to_parquet(out / "entities.parquet", index=False)
    X = assemble(out)
    log("ext: frames", len(FR), "| with initiator", int((FR.n_initiators > 0).sum()), "| with target", int((FR.n_targets > 0).sum()), "| date resolved", int(FR.iso_start.notna().sum()), "| is_event", int(X.is_event.sum()))
    return X


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--stages", default="seg,cls,ext,group,story,sev,dyn"); ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    out = pathlib.Path(a.out); out.mkdir(parents=True, exist_ok=True)
    st = a.stages.split(",")
    A = pd.read_parquet(a.input)
    if a.limit:
        A = A.head(a.limit)
    I = pd.read_parquet(out / "items_seg.parquet") if "seg" not in st and (out / "items_seg.parquet").exists() else (stage_seg(A, out) if "seg" in st else None)
    O = pd.read_parquet(out / "items_cls.parquet") if "cls" not in st and (out / "items_cls.parquet").exists() else (stage_cls(I, out) if "cls" in st else None)
    if "ext" in st and O is None:
        sys.exit("stage ext needs items_cls.parquet in --out (run the cls stage first)")
    X = pd.read_parquet(out / "items_enriched.parquet") if "ext" not in st and (out / "items_enriched.parquet").exists() else (stage_ext(O, out) if "ext" in st else None)
    # downstream stages are implemented in their packages (group/, story/, severity/, dynamics/) and consume items_enriched.parquet per store/SCHEMA.md
    for name, mod in (("group", "group.run_daily"), ("story", "story.run_daily"), ("sev", "severity.run_daily"), ("dyn", "dynamics.run_daily")):
        if name in st:
            m = __import__(mod, fromlist=["run"]); t0 = time.time(); log(name, "->", m.run(out), f"({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
