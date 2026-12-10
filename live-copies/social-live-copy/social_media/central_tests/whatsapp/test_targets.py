import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from _b_helpers import *
import logging

ns = {"load_target_rows": __import__("target_store").load_target_rows, "logger": logging.getLogger("t")}
extract_funcs(f"{SM}/whatsapp/whatsapp_scraper.py", ["load_channels"], ns)
ch = ns["load_channels"]()
refd = ref_json("whatsapp/config/whatsapp_channels.json")["channels"]
ref = [c["name"] for c in refd if c.get("enabled", True)]
print(f"NOTE whatsapp_channels.json total={len(refd)} enabled={len(ref)} db enabled={len(ch)}")
check(len(ch) > 0, "whatsapp channels loaded from DB")
check(len(ch) == len(ref), f"whatsapp enabled channel count db={len(ch)} file={len(ref)}")
check(set(ch) == set(ref), "whatsapp enabled channel names identical")
print("NOTE order", "same" if ch == ref else "differs (DB sort_order)")
code = open(f"{SM}/whatsapp/whatsapp_scraper.py").read()
check('CONFIG["whatsapp"]["channels"]' not in code and "CHANNELS_CONFIG_FILE" not in code, "both file fallbacks removed")
# fail-closed: bad DB -> TargetStoreError propagates (no fallback)
import target_store
old = os.environ["DB_PORT"]; os.environ["DB_PORT"] = "1"
try:
    ns["load_channels"](); ok = False
except target_store.TargetStoreError:
    ok = True
finally:
    os.environ["DB_PORT"] = old
check(ok, "whatsapp load_channels fails closed when the DB is unreachable")
finish()
