"""Training pairs for the RoleVerifier. Candidates = GLiNER (v1 final) initiator/target spans at threshold 0.1 in the item body, plus frame actors
the model missed (first verbatim mention), so the verifier sees the real candidate distribution. Label = role in the training frame
(G6 relabel when --frames g6, else items.frame) matched with same_text; unmatched candidates are 'none'.
python ext/role_data.py [--frames g6|gemma] [--gliner store/ext_gliner/final] [--cpu]  -> store/ext_role_{train,dev}.parquet"""
import os, sys, json, pathlib, argparse
os.environ.setdefault("OMP_NUM_THREADS", "4"); os.environ.setdefault("HF_HUB_OFFLINE", "1")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import pandas as pd
import config
from eval import frame_score as FS
from ext.predict import FrameExtractor
from ext.role import candidate_inputs, ROLES
from ext.link_data import first_mention


def label_of(text, fr):
    for role in ("initiators", "targets"):
        if any(FS.same_text(text, a["name"]) for a in fr.get(role) or []):
            return role[:-1]
    return "none"


def build(fx, items, frames):
    raw = fx.raw_spans(list(items.text), list(items.headline.fillna("")), list(items.event_summary.fillna("")), batch_size=4)
    rows = []
    for r, it in zip(raw, items.itertuples()):
        fr = frames.get(it.item_uid)
        if fr is None:
            continue
        have = set()
        for (a, b), ev, cx in candidate_inputs(r):
            name = r["text"][a:b]; have.add(FS.norm(name))
            rows.append({"item_uid": it.item_uid, "name": name, "a": ev, "b": cx, "label": ROLES.index(label_of(name, fr)), "src": "gliner"})
        # missed frame actors -> extra positives with their first mention in the body
        for role in ("initiators", "targets"):
            for act in fr.get(role) or []:
                if FS.norm(act["name"]) in have:
                    continue
                m = first_mention(r["body"], act["name"])
                if not m:
                    continue
                s, e = m[0] + r["start"], m[1] + r["start"]
                fake = {**r, "spans": [{"start": s, "end": e, "label": role[:-1], "score": 0.0, "text": r["text"][s:e]}]}
                for _, ev, cx in candidate_inputs(fake):
                    rows.append({"item_uid": it.item_uid, "name": act["name"], "a": ev, "b": cx.replace("initiator low", "initiator none").replace("target low", "target none"),
                                 "label": ROLES.index(role[:-1]), "src": "missed"})
    return pd.DataFrame(rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--frames", default="g6"); ap.add_argument("--gliner", default=str(config.STORE / "ext_gliner/final"))
    ap.add_argument("--cpu", action="store_true"); a = ap.parse_args()
    fx = FrameExtractor(a.gliner, use_linker=False, use_role=False, device="cpu" if a.cpu else "cuda")
    I = pd.read_parquet(config.STORE / "items.parquet"); I = I[I.frame.notna()]
    gem = {r.item_uid: json.loads(r.frame) for r in I.itertuples()}
    if a.frames == "g6":
        G6 = pd.read_parquet(config.STORE / "teacher_g6_frames.parquet"); tr_frames = {r.item_uid: json.loads(r.frame) for r in G6.itertuples()}
    else:
        tr_frames = gem
    R = pd.read_parquet(config.STORE / "refs_dev.parquet"); R = R[R.item_uid.notna() & R.opus_frame.notna()]
    dev_frames = {r.item_uid: FS._ref(r.opus_frame) for r in R.itertuples()}           # dev labels = Claude-opus reference (evaluation only)
    for role, frames in (("dev", dev_frames), ("train", tr_frames)):
        it = I[(I.role == role) & I.item_uid.isin(frames.keys())].reset_index(drop=True)
        df = build(fx, it, frames)
        df.to_parquet(config.STORE / f"ext_role_{role}.parquet", index=False)
        print(role, "items", len(it), "pairs", len(df), "label dist", df.label.value_counts().sort_index().to_dict(), "missed-added", int((df.src == "missed").sum()), flush=True)
