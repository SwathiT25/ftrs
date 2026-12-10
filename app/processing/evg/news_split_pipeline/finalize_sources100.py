"""From the finished results, keep 100 articles per domain D01-D09 by Gemma's PRIMARY domain of the article's main item.
Only status OK; prefers articles whose domain confidence is 'high'. Writes outputs/sources100/final_900.json + final_900.csv and
a shortfall report. Source mix (Trusted vs SATP) is reported per domain."""
import json, glob, csv, collections, random
import config

S = config.ROOT_OUT / "sources100"; rng = random.Random(3)
arts = {a["article_id"]: a for a in json.loads((S / "trial_articles.json").read_text())}
by = collections.defaultdict(list)
for f in glob.glob(str(S / "run_sources100" / "*.json")):
    if f.endswith("all_results.json"): continue
    r = json.load(open(f))
    if r.get("status") != "OK" or not r.get("items"): continue
    big = max(r["items"], key=lambda i: sum(b - a + 1 for a, b in i["ranges"]))
    d = big["domain"]["primary_domain"]
    if d == "D00": continue
    by[d].append({"id": r["article_id"], "conf": big.get("domain_confidence"), "n_items": len(r["items"]), "src": arts[r["article_id"]]["meta"]["source_table"]})
final, rep = [], {}
for d in [f"D0{i}" for i in range(1, 10)]:
    L = by.get(d, []); rng.shuffle(L); L.sort(key=lambda x: x["conf"] != "high")          # confident ones first, random inside
    take = L[:100]; final += [(d, x) for x in take]
    rep[d] = {"available": len(L), "kept": len(take), "short_by": max(0, 100 - len(L)), "sources": dict(collections.Counter(x["src"] for x in take))}
(S / "final_900.json").write_text(json.dumps([{"domain": d, **x} for d, x in final], indent=1))
with open(S / "final_900.csv", "w", newline="") as fh:
    w = csv.writer(fh); w.writerow(["domain", "article_id", "source_table", "domain_confidence", "n_news_items", "title", "source_url"])
    for d, x in final:
        a = arts[x["id"]]; w.writerow([d, x["id"], x["src"], x["conf"], x["n_items"], a["title"], a["meta"].get("source_url")])
(S / "final_report.json").write_text(json.dumps(rep, indent=1))
print(json.dumps(rep, indent=1)); print("total kept:", len(final))
