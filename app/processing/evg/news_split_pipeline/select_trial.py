"""Build the trial set -> outputs/trial_articles.json (+ manifest.csv).
strata: core (5/domain, docx multi-block first), long (1/domain, >=6000 chars or digest title), control_diff (truth 2), control_same (truth 1, presumed).
Dev/smoke article ids are excluded everywhere."""
import json, re, random, csv, collections, pathlib
import numpy as np, pandas as pd
import config

SEED = 42
DOCTXT = pathlib.Path("/tmp/claude-1002/-home-sherya-anjali-<session>/a112bfd6-cb70-4024-81ec-03fd7326b09d/scratchpad/doc.txt")
DOMS = [f"D0{i}" for i in range(1, 10)]
DIGEST_RE = re.compile(r"(round-?up|digest|briefing|top stories|in brief|headlines|news roundup|live updates|what to know|newsletter|morning|evening|week in)", re.I)
rng = random.Random(SEED)
dev = set(json.loads((config.OUT / "dev_ids.json").read_text()))

# ---- core: 5 per domain from the 180 pool; docx multi-block articles first
pool = pd.read_excel(config.SAMPLES_XLSX, sheet_name="articles")
multi_nums = {2, 52, 59, 136, 137, 141, 142, 161, 166, 171, 177, 180}
num2id = {}
lines = DOCTXT.read_text().split("\n")
for i, l in enumerate(lines):
    m = re.match(r"^Article (\d{3}) \| (D0\d) \| (\d+) candidate", l)
    if m:
        for j in range(i + 1, i + 4):
            mm = re.match(r"^Article ID: (\S+)", lines[j])
            if mm:
                num2id[int(m.group(1))] = (mm.group(1), int(m.group(3))); break
multi_ids = {num2id[n][0]: num2id[n][1] for n in multi_nums}
core = []
for dom in DOMS:
    g = pool[(pool.domain_id == dom) & (~pool.article_id.isin(dev))]
    first = [r for r in g.itertuples() if r.article_id in multi_ids]
    rest = [r for r in g.itertuples() if r.article_id not in multi_ids]
    rng.shuffle(rest)
    for r in (first + rest)[:5]:
        core.append({"article_id": r.article_id, "title": r.article_title if isinstance(r.article_title, str) else "",
                     "text": r.article_content, "meta": {"stratum": "core", "domain": dom, "docx_blocks": multi_ids.get(r.article_id, 1),
                                                         "stored_topic": r.topic_id, "truth": None}})
used = {a["article_id"] for a in core} | dev

# ---- full labelled set for long + controls
d = np.load(f"{config.ROOT.parent}/LAYA_pack_full/TM_BASE/TM_Data/imbalance/cache/phase_b/data.npz", allow_pickle=True)
ids = d["article_id"]; cats = d["cats"][d["y_cat"]]; prov = d["prov"]; X = d["X"]
dom_rows = {dom: [i for i in range(len(ids)) if cats[i][:3] == dom and prov[i] == 0 and ids[i] not in used] for dom in DOMS}

# controls: candidate pairs by BGE-M3 cosine within domain
pairs = {}
for dom in DOMS:
    cand = rng.sample(dom_rows[dom], min(5000, len(dom_rows[dom])))
    V = X[cand].astype(np.float32); V /= np.linalg.norm(V, axis=1, keepdims=True) + 1e-9
    S = V @ V.T; np.fill_diagonal(S, -1)
    hi = np.argwhere((S > 0.88) & (S < 0.985))
    lo = np.argwhere(S < 0.55)
    pairs[dom] = {"same": [(cand[a], cand[b], float(S[a, b])) for a, b in hi[:4000] if a < b],
                  "diff": [(cand[a], cand[b], float(S[a, b])) for a, b in lo[rng.sample(range(len(lo)), min(300, len(lo)))] if a < b]}
    pairs[dom]["same"].sort(key=lambda t: -t[2])
    print(dom, "same-pair candidates", len(pairs[dom]["same"]), "diff", len(pairs[dom]["diff"]))

need = set()
for dom in DOMS:
    for k in ("same", "diff"):
        for a, b, s in pairs[dom][k][:40]:
            need.update([ids[a], ids[b]])
long_cands = collections.defaultdict(list)
dom_of = {ids[i]: cats[i][:3] for i in range(len(ids)) if cats[i][:3] in DOMS and prov[i] == 0}
texts = {}
with open(config.TEXTS_JSONL) as f:
    for line in f:
        r = json.loads(line); aid = r["article_id"]
        if aid in need:
            texts[aid] = r
        dom = dom_of.get(aid)
        if dom and aid not in used and (len(r["text"]) >= 6000 or DIGEST_RE.search(r["title"] or "")) and len(r["text"]) >= 1500:
            long_cands[dom].append((aid, r["title"], r["text"]))

def ok(r): return r and 300 <= len(r["text"]) <= 5999

long_set = []
for dom in DOMS:
    c = long_cands[dom]; rng.shuffle(c)
    c.sort(key=lambda t: 0 if DIGEST_RE.search(t[1] or "") else 1)   # digest-titled first
    aid, title, text = c[0]
    used.add(aid)
    long_set.append({"article_id": aid, "title": title or "", "text": text,
                     "meta": {"stratum": "long", "domain": dom, "partial_text": len(text) >= 6000, "digest_title": bool(DIGEST_RE.search(title or "")), "truth": None}})

controls = []
for dom in DOMS:
    # same-event: highest-similarity pair with different titles and text not near-identical
    for a, b, s in pairs[dom]["same"]:
        ra, rb = texts.get(ids[a]), texts.get(ids[b])
        if ok(ra) and ok(rb) and ra["title"] != rb["title"] and ra["text"][:200] != rb["text"][:200]:
            controls.append({"article_id": f"ctrl_same:{ids[a]}+{ids[b]}", "title": "",
                             "text": ra["text"].strip() + "\n\n" + rb["text"].strip(),
                             "meta": {"stratum": "control_same", "domain": dom, "truth": 1, "similarity": round(s, 3),
                                      "titles": [ra["title"], rb["title"]]}})
            break
    for a, b, s in pairs[dom]["diff"]:
        ra, rb = texts.get(ids[a]), texts.get(ids[b])
        if ok(ra) and ok(rb):
            controls.append({"article_id": f"ctrl_diff:{ids[a]}+{ids[b]}", "title": "",
                             "text": ra["text"].strip() + "\n\n" + rb["text"].strip(),
                             "meta": {"stratum": "control_diff", "domain": dom, "truth": 2, "similarity": round(s, 3),
                                      "titles": [ra["title"], rb["title"]]}})
            break

trial = core + long_set + controls
(config.OUT / "trial_articles.json").write_text(json.dumps(trial, ensure_ascii=False))
with open(config.OUT / "trial_manifest.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(["article_id", "stratum", "domain", "chars", "truth", "docx_blocks", "partial_text"])
    for a in trial:
        m = a["meta"]; w.writerow([a["article_id"], m["stratum"], m["domain"], len(a["text"]), m.get("truth"), m.get("docx_blocks"), m.get("partial_text")])
print(collections.Counter(a["meta"]["stratum"] for a in trial), "total", len(trial))
