"""Telegram: channels + aggression keywords from monitor_targets, run() recorded via central_run.
Run: python3 central_tests/telegram/test_telegram_central.py"""
import os, sys, json, logging, tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import MagicMock
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupc_common import *

stub_modules("apscheduler", "apscheduler.schedulers", "apscheduler.schedulers.blocking", "telethon")
sys.path.insert(0, str(SM_ROOT / "telegram"))
import telegram_pipeline as t

# ---- (a) loaders ----
ref = ref_json("telegram/config/config.json")
conn = db(); cur = conn.cursor()
cur.execute("SELECT id,value,url,external_id FROM monitor_targets WHERE platform='telegram' AND target_type='channel' AND enabled ORDER BY sort_order,id")
db_ch = cur.fetchall()
ch = t._load_channel_targets()
check(f"telegram: channel count == enabled DB rows ({len(ch)})", len(ch) == len(db_ch))
check("telegram: channel dicts {id,name,url,channel_id,enabled}", all({"id", "name", "url", "enabled"} <= set(x) for x in ch))
want = {(x.get("channel_id") or x["name"]).casefold() for x in ref["channels"] if x.get("enabled", True)}
have = {(x.get("channel_id") or x["name"]).casefold() for x in ch}
check(f"telegram: every enabled file channel present ({len(want)} file / {len(have)} db)", want <= have, str(sorted(want - have)))
disabled = {(x.get("channel_id") or x["name"]).casefold() for x in ref["channels"] if not x.get("enabled", True)}
check("telegram: disabled file channels are not loaded", not (disabled & have), str(sorted(disabled & have)))
# run() resolves a channel as channel_id or name
check("telegram: channel_id (@handle) present for imported rows", all((x.get("channel_id") or x["name"]) for x in ch))
ag = t._load_aggression_keywords()
check(f"telegram: aggression keywords match file ({len(ag)})", casefold_set(ref["aggression_keywords"]) <= casefold_set(ag) and len(ag) >= len(set(map(str.casefold, ref["aggression_keywords"]))))

# ---- (b) run() wiring with everything external stubbed ----
tmp = Path(tempfile.mkdtemp())
cfg = {"telegram_settings": {"api_id": 1, "api_hash": "x", "channel_batch_size": 5}, "channels": [{"name": "FILE_ONLY"}],
       "filters": {"keywords": [], "hashtags": []}, "aggression_keywords": ["FILE_ONLY_KW"]}
(tmp / "config.json").write_text(json.dumps(cfg))
(tmp / "session.session").write_text("")
t.CONFIG_FILE = tmp / "config.json"; t.SESSION_NAME = str(tmp / "session"); t.LOGS_DIR = tmp / "logs"; t.LOGS_DIR.mkdir()
t.psycopg2 = MagicMock()                                  # fake DB connection for the legacy run record
seen = {}
t._load_existing_ids = lambda conn, log: set()
t._save_json_output = lambda *a, **k: None
def scenario(records=0, inserted=0, boom=None, warn=None, err=None, load_boom=None):
    async def fake_all(config, existing, log):
        seen["channels"] = [c.get("channel_id") or c["name"] for c in config["channels"]]
        seen["aggr"] = config["aggression_keywords"]
        if warn: log.warning(warn)
        if err: log.error(err)
        if boom: raise boom
        return [{"id": i} for i in range(records)], {"batches_run": [0], "total_batches": 1, "channels_run": 7}
    t._run_all_channels = fake_all
    t._insert_records = lambda conn, recs, log: inserted
    return t.run(str(tmp / "out"))
t0 = datetime.now(timezone.utc) - timedelta(seconds=5)
scenario(records=10, inserted=4, warn="central-test-warning")                     # SUCCESS
scenario(boom=RuntimeError("central-test-fail"), err="central-test-error")        # swallowed by run() -> FAILED
check("telegram: run() used DB channels, not config.json's", "FILE_ONLY" not in seen["channels"] and len(seen["channels"]) == len(ch))
check("telegram: run() used DB aggression keywords", "FILE_ONLY_KW" not in seen["aggr"] and len(seen["aggr"]) == len(ag))
orig = t._load_channel_targets
def crash(): raise RuntimeError("central-test-crash")
t._load_channel_targets = crash
try:
    scenario(); raised = False
except RuntimeError as e:
    raised = str(e) == "central-test-crash"
t._load_channel_targets = orig
check("telegram: unexpected exception propagates unchanged", raised)
from target_store import TargetStoreError
rows = runs_for(conn, "telegram", t0)
st = [r[1] for r in rows]
check("telegram: 3 central runs", len(rows) == 3, str(rows))
check("telegram: statuses SUCCESS / FAILED / FAILED", st == ["SUCCESS", "FAILED", "FAILED"], str(st))
if len(rows) == 3:
    r = rows[0]
    check(f"telegram: counters targets_loaded={r[2]} processed={r[3]} seen={r[4]} saved={r[5]} dup={r[6]}",
          (r[2], r[3], r[4], r[5], r[6]) == (len(ch), 7, 10, 4, 6), str(r))
    check("telegram: scraper_name telegram_channel_monitor / target_type", r[8] == "telegram_channel_monitor")
    e0, e1, e2 = (entries_for(conn, x[0]) for x in rows)
    check("telegram: WARNING (propagate=False logger) reached platform_log_entries", any(l == "WARNING" and "central-test-warning" in m for l, m in e0), str(e0[:5]))
    check("telegram: ERROR reached platform_log_entries", any(l == "ERROR" and "central-test-error" in m for l, m in e1), str(e1[:6]))
    check("telegram: swallowed failure has errors>=1", rows[1][7] >= 1, str(rows[1]))
txt = monthly_file_text("telegram", "telegram")
check("telegram: monthly file under temp logs root has warning", "central-test-warning" in txt)
cleanup(conn, [str(r[0]) for r in rows]); conn.close()
finish()
