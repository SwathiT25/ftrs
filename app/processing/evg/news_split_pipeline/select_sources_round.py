"""Pick the next batch of candidates per PREDICTED domain from outputs/sources100/pool.json.
Usage: select_sources_round.py <per_domain>      (e.g. 130 for round 1; later rounds top up only the domains still short of 100)
Writes outputs/sources100/trial_articles.json = all candidates selected so far (the runner skips finished ones)."""
import json, random, sys, collections, glob
import config

S = config.ROOT_OUT / "sources100"
per = int(sys.argv[1]) if len(sys.argv) > 1 else 130
only = set(sys.argv[2].split(",")) if len(sys.argv) > 2 else None           # optional: top up only these domains, e.g. D04,D08
pool = json.loads((S / "pool.json").read_text())
sel_f = S / "selected_ids.json"
selected = json.loads(sel_f.read_text()) if sel_f.exists() else []
chosen = set(selected)
rng = random.Random(23)
by = collections.defaultdict(list)
for a in pool:
    d = a["meta"].get("knn_domain")
    if d and d.startswith("D0") and d != "D00" and a["article_id"] not in chosen:
        by[d].append(a)
new = []
for d in sorted(by):
    if only and d not in only: continue
    L = by[d]; rng.shuffle(L); L.sort(key=lambda a: -a['meta'].get('knn_share', 0))      # most confident predictions first, random inside ties
    new += L[:per]
selected += [a["article_id"] for a in new]
sel_f.write_text(json.dumps(selected))
idx = {a["article_id"]: a for a in pool}
(S / "trial_articles.json").write_text(json.dumps([idx[i] for i in selected], ensure_ascii=False))
print(f"added {len(new)} (per predicted domain: {dict(collections.Counter(a['meta']['knn_domain'] for a in new))}); total selected {len(selected)}")
