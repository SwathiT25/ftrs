"""Per-article stages (steps 1-7 of the production path), run on the NEW rows of a tick only.

seg -> embed/cls -> review band (Gemma, flagged) -> frames (+Gemma hybrid, flagged) -> dynamic entities -> assemble.
Everything is written into a per-tick directory (never TME/store). The TME functions are imported, not edited;
where the production scripts are CLI-only (hard-coded store/run_stream) the loop is ported here with the directory as a parameter.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

for _k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_k, "4")          # rule: at most 4 CPU threads per job

import numpy as np
import pandas as pd

from evg_paths import TME  # noqa: E402  (EVG_TME_DIR)
from evg_paths import PY  # noqa: E402  (EVG_PYTHON)
for p in (str(TME),):
    if p not in sys.path:
        sys.path.insert(0, p)
import config  # noqa: E402  (TME config)

if str(config.PIPE) not in sys.path:
    sys.path.insert(0, str(config.PIPE))


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def resmon() -> dict:
    try:
        return json.loads((config.STORE / "resmon_status.json").read_text())
    except Exception:  # noqa: BLE001
        return {}


def gemma_ok() -> tuple[bool, str]:
    s = resmon()
    if not s:
        return False, "no resmon status"
    if not s.get("gemma_up"):
        return False, "gemma down"
    if s.get("flags", {}).get("gemma_pressure"):
        return False, "gemma_pressure"
    return True, ""


def gpu_peak_gb() -> float | None:
    s = resmon()
    return s.get("gpu_used_gb")


def free_gpu(drop_embedder: bool = False) -> None:
    """The GPU is shared with other jobs: give memory back between stages."""
    import gc
    if drop_embedder:
        try:
            from cls import embed as _E
            _E._M.clear()
        except Exception:  # noqa: BLE001
            pass
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass


def _predict_frames(ex, b, bs):
    """predict_batch with OOM retry on a shared GPU: free the cache, then halve the batch down to 1. With the hosted extractor there is no local GPU to run out of."""
    try:
        import torch
        OOM = torch.OutOfMemoryError
    except Exception:  # noqa: BLE001  (a client server without torch: hosted frames only)
        class OOM(Exception):
            pass
    while True:
        try:
            out = []
            for i in range(0, len(b), bs):
                c = b.iloc[i:i + bs]
                out += ex.predict_batch(list(c.text), list(c.headline.fillna("")), list(c.event_summary.fillna("")))
            return out
        except OOM:
            free_gpu()
            if bs == 1:
                raise
            bs = max(1, bs // 2)
            log(f"frames: CUDA OOM, retrying with batch {bs}")


def _timed(timing, name, fn, n_in):
    t = time.time()
    out = fn()
    timing[name] = {"secs": round(time.time() - t, 1), "items_in": n_in, "gpu_gb": gpu_peak_gb()}
    return out


def frames_stage(O: pd.DataFrame, out: Path, use_hybrid: bool, timing: dict) -> pd.DataFrame:
    """Port of ext/run_stream.py (+ ext/run_stream_hybrid.py) with the directory as a parameter."""
    from norm.actors import Actors
    from norm.dates import normalise_date
    from norm.geo import Geo

    D = O[O.zone.isin(["in_scope", "review"])].reset_index(drop=True)
    if not len(D):
        F = pd.DataFrame(columns=["item_uid", "frame", "n_initiators", "n_targets", "conf"])
        F.to_parquet(out / "frames.parquet", index=False)
        return F
    if os.environ.get("MODEL_BACKEND", "remote") == "remote":     # hosted: GLiNER + DeBERTa linker + tuned thresholds run on the model server (/v1/frames); no local model or GPU
        from serving.client import RemoteFrameExtractor
        ex = RemoteFrameExtractor()
    else:
        from ext.predict import FrameExtractor
        ex = FrameExtractor(config.STORE / "ext_gliner/final")
    geo = Geo()
    act = Actors(geo)
    frames = _predict_frames(ex, D, 16)
    rows = []
    for r, f in zip(D.itertuples(), frames):
        for k in ("initiators", "targets"):
            for a in f[k]:
                cid, typ, iso = act.canonical(a["name"], a.get("location"))
                a["canonical_id"], a["actor_type"], a["country"] = cid, typ, iso
                a["geo"] = geo.geocode(a["location"], iso) if a.get("location") else None
        for loc in f["locations"]:
            loc["geo"] = geo.geocode(loc["name"])
        f["date_norm"] = normalise_date(f["date"], anchor=r.published_date)
        rows.append({"item_uid": r.item_uid, "frame": json.dumps(f, default=str), "date_text": f["date"], "iso_start": f["date_norm"]["iso_start"],
                     "iso_end": f["date_norm"]["iso_end"], "date_granularity": f["date_norm"]["granularity"], "n_initiators": len(f["initiators"]),
                     "n_targets": len(f["targets"]), "conf": f["conf"], "hybrid": False})
    F = pd.DataFrame(rows)
    F.to_parquet(out / "frames_t3only.parquet", index=False)
    timing["frames_t3"] = {"items_in": len(D)}
    ok, why = gemma_ok()
    if use_hybrid and ok:
        from ext import hybrid
        elig = F[~F.item_uid.isin(set(O[O.zone.isin(["gemma_d00", "auto_d00"])].item_uid))].reset_index(drop=True)
        rws = elig.merge(O[["item_uid", "text", "headline", "event_summary"]], on="item_uid", how="left")
        fr = [json.loads(x) for x in elig.frame]
        new, n = hybrid.apply(fr, rws, conc=4)
        for f in new:
            if f.get("hybrid") == "gemma":
                for k in ("initiators", "targets"):
                    for a in f[k]:
                        cid, typ, iso = act.canonical(a["name"], a.get("location"))
                        a["canonical_id"], a["actor_type"], a["country"] = cid, typ, iso
                        a["geo"] = geo.geocode(a["location"], iso) if a.get("location") else None
        upd = {u: f for u, f in zip(elig.item_uid, new)}
        fr_col, ni, nt = [], [], []
        for r in F.itertuples():
            f = upd.get(r.item_uid, json.loads(r.frame))
            fr_col.append(json.dumps(f, default=str)); ni.append(len(f["initiators"])); nt.append(len(f["targets"]))
        F["frame"], F["n_initiators"], F["n_targets"] = fr_col, ni, nt
        F["hybrid"] = [bool(upd.get(u, {}).get("hybrid")) for u in F.item_uid]
        timing["frames_hybrid"] = {"items_in": len(elig), "gemma_calls": int(n)}
    elif use_hybrid:
        timing["frames_hybrid"] = {"skipped": why}
    F.to_parquet(out / "frames.parquet", index=False)
    del ex
    free_gpu()
    return F


def entities_stage(O: pd.DataFrame, out: Path) -> pd.DataFrame:
    """Port of run_stream_entities.py."""
    from norm import dynamic as DY
    live = O[O.zone != "auto_d00"].reset_index(drop=True)
    if not len(live):
        E = pd.DataFrame({"item_uid": [], "entities": []})
    else:
        try:
            import torch
            OOM = torch.OutOfMemoryError
        except Exception:  # noqa: BLE001  (hosted entities on a client server without torch)
            class OOM(Exception):
                pass
        texts = list(live.text)
        doms = [[r.primary_domain] + [p["domain"] for p in json.loads(r.secondary)] for r in live.itertuples()]
        bs = 8
        while True:                                    # shared GPU: halve the batch on OOM instead of failing the tick
            try:
                ex = DY.extract(texts, doms, batch=bs)
                break
            except OOM:
                free_gpu()
                if bs == 1:
                    raise
                bs //= 2
                log(f"entities: CUDA OOM, retrying with batch {bs}")
        DY._model = None                               # give the 1.8 GB M2 model back before grouping
        free_gpu()
        E = pd.DataFrame({"item_uid": live.item_uid, "entities": [json.dumps(e) for e in ex]})
    E.to_parquet(out / "entities.parquet", index=False)
    return E


def assemble(O: pd.DataFrame, F: pd.DataFrame, E: pd.DataFrame, out: Path) -> pd.DataFrame:
    """Port of run_stream_assemble.py -> items_enriched shape (store/SCHEMA.md)."""
    Fi = F.set_index("item_uid") if len(F) else None
    Ei = E.set_index("item_uid") if len(E) else None

    def fix_frame(s):
        fr = json.loads(s) if isinstance(s, str) else {}
        d = fr.get("date")
        text = d if isinstance(d, str) else (d or {}).get("text")
        dn = fr.get("date_norm") or {}
        fr["date"] = {"text": text, **({"iso_start": dn["iso_start"], "iso_end": dn["iso_end"], "granularity": dn.get("granularity")} if dn.get("resolved") else {})}
        return fr

    def domains(r):
        o = [{"domain": r.primary_domain, "topic_id": r.topic_id, "category_id": r.category_id, "role": "primary", "prob": round(float(r.primary_prob), 3)}]
        for p in json.loads(r.secondary or "[]"):
            o.append({"domain": p["domain"], "topic_id": p["topic_id"], "category_id": p["category_id"], "role": "secondary", "prob": p["prob"],
                      "evidence_share": p["evidence_share"]})
        return o

    rows = []
    for r in O.itertuples():
        fr = fix_frame(Fi.frame.get(r.item_uid)) if Fi is not None and r.item_uid in Fi.index else {}
        ev = bool(fr and (fr.get("initiators") or fr.get("targets") or (fr.get("date") or {}).get("text")))
        rows.append({"item_uid": r.item_uid, "article_id": r.article_id, "item_id": r.item_id, "published_date": r.published_date, "source": r.source,
                     "headline": r.headline, "event_summary": r.event_summary, "text": r.text, "primary_domain": r.primary_domain, "topic_id": r.topic_id,
                     "category_id": r.category_id, "subtopic_id": r.subtopic_id, "domains": json.dumps(domains(r)), "zone": r.zone, "is_event": ev,
                     "frame": json.dumps(fr) if fr else None,
                     "entities": Ei.entities.get(r.item_uid) if Ei is not None and r.item_uid in Ei.index else "[]", "emb_row": int(r.emb_row),
                     "seg_conf": r.seg_conf})
    X = pd.DataFrame(rows)
    X.to_parquet(out / "items_enriched.parquet", index=False)
    return X


def _seg_safe(RD, Ain: pd.DataFrame, out: Path, notes: list) -> pd.DataFrame:
    """RD.stage_seg, with a way round one known failure: the TME segmenter indexes past the end of its batch for a few very long articles (IndexError), which used to fail the
    whole slice. On that error the articles are segmented in chunks and bisected until the single offending article is found; it is left out of this slice (named in the notes)
    and everything else is kept. Nothing changes when the plain call works."""
    try:
        return RD.stage_seg(Ain, out)
    except IndexError as e:
        log(f"segmentation failed ({e}); retrying in chunks to find the offending article(s)")
    parts_i, parts_u, bad = [], [], []
    work = out / "_seg_chunks"
    work.mkdir(exist_ok=True)

    def run(df: pd.DataFrame, tag: str) -> None:
        if not len(df):
            return
        d = work / tag
        d.mkdir(exist_ok=True)
        try:
            parts_i.append(RD.stage_seg(df, d))
            parts_u.append(pd.read_parquet(d / "units.parquet"))
        except IndexError:
            if len(df) == 1:
                bad.append(str(df.iloc[0].article_id))
                return
            mid = len(df) // 2
            run(df.iloc[:mid], tag + "a")
            run(df.iloc[mid:], tag + "b")

    for k in range(0, len(Ain), 100):
        run(Ain.iloc[k:k + 100], f"c{k}")
    I = pd.concat([x for x in parts_i if len(x)], ignore_index=True) if any(len(x) for x in parts_i) else pd.DataFrame()
    U = pd.concat(parts_u, ignore_index=True) if parts_u else pd.DataFrame(columns=["article_id", "units"])
    I.to_parquet(out / "items_seg.parquet", index=False)
    U.to_parquet(out / "units.parquet", index=False)
    if bad:
        notes.append(f"segmentation skipped {len(bad)} article(s) the segmenter cannot handle: {', '.join(bad[:10])}")
        log("segmentation skipped:", bad)
    return I


def _review_script() -> str:
    """The review-band script: the worker's adaptive-vote version (two votes, the other two only on disagreement; same decisions on 119 of 120 real items, about 41% fewer Gemma calls),
    or TME's original four-vote script when EVG_REVIEW_ADAPTIVE=0."""
    if os.environ.get("EVG_REVIEW_ADAPTIVE", "1") != "0":
        return str(Path(__file__).resolve().parent / "review_band_adaptive.py")
    return str(TME / "teacher/review_band.py")


