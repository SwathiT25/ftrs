"""Truth Social: keyword map from monitor_targets + TruthSocialPipelineLogger mirrored centrally.
Run: python3 central_tests/truthsocial/test_truthsocial_central.py"""
import os, sys, tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupc_common import *

stub_modules("sqlalchemy", "truthbrush")
TS = SM_ROOT / "truth_social"
sys.path.insert(0, str(TS))          # same as running `python collector.py` from that folder
import collector as c

# ---- own modules must not be shadowed by anything on the social_media root ----
import common as ts_common, utils as ts_utils
check("truthsocial: 'common' resolves to truth_social/common.py", Path(ts_common.__file__).resolve() == (TS / "common.py").resolve(), ts_common.__file__)
check("truthsocial: 'utils' resolves to truth_social/utils", Path(ts_utils.__file__).resolve().parent == (TS / "utils").resolve(), str(ts_utils.__file__))
check("truthsocial: social_media root is appended AFTER the script dir", sys.path.index(str(TS)) < sys.path.index(str(SM_ROOT)))

# ---- (a) load_keyword_map ----
ref = ref_json("truth_social/config/keywords.json")
conn = db(); cur = conn.cursor()
cur.execute("SELECT value,group_name FROM monitor_targets WHERE platform='truthsocial' AND target_type='keyword' AND enabled ORDER BY sort_order,id")
db_rows = cur.fetchall()
exp = {}
for v, g in db_rows: exp.setdefault(g or "general", []).append(v)
km = c.load_keyword_map()
check(f"truthsocial: map == DB rows grouped by group_name ({len(km)} topics, {sum(map(len, km.values()))} variants)", km == exp)
check("truthsocial: topic order = first appearance in DB order", list(km) == list(exp))
file_vals = [w for ws in ref.values() for w in ws]
loaded_vals = casefold_set(w for ws in km.values() for w in ws)
check(f"truthsocial: every variant of the config file is present ({len(file_vals)} file values)", casefold_set(file_vals) <= loaded_vals,
      str(sorted(casefold_set(file_vals) - loaded_vals)[:5]))
miss_topics = [t for t in ref if t not in km and ref[t]]
check("truthsocial: every non-empty file topic exists as a group", not miss_topics, str(miss_topics[:5]))
pairs_missing = sum(1 for t, ws in ref.items() for w in ws if t in km and w not in km[t])
print(f"INFO truthsocial: {pairs_missing} (topic,variant) pairs of the file are not under the same topic in the DB (cross-topic duplicate variants collapse in the importer)")
check("truthsocial: validation passes (dict of list[str])", all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in km.values()))

# ---- (b) logging ----
from utils.TruthSocialPipelineLogger import TruthSocialPipelineLogger as P
check("truthsocial TruthSocialPipelineLogger decorated with central_bridge", getattr(P, "_central_bridge_platform", None) == "truthsocial")

tmp = Path(tempfile.mkdtemp())
c.DATA_DIR = tmp / "data"; c.LOG_DIR = tmp / "logs"; c.DATA_DIR.mkdir(); c.LOG_DIR.mkdir()
c.configure_logging()                         # real handlers, propagate=False (as under __main__)
c.audit = lambda *a, **k: None
c.insert_all = lambda: {"inserted_or_updated": 3, "skipped_missing_id": 0}
c.time.sleep = lambda *_: None
t0 = datetime.now(timezone.utc) - timedelta(seconds=5)

def fake_live(posts, errors=0, aborted=False, warn=None, boom=None):
    def f(keyword_map, plog=None):
        if warn: c.logger.warning(warn)
        if boom: raise boom
        if errors: c.logger.error("central-test-error from collector logger")
        return posts, errors, 5, aborted
    return f
mk = lambda n: [{"topic": "t%d" % (i % 2), "post_id": str(i)} for i in range(n)]

c.collect_live = fake_live(mk(6), warn="central-test-warning")
c.run_collection("live", use_warp=False)                      # SUCCESS
c.collect_live = fake_live(mk(2), errors=3, aborted=True)
c.run_collection("live", use_warp=False)                      # blocked -> PARTIAL
c.collect_live = fake_live([], boom=RuntimeError("central-test-crash"))
try:
    c.run_collection("live", use_warp=False); raised = False
except RuntimeError as e:
    raised = str(e) == "central-test-crash"
check("truthsocial: exception propagates unchanged", raised)

rows = runs_for(conn, "truthsocial", t0)
check("truthsocial: 3 central runs recorded", len(rows) == 3, str(rows))
st = [r[1] for r in rows]
check("truthsocial: statuses SUCCESS / PARTIAL / FAILED", st == ["SUCCESS", "PARTIAL", "FAILED"], str(st))
if len(rows) == 3:
    check("truthsocial: targets_loaded == topic count", rows[0][2] == len(km), str(rows[0]))
    e0 = entries_for(conn, rows[0][0]); e1 = entries_for(conn, rows[1][0]); e2 = entries_for(conn, rows[2][0])
    check("truthsocial: WARNING from collector's own (propagate=False) logger reached DB", any(l == "WARNING" and "central-test-warning" in m for l, m in e0), str(e0[:5]))
    check("truthsocial: ERROR from collector logger reached DB", any(l == "ERROR" and "central-test-error" in m for l, m in e1), str(e1[:5]))
    check("truthsocial: crash recorded as ERROR line on the FAILED run", any(l == "ERROR" for l, m in e2), str(e2[:5]))
txt = monthly_file_text("truth_social", "truthsocial")
check("truthsocial: monthly file under temp logs root has the warning", "central-test-warning" in txt)
check("truthsocial: collector logger handler detached after run", not any(h.__class__.__name__ == "_H" for h in c.logger.handlers))
cleanup(conn, [str(r[0]) for r in rows]); conn.close()
finish()
