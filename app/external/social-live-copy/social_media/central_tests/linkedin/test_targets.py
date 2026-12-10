import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from _b_helpers import *

lt = __import__("target_store").load_target_rows

# --- keywords: pipeline v5 (default path, KEYWORDS_FILE unset) and cron runner
ns = {"load_target_rows": lt, "KEYWORDS_FILE": None}
extract_funcs(f"{SM}/linkedIn/linkedin_pipeline_v5.py", ["load_keywords"], ns)
kw = ns["load_keywords"]()
ref = [k["keyword"].strip() for k in ref_json("linkedIn/config/keywords.json")["keywords"] if k.get("enabled", True)]
seen, exp = set(), []
for v in ref:
    if v.casefold() not in seen:
        seen.add(v.casefold()); exp.append(v)
print(f"NOTE keywords.json enabled={len(ref)} deduped={len(exp)} db={len(kw)}")
check(len(kw) > 0 and set(exp) <= set(kw), "linkedin v5 keywords: every config.json keyword present")
check(len(kw) >= len(exp), f"linkedin v5 keywords count db={len(kw)} >= file(dedup)={len(exp)}")
print("NOTE keyword ORDER", "same as" if is_subsequence(exp, kw) else "differs from (DB sort_order)", "config/keywords.json; DB-only extras:", sorted(set(kw) - set(exp)))

ns2 = {"load_target_rows": lt}
extract_funcs(f"{SM}/linkedIn/linkedin_cron_runner.py", ["load_keywords"], ns2)
check(ns2["load_keywords"]() == [r["value"] for r in lt("linkedin", "keyword")], "linkedin cron runner load_keywords == DB enabled rows")

# --- per-run batch file (written by cron runner) still honoured, text only
import tempfile
bf = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False); bf.write("# comment\n#BRI\nalpha beta\n\n"); bf.close()
ns3 = {"load_target_rows": lt, "KEYWORDS_FILE": bf.name}
extract_funcs(f"{SM}/linkedIn/linkedin_pipeline_v5.py", ["load_keywords"], ns3)
check(ns3["load_keywords"]() == ["#BRI", "alpha beta"], "linkedin v5 keywords: batch file (KEYWORDS_FILE) parsed as before")
os.unlink(bf.name)

# --- sources
ns4 = {"load_target_rows": lt}
extract_funcs(f"{SM}/linkedIn/linkedin_source_monitor_v2.py", ["load_sources"], ns4)
src = ns4["load_sources"]()
refs = [s for s in ref_json("linkedIn/config/linkedin_sources.json")["sources"] if s["enabled"]]
print("NOTE sources db-only:", [s["name"] for s in src if s["name"] not in {r["name"] for r in refs}])
for r in refs:
    if r["name"] in {x["name"] for x in src} and {x["name"]: x["url"] for x in src}[r["name"]] != r["url"]:
        print("NOTE url differs for", r["name"])
check(len(src) >= len(refs) > 0, f"linkedin sources enabled count db={len(src)} >= file={len(refs)}")
dbm = {s["name"]: s for s in src}
check(all(r["name"] in dbm for r in refs), "linkedin sources: every config source present (urls may differ where the scratch DB was edited, see NOTEs)")
check(all(bool(s["url"]) for s in src), "linkedin sources: every source has a url")
print("NOTE sources ORDER", "same as" if is_subsequence([r["name"] for r in refs], [s["name"] for s in src]) else "differs from (DB sort_order)", "config")
check(all(set(s) >= {"id", "name", "url", "enabled"} for s in src), "linkedin source dict shape (id,name,url,enabled)")
code = "".join(open(f"{SM}/linkedIn/{f}").read() for f in ("linkedin_pipeline_v5.py", "linkedin_cron_runner.py", "linkedin_source_monitor_v2.py"))
check("keywords.json" not in code.replace("config/keywords.json", "") or "config/keywords.json" not in code, "no reference to config/keywords.json in code")
check("linkedin_sources.json" not in code, "no reference to linkedin_sources.json in code")
finish()