def _review_calls(out: Path, n_review: int) -> int:
    """Gemma calls the review band made (it writes review_stats.json); four per item for TME's script."""
    try:
        return int(json.loads((out / "review_stats.json").read_text())["gemma_calls"])
    except Exception:  # noqa: BLE001
        return n_review * 4


def _entities_async(df: pd.DataFrame, d: Path):
    """Start entities_stage(df, d) in its own process so it runs while the frames stage uses this one (they do not depend on each other).
    Returns a handle for _entities_collect, or None when parallel mode is off (default off; EVG_PARALLEL_FE=1 turns it on) or there is nothing to do."""
    if os.environ.get("EVG_PARALLEL_FE", "0") != "1" or not len(df):
        return None
    try:                                                # the worker peaks at about 4.3 GB: only start it when the host can take that (else this stage runs in sequence, as before)
        avail_gb = next(int(l.split()[1]) for l in open("/proc/meminfo") if l.startswith("MemAvailable")) / 1048576
    except Exception:  # noqa: BLE001
        avail_gb = 0.0
    if avail_gb < float(os.environ.get("EVG_PARALLEL_MIN_RAM_GB", "7")):
        log(f"entities worker not started: only {avail_gb:.1f} GB RAM available, running in sequence")
        return None
    d.mkdir(exist_ok=True)
    (d / "entities.parquet").unlink(missing_ok=True)
    inp = d / "_entities_in.parquet"
    df.to_parquet(inp, index=False)
    logf = open(d / "entities_worker.log", "w")
    here = Path(__file__).resolve().parent
    p = subprocess.Popen([PY, str(here / "fe_worker.py"), str(inp), str(d)], cwd=here, env=os.environ.copy(), stdout=logf, stderr=subprocess.STDOUT)
    return p, logf, time.time()


