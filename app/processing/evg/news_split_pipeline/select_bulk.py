"""Bulk production sample: 200 articles per stored domain D00..D09 = 2000, complete text (300-5999 chars), excluding dev/heldout/pool ids. Seed 11."""
import json, random, collections
import numpy as np
import config
from retrieval import excluded_ids

SEED, PER = 11, 200
rng = random.Random(SEED)
ex = excluded_ids()
d = np.load(f"{config.ROOT.parent}/LAYA_pack_full/TM_BASE/TM_Data/imbalance/cache/phase_b/data.npz", allow_pickle=True)
ids, cats, prov = d["article_id"], d["cats"][d["y_cat"]], d["prov"]
rows = collections.defaultdict(list)
for i in range(len(ids)):
    if prov[i] == 0 and ids[i] not in ex:
        rows[cats[i][:3]].append(i)
cand = {dom: rng.sample(v, min(len(v), PER * 3)) for dom, v in rows.items() if dom.startswith("D0")}
need = {ids[i] for v in cand.values() for i in v}
texts = {}
with open(config.TEXTS_JSONL) as f:
    for line in f:
        r = json.loads(line)
        if r["article_id"] in need:
            texts[r["article_id"]] = r
out = []
for dom in sorted(cand):
    n = 0
    for i in cand[dom]:
        r = texts.get(ids[i])
        if r and 300 <= len(r["text"]) <= 5999:
            out.append({"article_id": ids[i], "title": r["title"] or "", "text": r["text"],
                        "meta": {"stratum": "bulk", "domain": dom, "stored_topic": cats[i][:7]}})
            n += 1
            if n == PER: break
    print(dom, n)
rng.shuffle(out)                              # mixed order so partial results already span all domains
b = config.ROOT_OUT / "bulk"; b.mkdir(exist_ok=True)
(b / "trial_articles.json").write_text(json.dumps(out, ensure_ascii=False))
print("total", len(out))
