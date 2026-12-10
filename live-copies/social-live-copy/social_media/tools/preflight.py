"""Read-only readiness check: python/venv, database + central tables, targets per platform, tools, writable logs.
Writes nothing to the database.   Usage: .venv/bin/python tools/preflight.py"""
import os, shutil, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ok = True
def line(good, label, extra=""):
    global ok
    ok = ok and good
    print(("OK   " if good else "FAIL ") + label + (f"  {extra}" if extra else ""))
line(sys.prefix.endswith(".venv"), "running inside the folder's venv", sys.prefix)
for mod in ("psycopg2", "psycopg", "playwright", "telethon", "apify_client", "sqlalchemy", "selenium", "dotenv", "requests"):
    try:
        __import__(mod); line(True, f"import {mod}")
    except Exception as e:
        line(False, f"import {mod}", str(e)[:60])
from target_store import load_targets, load_target_rows
import psycopg2
try:
    from db_env import ensure_db_env
    ensure_db_env()
    c = psycopg2.connect(host=os.environ["DB_HOST"], port=int(os.environ["DB_PORT"]), dbname=os.environ["DB_NAME"],
                         user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"], connect_timeout=8,
                         options="-c default_transaction_read_only=on")
    cur = c.cursor()
    cur.execute("select current_database(), inet_server_addr()::text"); db, addr = cur.fetchone()
    line(True, "database reachable (read-only)", f"{db} @ {os.environ['DB_HOST']}:{os.environ['DB_PORT']}")
    for t in ("monitor_targets", "scraper_runs", "scraper_run_targets", "platform_log_files", "platform_log_entries"):
        cur.execute("select to_regclass(%s)", (t,)); line(cur.fetchone()[0] is not None, f"table {t}")
    cur.execute("select count(*) from pg_proc where proname in ('ensure_log_partition','prune_central_pipeline_logs','close_stale_scraper_runs')")
    line(cur.fetchone()[0] == 3, "central log functions (partition / prune / stale-run close)")
except Exception as e:
    line(False, "database", f"{type(e).__name__}: {str(e)[:80]}")
VOCAB = {"reddit": ["keyword", "source", "hashtag"], "facebook": ["keyword", "profile"], "instagram": ["hashtag", "profile"],
         "linkedin": ["keyword", "source"], "pinterest": ["keyword"], "snapchat": ["keyword"], "tiktok": ["keyword"],
         "truthsocial": ["keyword"], "telegram": ["channel"], "whatsapp": ["channel"], "youtube": ["keyword", "channel"],
         "mastodon": ["hashtag"], "baidu_tieba": ["keyword", "forum"], "baidu_video": ["keyword"], "baidu_image": ["keyword"],
         "discord": ["keyword", "server"], "element": ["channel"], "rocketchat": ["channel"], "twitter": ["username"],
         "weibo": ["keyword"], "chirpwire": ["hashtag"]}
for plat, types in VOCAB.items():
    try:
        counts = {t: len(load_targets(plat, t)) for t in types}
        line(all(v > 0 for v in counts.values()), f"enabled targets {plat}", str(counts))
    except Exception as e:
        line(False, f"targets {plat}", str(e)[:70])
for tool in ("xvfb-run", "google-chrome"):
    line(shutil.which(tool) is not None, f"tool {tool}")
bad = [p for p in ROOT.glob("*/logs") if not os.access(p, os.W_OK)]
line(not bad, "platform log folders writable", str([p.parent.name for p in bad]) if bad else "")
print("\nREADY" if ok else "\nNOT READY - fix the FAIL lines above")
sys.exit(0 if ok else 1)
