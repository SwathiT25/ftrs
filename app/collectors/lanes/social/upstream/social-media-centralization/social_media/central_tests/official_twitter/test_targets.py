"""Official_Twitter (review only): vocabulary twitter/username; DB rows vs config/username.json.
src.targets needs psycopg v3 (not installed); the same query is run with psycopg2 here."""
import sys, re
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
OT = SM_ROOT / "Official_Twitter"
code = (OT / "src/targets.py").read_text()
check('src/targets.py PLATFORM, TARGET_TYPE = "twitter", "username"', 'PLATFORM, TARGET_TYPE = "twitter", "username"' in code)
check("query orders by sort_order, id like target_store", "ORDER BY sort_order, id" in code)
conn = db(); cur = conn.cursor()
cur.execute("SELECT id,value,enabled FROM monitor_targets WHERE platform='twitter' AND target_type='username' ORDER BY sort_order,id")
rows = cur.fetchall()
ref = ref_json("Official_Twitter/config/username.json")
ref = ref["usernames"] if isinstance(ref, dict) and "usernames" in ref else ref
names = [(r["username"] if isinstance(r, dict) else r) for r in ref]
db_names = [v.strip().lstrip("@") for _i, v, _e in rows]
print(f"NOTE username.json={len(names)} db rows={len(rows)} enabled={sum(1 for r in rows if r[2])}")
check("every username of the file is a row in monitor_targets (case-insensitive)", {n.lower() for n in names} <= {n.lower() for n in db_names},
      str(sorted({n.lower() for n in names} - {n.lower() for n in db_names})[:5]))
check("live config/input.json uses usernames_source 'database' (targets from monitor_targets)",
      ref_json("Official_Twitter/config/input.json").get("usernames_source") == "database")
print("NOTE targets.py keeps its own fallbacks (SQLite saved list, then username.json) when the table is unreadable - "
      "not target_store's fail-closed behaviour; left unchanged (logging-only review)")
finish()
