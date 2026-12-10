"""Held-out set: 5 fresh articles per domain D01-D09 (core) + 1 different-event stitched control per domain.
Excludes every article used in dev (trial set + smoke ids + 180 pool). Writes outputs/heldout/trial_articles.json. Seed fixed, run once."""
import json, random, collections
import numpy as np
import config
from retrieval import excluded_ids, _ids_from

SEED = 7
DOMS = [f"D0{i}" for i in range(1, 10)]
HELD = config.ROOT_OUT / "heldout"; HELD.mkdir(exist_ok=True)
rng = random.Random(SEED)
ex = excluded_ids()

d = np.load(f"{config.ROOT.parent}/LAYA_pack_full/TM_BASE/TM_Data/imbalance/cache/phase_b/data.npz", allow_pickle=True)
ids, cats, prov, X = d["article_id"], d["cats"][d["y_cat"]], d["prov"], d["X"]
rows = collections.defaultdict(list)
for i in range(len(ids)):
    dom = cats[i][:3]
    if dom in DOMS and prov[i] == 0 and ids[i] not in ex:
        rows[dom].append(i)

cand = {dom: rng.sample(rows[dom], 60) for dom in DOMS}
need = {ids[i] for dom in DOMS for i in cand[dom]}
texts = {}
with open(config.TEXTS_JSONL) as f:
    for line in f:
        r = json.loads(line)
        if r["article_id"] in need:
            texts[r["article_id"]] = r
ok = lambda r: r and 300 <= len(r["text"]) <= 5999

core, controls, used = [], [], set()
for dom in DOMS:
    good = [i for i in cand[dom] if ok(texts.get(ids[i]))]
    pick = good[:5]
    for i in pick:
        r = texts[ids[i]]; used.add(i)
        core.append({"article_id": ids[i], "title": r["title"] or "", "text": r["text"],
                     "meta": {"stratum": "core", "domain": dom, "stored_topic": cats[i][:7], "truth": None}})
    # control: two LOW-similarity articles of the same domain stitched together (truth = 2 different events)
    rest = [i for i in good[5:]]
    V = X[rest].astype(np.float32); V /= np.linalg.norm(V, axis=1, keepdims=True) + 1e-9
    S = V @ V.T; np.fill_diagonal(S, 9)
    a, b = np.unravel_index(np.argmin(S), S.shape)
    ia, ib = rest[a], rest[b]
    ra, rb = texts[ids[ia]], texts[ids[ib]]
    controls.append({"article_id": f"ctrl_diff:{ids[ia]}+{ids[ib]}", "title": "",
                     "text": ra["text"].strip() + "\n\n" + rb["text"].strip(),
                     "meta": {"stratum": "control_diff", "domain": dom, "truth": 2, "similarity": round(float(S[a, b]), 3),
                              "titles": [ra["title"], rb["title"]]}})
trial = core + controls
(HELD / "trial_articles.json").write_text(json.dumps(trial, ensure_ascii=False))
(HELD / "dev_overlap_check.json").write_text(json.dumps({"overlap_with_dev": sorted(set(x for a in trial for x in _ids_from(a["article_id"])) & ex)}))
print(collections.Counter(a["meta"]["stratum"] for a in trial), "total", len(trial))
print("overlap with dev/pool/exclusions:", len(set(x for a in trial for x in _ids_from(a["article_id"])) & ex))
print("chars min/median/max:", min(len(a["text"]) for a in core), int(np.median([len(a["text"]) for a in core])), max(len(a["text"]) for a in core))
