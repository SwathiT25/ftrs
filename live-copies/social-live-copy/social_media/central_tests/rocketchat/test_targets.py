"""RocketChat: channels.get_enabled_channels reads monitor_targets (rocketchat/channel)."""
import sys, os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
sys.path.insert(0, str(SM_ROOT / "RocketChat"))
import target_store, channels

ref = ref_json("RocketChat/config/config.json")["CHANNELS"]
exp = [{"name": c["name"].strip(), "channel_id": c["channel_id"].strip()} for c in ref
       if c.get("enabled", True) is not False and c["name"].strip().lower() != "general"]
got = channels.get_enabled_channels()
check(f"channels loaded ({len(got)}; file enabled={len(exp)})", len(got) == len(exp) > 0)
check("same (name, channel_id) pairs in the same order", [(g["name"], g["channel_id"]) for g in got] == [(e["name"], e["channel_id"]) for e in exp])
check("dict shape {id,name,channel_id,enabled=True}", all(set(g) == {"id", "name", "channel_id", "enabled"} and g["enabled"] is True for g in got))
check("ids are the monitor_targets row ids (ints, unique)", all(isinstance(g["id"], int) for g in got) and len({g["id"] for g in got}) == len(got))
import tempfile, json
tmpcfg = Path(tempfile.mkdtemp()) / "config.json"
tmpcfg.write_text(json.dumps({"PAGE_SIZE": 50, "CHANNELS": [{"name": "ignored", "channel_id": "ignored"}]}))
channels.CONFIG_FILE = tmpcfg
st = channels.load_settings()
check("settings (PAGE_SIZE ...) still come from config.json", st["PAGE_SIZE"] == 50 and st["PAUSE_SECONDS"] == 1)
check("a CHANNELS list left in config.json is ignored", all(g["name"] != "ignored" for g in channels.get_enabled_channels()))
code = Path(channels.__file__).read_text()
check("CHANNELS list no longer read from the config file", '.get("CHANNELS")' not in code)

# validation behaviour is preserved on the DB rows
conn = db(); cur = conn.cursor(); mk = []
def add(value, ext, enabled=True):
    cur.execute("""INSERT INTO monitor_targets(platform,target_type,value,external_id,group_name,enabled,sort_order,extra)
                   VALUES('rocketchat','channel',%s,%s,'zz-test',%s,9999,'{}') RETURNING id""", (value, ext, enabled)); mk.append(cur.fetchone()[0])
try:
    add("zz dup id", got[0]["channel_id"])
    try:
        channels.get_enabled_channels(); ok = False
    except ValueError as e:
        ok = "Duplicate channel_id" in str(e)
    check("duplicate channel_id still rejected", ok)
    cur.execute("DELETE FROM monitor_targets WHERE id=%s", (mk.pop(),))
    add("zz disabled", "ZZ-DISABLED", False)
    check("disabled rows are skipped", all(g["channel_id"] != "ZZ-DISABLED" for g in channels.get_enabled_channels()))
    add("zz noid", None)
    try:
        channels.get_enabled_channels(); ok = False
    except ValueError as e:
        ok = "needs name and channel_id" in str(e)
    check("row without external_id (channel_id) rejected", ok)
finally:
    if mk:
        cur.execute("DELETE FROM monitor_targets WHERE id = ANY(%s)", (mk,))
os.environ["DB_PORT"] = "1"
try:
    channels.get_enabled_channels(); ok = False
except target_store.TargetStoreError:
    ok = True
check("fails closed when the DB is unreachable", ok)
finish()
