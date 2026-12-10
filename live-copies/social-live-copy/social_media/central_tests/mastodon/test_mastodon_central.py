"""Mastodon: hashtags from monitor_targets + MastodonPipelineRunLogger mirrored centrally.
Run: python3 central_tests/mastodon/test_mastodon_central.py"""
import os, sys, json, logging, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupc_common import *

stub_modules("sqlalchemy")   # not installed here; legacy DB writes become no-ops
sys.path.insert(0, str(SM_ROOT / "Mastodon_Social" / "src"))
import mastodon as m   # Mastodon_Social/src/mastodon.py (adds Mastodon_Social/utils to sys.path)

# ---- (a) load_config ----
ref = ref_json("Mastodon_Social/config/hashtag.json")
# settings stay in the config file: use a temp copy WITHOUT the hashtag list to prove the list is not read from it
tmp = Path(tempfile.mkdtemp()) / "hashtag.json"
tmp.write_text(json.dumps({k: v for k, v in ref.items() if k != "hashtags"} | {"hashtags": [{"id": 1, "keyword": "FILE_ONLY_TAG", "enabled": True}]}))
m.CONFIG_PATH = tmp
class PL:
    def __init__(self): self.w = []
    def warning(self, msg): self.w.append(msg)
cfg = m.load_config(logging.getLogger("t"), PL())
tags = cfg["hashtags"]
conn = db(); cur = conn.cursor()
cur.execute("SELECT id,value,extra FROM monitor_targets WHERE platform='mastodon' AND target_type='hashtag' AND enabled ORDER BY sort_order,id")
db_rows = cur.fetchall()
check("mastodon: hashtag list comes from the DB, not the file", "FILE_ONLY_TAG" not in [t["keyword"] for t in tags])
check(f"mastodon: hashtag count == enabled DB rows ({len(tags)})", len(tags) == len(db_rows))
check("mastodon: keywords in DB order", [t["keyword"] for t in tags] == [r[1] for r in db_rows])
check("mastodon: every file hashtag present", casefold_set(h["keyword"] for h in ref["hashtags"]) <= casefold_set(t["keyword"] for t in tags),
      "missing: %s" % (casefold_set(h["keyword"] for h in ref["hashtags"]) - casefold_set(t["keyword"] for t in tags)))
check("mastodon: entries are {id:int, keyword, enabled}", all(isinstance(t["id"], int) and t["enabled"] is True for t in tags))
check("mastodon: ids unique (validate_config passes)", len({t["id"] for t in tags}) == len(tags))
try:
    m.validate_config(cfg, logging.getLogger("t")); ok = True
except Exception as e:
    ok = False
check("mastodon: validate_config accepts the DB-built config", ok)
check("mastodon: select_enabled_hashtags sorted by id", [e["id"] for e in m.select_enabled_hashtags(cfg)] == sorted(e["id"] for e in tags))
check("mastodon: non-target settings kept from file (hashtags_per_run/window_hours/limit_per_request/max_pages_per_run)",
      all(cfg.get(k) == ref.get(k) for k in ("hashtags_per_run", "window_hours", "limit_per_request", "max_pages_per_run")))
# src_id preserved when the importer stored it (cursor stability): simulate with a rolled-back-style temp row
cur.execute("INSERT INTO monitor_targets(platform,target_type,value,group_name,enabled,extra) VALUES ('mastodon','hashtag','zz_central_test_tag','general',true,'{\"src_id\": 99991}') RETURNING id")
tid = cur.fetchone()[0]
try:
    t2 = {t["keyword"]: t for t in m.load_config(logging.getLogger("t"), PL())["hashtags"]}
    check("mastodon: extra.src_id used as stable id", t2["zz_central_test_tag"]["id"] == 99991)
finally:
    cur.execute("DELETE FROM monitor_targets WHERE id=%s", (tid,))

# ---- (b) logging ----
from MastodonPipelineRunLogger import MastodonPipelineRunLogger as P
check("mastodon MastodonPipelineRunLogger decorated with central_bridge", getattr(P, "_central_bridge_platform", None) == "mastodon")
def ok(l):
    l.set_items_enabled_total(4); l.increment_items_processed(); l.increment_posts_new(4)
    l.warning("central-test-warning"); l.finish_success()
def partial(l):
    l.set_items_enabled_total(3); l.increment_posts_new(1)
    l.log_run_error("central-test-error"); l.log_error(ValueError("boom")); l.finish_partial_success()
def crash(l): l.set_items_enabled_total(2)
drive_legacy_logger(P, "mastodon", "Mastodon_Social", dict(
    start=lambda l: l.start(), ok=ok, partial=partial, crash=crash,
    expect_loaded=4, expect_saved=4, warn_text="central-test-warning"))
conn.close()
finish()