def _entities_collect(h, df: pd.DataFrame, d: Path) -> pd.DataFrame:
    """Result of _entities_async; if the worker failed, run the same stage in this process (slower, same result)."""
    if h is None:
        return entities_stage(df, d)
    p, logf, _t0 = h
    try:
        rc = p.wait(timeout=3600)
    except subprocess.TimeoutExpired:
        p.kill()
        rc = -9
    logf.close()
    f = d / "entities.parquet"
    if rc == 0 and f.exists():
        return pd.read_parquet(f)
    log(f"entities worker failed (rc={rc}): running it in this process")
    return entities_stage(df, d)


def _entities_kill(h) -> None:
    if h is not None:
        h[0].kill()


def _review_overlapped(O: pd.DataFrame, out: Path, use_hybrid: bool, timing: dict, notes: list, n_review: int):
    """Review band (a wait on the remote Gemma server) and the local GPU stages at the same time.
    Frames and entities of an item do not depend on any other item, and only the items of the review band can change zone. So the review band is started in the background, frames and
    entities run meanwhile for every item that is not in the band, and only the band's items (the ones the vote moved into scope, or left unresolved) get their frames and entities
    afterwards. Same items, same functions, same result as running the stages one after the other; Gemma still gets at most 2 x EVG_TEACHER_CONC review calls plus the hybrid-frames calls
    (4), and the local GPU is used by one stage at a time. EVG_OVERLAP=0 turns this off."""
    t_start = time.time()
    env = dict(os.environ, TEACHER_CONC=os.environ.get("EVG_TEACHER_CONC", "4"))      # the review band keeps 2 x this many Gemma calls in flight
    review_uids = set(O[O.zone == "review"].item_uid)
    logf = open(out / "review_band.log", "w")
    (out / "review_stats.json").unlink(missing_ok=True)
    proc = subprocess.Popen([PY, _review_script(), str(out)], cwd=TME, env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        ready = O[O.zone != "review"].reset_index(drop=True)
        da = out / "_ready"
        da.mkdir(exist_ok=True)
        t = time.time()
        h_a = _entities_async(ready, da)               # entities in a second process while this one does the frames
        F_a = frames_stage(ready, da, use_hybrid, timing)
        free_gpu()
        t_f = time.time() - t
        E_a = _entities_collect(h_a, ready, da)
        free_gpu()
        t_e = time.time() - t                          # entities now overlap the frames: this is the wall time of both
    except BaseException:
        proc.kill()                                    # never leave the review band running behind a failed slice
        _entities_kill(locals().get("h_a"))
        raise
    waited = time.time()
    try:
        rc = proc.wait(timeout=3600)
    except subprocess.TimeoutExpired:
        proc.kill()
        rc = -9
    logf.close()
    timing["review_band"] = {"secs": round(time.time() - t_start, 1), "items_in": n_review, "gemma_calls": _review_calls(out, n_review), "rc": rc, "waited_after_gpu_stages": round(time.time() - waited, 1)}
    if rc != 0:
        notes.append("review band failed: " + (out / "review_band.log").read_text()[-300:])
    O2 = pd.read_parquet(out / "items_cls.parquet")
    late = O2[O2.item_uid.isin(review_uids)].reset_index(drop=True)          # the band's items, now in their final zone
    db = out / "_late"
    db.mkdir(exist_ok=True)
    t = time.time()
    h_b = _entities_async(late, db)
    try:
        F_b = frames_stage(late, db, use_hybrid, timing)
    except BaseException:
        _entities_kill(h_b)
        raise
    free_gpu()
    t_f += time.time() - t
    E_b = _entities_collect(h_b, late, db)
    free_gpu()
    t_e += time.time() - t
    F = pd.concat([x for x in (F_a, F_b) if len(x)], ignore_index=True) if (len(F_a) or len(F_b)) else F_a
    E = pd.concat([x for x in (E_a, E_b) if len(x)], ignore_index=True) if (len(E_a) or len(E_b)) else E_a
    n_f = int(O2.zone.isin(["in_scope", "review"]).sum())
    n_e = int((O2.zone != "auto_d00").sum())
    timing["frames"] = {"secs": round(t_f, 1), "items_in": n_f, "gpu_gb": gpu_peak_gb()}
    timing["entities"] = {"secs": round(t_e, 1), "items_in": n_e, "gpu_gb": gpu_peak_gb()}
    F.to_parquet(out / "frames.parquet", index=False)
    E.to_parquet(out / "entities.parquet", index=False)
    return O2, F, E


def process_articles(A: pd.DataFrame, out: Path, *, use_gemma: bool = True, use_hybrid: bool = True) -> dict:
    """A: lanes.fetch_slice frame. Returns {X (items_enriched), E (embeddings fp16), timing, notes}."""
    out.mkdir(parents=True, exist_ok=True)
    timing: dict = {}
    notes: list[str] = []
    import run_daily as RD  # TME module: stage_seg / stage_cls are plain functions writing into `out`

    Ain = A[["article_id", "title", "text", "published_date", "source"]].copy()
    I = _timed(timing, "seg", lambda: _seg_safe(RD, Ain, out, notes), len(Ain))
    timing["seg"]["items_out"] = len(I)
    if not len(I):
        return {"X": pd.DataFrame(), "E": np.zeros((0, 1024), np.float16), "timing": timing, "notes": ["no items after segmentation"]}
    free_gpu()
    O = _timed(timing, "cls", lambda: RD.stage_cls(I, out), len(I))
    free_gpu(drop_embedder=True)
    n_review = int((O.zone == "review").sum())
    timing["cls"]["review_band"] = n_review
    ok, why = gemma_ok()
    overlap = os.environ.get("EVG_OVERLAP", "1") != "0"
    if use_gemma and n_review and ok and overlap:
        O, F, E = _review_overlapped(O, out, use_hybrid, timing, notes, n_review)
    else:
        if use_gemma and n_review and ok:
            t = time.time()
            env = dict(os.environ, TEACHER_CONC=os.environ.get("EVG_TEACHER_CONC", "4"))      # the review band keeps 2 x this many Gemma calls in flight (default 4 -> 8)
            (out / "review_stats.json").unlink(missing_ok=True)
            r = subprocess.run([PY, _review_script(), str(out)], cwd=TME, env=env, capture_output=True, text=True, timeout=3600)
            timing["review_band"] = {"secs": round(time.time() - t, 1), "items_in": n_review, "gemma_calls": _review_calls(out, n_review), "rc": r.returncode}
            if r.returncode != 0:
                notes.append("review band failed: " + (r.stderr or r.stdout)[-300:])
            O = pd.read_parquet(out / "items_cls.parquet")
        elif n_review:
            notes.append(f"review band skipped ({'flag off' if not use_gemma else why}); {n_review} items stay review_unresolved")
            timing["review_band"] = {"skipped": "flag off" if not use_gemma else why, "items_in": n_review}
        F = _timed(timing, "frames", lambda: frames_stage(O, out, use_hybrid and use_gemma, timing), int((O.zone.isin(["in_scope", "review"])).sum()))
        free_gpu()
        E = _timed(timing, "entities", lambda: entities_stage(O, out), int((O.zone != "auto_d00").sum()))
        free_gpu()
    X = assemble(O, F, E, out)
    X["zone"] = X["zone"].where(X["zone"] != "review", "review_unresolved")
    return {"X": X, "E": np.load(out / "emb_items.npy"), "timing": timing, "notes": notes}
