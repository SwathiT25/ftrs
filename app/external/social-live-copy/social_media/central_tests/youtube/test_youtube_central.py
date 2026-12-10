"""YouTube: targets from monitor_targets + legacy PipelineRunLogger mirrored centrally.
Run: python3 central_tests/youtube/test_youtube_central.py"""
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupc_common import *

stub_modules("sqlalchemy", "sqlalchemy.exc")
for k in ("PG_HOST", "YOUTUBE_DB_HOST"): os.environ[k] = "127.0.0.1"
for k in ("PG_PORT", "YOUTUBE_DB_PORT"): os.environ[k] = "55432"
for k in ("PG_DBNAME", "YOUTUBE_DB_NAME"): os.environ[k] = "scratch_social"
for k in ("PG_USER", "YOUTUBE_DB_USER"): os.environ[k] = "scratch"
for k in ("PG_PASSWORD", "YOUTUBE_DB_PASSWORD"): os.environ[k] = "scratchpw"
sys.path.insert(0, str(SM_ROOT))   # YOUTUBE1.* package imports need social_media on the path
import requests, types
# the scraper modules GET https://www.youtube.com at import time; never hit the network in tests
requests.Session.get = lambda *a, **k: types.SimpleNamespace(status_code=200)

# ---- (a) loaders ----
import YOUTUBE1.scripts.keywordScraper_v4 as kw
import YOUTUBE1.scripts.channel_monitor_v4 as ch

# v2 scripts import a non-existent `youtube.utils` package (pre-existing, unrelated); stub it.
from unittest.mock import MagicMock
for n in ("youtube", "youtube.utils", "youtube.utils.PipelineRunLogger"):
    sys.modules.setdefault(n, MagicMock())
import YOUTUBE1.scripts.keywordScraper_v2 as kw2
import YOUTUBE1.scripts.channel_monitor_v2 as ch2

kw_file = ref_json("YOUTUBE1/config/youtube_keywords.json")["keywords"]
exp_kw = [i["keyword"] for i in kw_file if i.get("enabled", True)]
ch_file = ref_json("YOUTUBE1/config/youtube_channels.json")["channels"]
exp_ch = [c for c in ch_file if c.get("enabled", True)]

conn = db(); cur = conn.cursor()
cur.execute("SELECT value FROM monitor_targets WHERE platform='youtube' AND target_type='keyword' AND enabled ORDER BY sort_order,id")
db_kw = [r[0].strip() for r in cur.fetchall()]
cur.execute("SELECT id,value,url,external_id FROM monitor_targets WHERE platform='youtube' AND target_type='channel' AND enabled ORDER BY sort_order,id")
db_ch = cur.fetchall()

for label, mod in (("v4", kw), ("v2", kw2)):
    got = mod.load_keywords()
    check(f"youtube keywordScraper_{label}.load_keywords == enabled DB rows in order", got == db_kw)
    check(f"youtube keywordScraper_{label}: every enabled file keyword present (file {len(exp_kw)}, db {len(got)})",
          casefold_set(exp_kw) <= casefold_set(got))
for label, mod in (("v4", ch), ("v2", ch2)):
    got = mod.load_channels()
    check(f"youtube channel_monitor_{label}.load_channels count == enabled DB rows ({len(got)})", len(got) == len(db_ch))
    check(f"youtube channel_monitor_{label}: dict shape name/url/channel_id/enabled",
          all({"id", "name", "url", "enabled"} <= set(c) for c in got) and all(c["enabled"] for c in got))
    by_name = {c["name"]: c for c in got}
    ok = all(by_name.get(f["name"], {}).get("url") == f.get("url")
             and by_name.get(f["name"], {}).get("channel_id") == f.get("channel_id") for f in exp_ch)
    check(f"youtube channel_monitor_{label}: name/url/channel_id match the config file", ok)
conn.close()

# ---- (b) logging: legacy PipelineRunLogger is bridged ----
from YOUTUBE1.utils.PipelineRunLogger import PipelineRunLogger as P
check("youtube PipelineRunLogger is decorated with central_bridge", getattr(P, "_central_bridge_platform", None) == "youtube")
mk = lambda: P("youtube_test_run", "keyword")
def ok(l):
    l.set_items_loaded(4); l.increment_items_processed(); l.increment_items_processed()
    l.increment_rows_collected(10); l.increment_rows_inserted(4); l.increment_duplicates(6)
    l.warning("central-test-warning"); l.finish_success("done")
def partial(l):
    l.set_items_loaded(3); l.increment_rows_inserted(1)
    l.error("central-test-error"); l.exception(ValueError("boom"))
    l.finish_partial_success("partial")
def crash(l):
    l.set_items_loaded(2)   # never finished
drive_legacy_logger(mk, "youtube", "YOUTUBE1", dict(
    start=lambda l: l.start(), ok=ok, partial=partial, crash=crash,
    expect_loaded=4, expect_saved=4, warn_text="central-test-warning"))
finish()
