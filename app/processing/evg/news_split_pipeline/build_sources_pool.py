"""Candidate pool for 'Trusted + SATP, 100 per domain, no duplicates of the 2,000 bulk articles'. READ-ONLY on the DB.
Env: NEWSDB_HOST NEWSDB_PORT NEWSDB_NAME NEWSDB_USER NEWSDB_PASSWORD. Output: outputs/sources100/pool.json (+ pool_report.json)"""
import json, os, random, re, sys, collections, pathlib
import numpy as np, psycopg2
from sklearn.feature_extraction.text import TfidfVectorizer
import config

OUT = config.ROOT_OUT / "sources100"; OUT.mkdir(exist_ok=True)
N_TRUSTED, N_INC, N_UPD = int(sys.argv[1]) if len(sys.argv) > 1 else 6000, 3000, 2500
rng = random.Random(5)
c = psycopg2.connect(host=os.environ["NEWSDB_HOST"], port=int(os.environ["NEWSDB_PORT"]), dbname=os.environ["NEWSDB_NAME"],
                     user=os.environ["NEWSDB_USER"], password=os.environ["NEWSDB_PASSWORD"], connect_timeout=20)
c.set_session(readonly=True)
cur = c.cursor(); cur.execute("set statement_timeout='120s'")


def safe(sql, params=None):
    global cur
    try:
        cur.execute(sql, params); return cur.fetchall()
    except Exception:
        c.rollback(); cur = c.cursor(); cur.execute("set statement_timeout='120s'"); return None


pool = []
# ---- Trusted
cur.execute("select setseed(0.17)")
ids = [r[0] for r in safe("select id from raw.scraped_articles_trusted order by random() limit %s", (N_TRUSTED,))]
for i in range(0, len(ids), 100):
    chunk = ids[i:i + 100]
    rows = safe("select id,article_title,article_content,sourceurl,source,published_date,language from raw.scraped_articles_trusted where id = any(%s)", (chunk,))
    if rows is None:                                           # a damaged row in the batch: fall back to one by one
        rows = []
        for rid in chunk:
            r = safe("select id,article_title,article_content,sourceurl,source,published_date,language from raw.scraped_articles_trusted where id=%s", (rid,))
            rows += r or []
    for rid, title, text, url, src, pub, lang in rows:
        text = (text or "").strip()
        if 300 <= len(text) <= 12000 and not (lang and not str(lang).lower().startswith("en")):
            pool.append({"article_id": f"raw.scraped_articles_trusted:{rid}", "title": title or "", "text": text,
                         "meta": {"stratum": "sources", "source_table": "trusted", "source": src, "source_url": url, "published_date": str(pub) if pub else None}})
# ---- SATP incidents (short descriptions; de-duplicated by the table's own hash)
rows = safe("select incident_id,description,source_url,incident_date,country,description_hash from raw.satp_incidents "
            "where length(description) >= 150 order by random() limit %s", (N_INC,)) or []
seen = set()
for rid, desc, url, d, country, h in rows:
    if h in seen: continue
    seen.add(h)
    pool.append({"article_id": f"raw.satp_incidents:{rid}", "title": "", "text": desc.strip(),
                 "meta": {"stratum": "sources", "source_table": "satp_incidents", "source_url": url, "published_date": str(d) if d else None, "country": country}})
# ---- SATP terrorism updates (headline + summary)
rows = safe("select update_id,headline,summary,url,update_date,country from raw.satp_terrorism_updates "
            "where length(coalesce(summary,'')) >= 150 order by random() limit %s", (N_UPD,)) or []
for rid, hl, summ, url, d, country in rows:
    pool.append({"article_id": f"raw.satp_terrorism_updates:{rid}", "title": hl or "", "text": summ.strip(),
                 "meta": {"stratum": "sources", "source_table": "satp_updates", "source_url": url, "published_date": str(d) if d else None, "country": country}})
print("raw pool:", collections.Counter(a["meta"]["source_table"] for a in pool))

# ---- duplicates vs the 2,000 and inside the pool
bulk = json.loads((config.ROOT_OUT / "bulk" / "trial_articles.json").read_text())
bulk_ids = {a["article_id"] for a in bulk}
nt = lambda t: re.sub(r"\W+", " ", (t or "").lower()).strip()
bulk_titles = {nt(a["title"]) for a in bulk if a["title"]}
pool = [a for a in pool if a["article_id"] not in bulk_ids and not (a["title"] and nt(a["title"]) in bulk_titles)]
docs = lambda L: [a["title"] + " " + a["text"][:1500] for a in L]
vec = TfidfVectorizer(sublinear_tf=True, stop_words="english", min_df=2, dtype=np.float32).fit(docs(bulk) + docs(pool))
B, P = vec.transform(docs(bulk)), vec.transform(docs(pool))
simB = (P @ B.T).max(axis=1).toarray().ravel()
keep = [i for i in range(len(pool)) if simB[i] < 0.80]
removed_bulk = len(pool) - len(keep); pool = [pool[i] for i in keep]; P = P[keep]
kept, Pk = [], []                                              # greedy within-pool dedup
mat = P.tocsr()
for i in range(len(pool)):
    if kept and (mat[i] @ mat[kept].T).max() >= 0.80: continue
    kept.append(i)
dup_pool = len(pool) - len(kept); pool = [pool[i] for i in kept]
print(f"removed: {removed_bulk} near-duplicates of the 2,000, {dup_pool} duplicates inside the pool -> {len(pool)} candidates")

# ---- cheap domain prediction (retrieval kNN) to see which domains the pool can fill
from retrieval import Retriever
R = Retriever()
for a in pool:
    nb = R.topk(a["title"], a["text"], k=10, max_sim=0.85)
    v = collections.Counter()
    for n in nb: v[n["domain"]] += n["sim"]
    tot = sum(v.values()); top = v.most_common(2) if tot > 0 else []
    a["meta"]["knn_domain"] = top[0][0] if top else None
    a["meta"]["knn_share"] = round(top[0][1] / tot, 2) if top else 0
    a["meta"]["domain"] = a["meta"]["knn_domain"]
(OUT / "pool.json").write_text(json.dumps(pool, ensure_ascii=False))
tab = collections.defaultdict(collections.Counter)
for a in pool: tab[a["meta"]["knn_domain"]][a["meta"]["source_table"]] += 1
rep = {d: dict(v) | {"total": sum(v.values())} for d, v in sorted(tab.items(), key=lambda x: str(x[0]))}
(OUT / "pool_report.json").write_text(json.dumps(rep, indent=1))
print("predicted-domain availability (kNN, rough):")
for d, v in rep.items(): print(" ", d, v)
