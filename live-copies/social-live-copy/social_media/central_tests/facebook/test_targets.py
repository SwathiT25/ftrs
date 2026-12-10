import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from _b_helpers import *

ns = {"load_target_rows": __import__("target_store").load_target_rows}
extract_funcs(f"{SM}/facebook/src/facebook_data.py", ["_load_keywords"], ns)
kw = ns["_load_keywords"]()
ref = [k["keyword"] for k in ref_json("facebook/config/config.json")["TREND_KEYWORDS"] if k.get("enabled", True)]
check(len(kw) > 0 and len(kw) >= len(ref), f"facebook keywords enabled count db={len(kw)} file={len(ref)} (scratch DB has {len(kw)-len(ref)} extra: {sorted(set(kw)-set(ref))})")
check(set(ref) <= set(kw) and is_subsequence(ref, kw), "facebook keywords: every config.json keyword present, same relative order")

ns = {"load_target_rows": ns["load_target_rows"]}
extract_funcs(f"{SM}/facebook/src/facebook_profile_data.py", ["_load_profiles"], ns)
pr = ns["_load_profiles"]()
refp = [p for p in ref_json("facebook/config/facebook_profile.json")["PROFILES"] if p.get("enabled", True)]
# every enabled config profile (150, incl. pages that share a display name) must be loaded;
# repeated display names carry their URL slug in the DB value, so compare by URL and id
exp = refp
print(f"NOTE config has {len(refp)} enabled profiles")
check(len(pr) == len(exp) and len(pr) > 0, f"facebook profiles enabled count db={len(pr)} file={len(exp)}")
check({p["url"] for p in pr} == {p["url"] for p in exp}, "facebook profile URLs identical (all pages kept)")
check({p["id"] for p in pr} == {p["id"] for p in exp}, "facebook profile ids (src_id) identical")
check(all(p["enabled"] for p in pr), "facebook profiles all enabled=True")
src = open(f"{SM}/facebook/src/facebook_data.py").read() + open(f"{SM}/facebook/src/facebook_profile_data.py").read()
check('config["TREND_KEYWORDS"]' not in src and 'config["PROFILES"]' not in src, "no target list read from config files any more")
finish()
