import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from _b_helpers import *

lt = __import__("target_store").load_target_rows
ns = {"load_target_rows": lt}
extract_funcs(f"{SM}/instagram/src/instagram.py", ["_load_hashtags"], ns)
ht = ns["_load_hashtags"]()
ref = [t["keyword"] for t in ref_json("instagram/config/hashtags.json")["hashtags"] if t.get("enabled", True)]
seen, exp = set(), []
for v in ref:
    if v.strip().casefold() not in seen:
        seen.add(v.strip().casefold()); exp.append(v.strip())
print(f"NOTE hashtags.json enabled={len(ref)} deduped(lower)={len(exp)} db={len(ht)}")
check(len(ht) > 0 and set(exp) <= set(ht) and is_subsequence(exp, ht), "instagram hashtags: all config.json hashtags present, same relative order")
check(len(ht) >= len(exp), f"instagram hashtags enabled count db={len(ht)} >= file(dedup)={len(exp)}")

ns = {"load_target_rows": lt}
extract_funcs(f"{SM}/instagram/src/monitor_profiles.py", ["_load_profiles"], ns)
pr = ns["_load_profiles"]()
refp = [p["profile"] for p in ref_json("instagram/config/profiles.json")["profiles"] if p.get("enabled", True)]
check(sorted(pr) == sorted(refp), f"instagram profiles same set db={len(pr)} file={len(refp)}")
print("NOTE profile ORDER", "same as" if pr == refp else "differs from (DB sort_order)", "config/profiles.json")
src = open(f"{SM}/instagram/src/instagram.py").read() + open(f"{SM}/instagram/src/monitor_profiles.py").read()
check('CONFIG["hashtags"]' not in src and 'CONFIG.get("profiles"' not in src, "no target list read from config files any more")
finish()
