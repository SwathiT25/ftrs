"""BaiduImage: central_run('baidu-image') around run.main() with a stubbed client/translator (no network)."""
import sys, os, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
import target_store

sys.path.insert(0, str(SM_ROOT / "BaiduImage"))
import run as bi

tmp = Path(tempfile.mkdtemp(prefix="bi_run_"))
bi.LOG_DIR, bi.OUT_DIR, bi.CONFIG_DIR = tmp / "logs", tmp / "outputs", tmp / "config"
bi.CONFIG_DIR.mkdir()
check('source has @central_run("baidu-image", PIPELINE_NAME', source_has(Path(bi.__file__), '@central_run("baidu-image", PIPELINE_NAME'))

S = {"blocked": set(), "preflight": None, "no_zh": set(), "boom": False}


class FakeTranslator:
    def __init__(self, *a, **k): pass
    def to_chinese(self, kw): return None if kw in S["no_zh"] else "zh-" + kw
    def save(self): pass


class FakeClient:
    def __init__(self, *a, **k):
        if S["boom"]:
            raise RuntimeError("client exploded")
    def preflight(self): return S["preflight"]
    def sleep_between_requests(self): pass
    def fetch_page(self, zh, pn=0, rn=30):
        if zh in S["blocked"]:
            raise bi.BlockedError("blocked by fake")
        return [{"u": zh}, {"u": "shared"}]


bi.Translator, bi.BaiduImageClient = FakeTranslator, FakeClient
bi.build_record = lambda item, kw, zh, cat, run_id, now: {"image_hash": item["u"], "image_url": "x", "thumb_url": "y", "raw_data": {}}
kws = [k for k, _c in bi.load_keywords()[:3]]
conn = db()
ids = []


def go(*extra):
    t0 = now_minus(3)
    try:
        rc, exc = bi.main(["--max-keywords", "3", "--pages", "1", "--workers", "1", *extra]), None
    except BaseException as e:   # noqa
        rc, exc = None, e
    row = newest_run(conn, "baidu-image", t0)
    if row:
        ids.append(str(row[0]))
    return rc, exc, row


rc, exc, row = go()
check(f"success run: rc=0 and row SUCCESS {row[1:8] if row else row}", rc == 0 and row and row[1] == "SUCCESS")
check("counters: loaded=3 processed=3 collected=6 saved=4 (3 unique + 1 shared) dup=2", row[2:7] == (3, 3, 6, 4, 2), str(row))
ents = entries_for(conn, row[0])
check("INFO lines of the 'baidu_images' logger reached platform_log_entries (non-propagating logger)",
      any(l == "INFO" and "started" in m for l, m in ents), str(ents[:4]))
S["no_zh"] = {kws[0]}; S["blocked"] = {"zh-" + kws[1]}
rc, exc, row = go()
check(f"blocked keyword -> PARTIAL ({row[1] if row else None})", row and row[1] == "PARTIAL")
ents = entries_for(conn, row[0])
check("WARNING (no translation) reached central log", any(l == "WARNING" and "no Chinese translation" in m for l, m in ents), str(ents[:6]))
check("ERROR (Blocked on ...) reached central log", any(l == "ERROR" and "Blocked on" in m for l, m in ents))
S["no_zh"] = set(); S["blocked"] = set(); S["preflight"] = ConnectionError("down")
rc, exc, row = go()
check("preflight failure -> exit code 1 and run FAILED", rc == 1 and row and row[1] == "FAILED", f"{rc} {row}")
S["preflight"] = None; S["boom"] = True
rc, exc, row = go()
check("crash: exception propagates unchanged", isinstance(exc, RuntimeError) and str(exc) == "client exploded")
check("crash: run FAILED", row and row[1] == "FAILED", str(row))
S["boom"] = False
orig = bi.load_keywords
def bad(*a, **k): raise target_store.TargetStoreError("targets down")
bi.load_keywords = bad
rc, exc, row = go()
check("target load failure -> exit 1 (as before for config problems) and run FAILED", rc == 1 and row and row[1] == "FAILED", f"{rc} {row}")
bi.load_keywords = orig
txt = monthly_file_text("BaiduImage", "baidu-image")
check("monthly file BaiduImage/logs/baidu-image_YYYY-MM.log written under temp root", "Blocked on" in txt and len(txt.splitlines()) > 10)
cur = conn.cursor(); cur.execute("SELECT DISTINCT platform FROM platform_log_entries WHERE run_id::text = ANY(%s)", (ids,))
check("platform column = baidu-image", [r[0] for r in cur.fetchall()] == ["baidu-image"])
cleanup(conn, ids)
import shutil; shutil.rmtree(tmp, ignore_errors=True)
finish()
