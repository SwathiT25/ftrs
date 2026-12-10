"""Incremental social run (Telegram / Instagram / WhatsApp fact-checker accounts) -> factchecker_db.
Replaces factcheck_scrape/incremental.py (which diffed against ../factcheckers.jsonl). Each platform resumes from its own
watermark (scrape_state.last_ok_at - overlap); a failed platform keeps its old watermark so nothing is skipped.
usage: social_incremental.py [telegram instagram whatsapp]"""
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
import db

PY = sys.executable   # was ROOT/fortress_env/bin/python, which does not exist in the container (the crawled runs died on it); the social half is off anyway
OVERLAP = timedelta(hours=12)
SCRIPTS = {"telegram": "run_telegram.py", "instagram": "run_instagram.py", "whatsapp": "run_whatsapp.py"}


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


def main():
    plats = sys.argv[1:] or list(SCRIPTS)
    conn = db.connect()  # short-lived connections only: the scrapers below can run for many minutes and the server drops idle sessions
    rid = db.run_start(conn, "social")
    raw = HERE / "raw_inc" / datetime.now().strftime("%Y%m%d_%H%M%S")
    raw.mkdir(parents=True, exist_ok=True)
    ok, sinces = {}, {}
    for p in plats:
        with conn.cursor() as cur:
            cur.execute("SELECT last_ok_at FROM scrape_state WHERE source=%s", (f"social:{p}",))
            r = cur.fetchone()
            if r and r[0]:
                since = r[0] - OVERLAP
            else:  # bootstrap: oldest per-source latest post already loaded, minus a day
                cur.execute("SELECT min(m) FROM (SELECT max(published) m FROM fact_checks WHERE platform=%s GROUP BY site) t", (p,))
                m = cur.fetchone()[0]
                since = (m - timedelta(days=1)) if m else datetime.now(timezone.utc) - timedelta(days=7)
        sinces[p] = since.astimezone(timezone.utc).replace(tzinfo=None).isoformat()
    conn.close()
    for p in plats:
        env = dict(os.environ, FC_SINCE=sinces[p], FC_RAW_DIR=str(raw))
        log(f"== {p} since {sinces[p]}")
        rc = subprocess.run(["xvfb-run", "-a", PY, "-u", str(HERE / SCRIPTS[p])], cwd=HERE, env=env).returncode
        wrote = any(raw.glob(f"{p}_*.jsonl"))  # a clean exit that wrote no output (login wall, blocked session) must not advance the watermark
        ok[p] = rc == 0 and wrote
        log(f"   {p} exit={rc} output_files={'yes' if wrote else 'NO'}")
    log("== LLM enrichment (new posts only)")
    subprocess.run([PY, "-u", str(HERE / "llm_enrich.py")], cwd=HERE, env=dict(os.environ, FC_RAW_DIR=str(raw)))
    os.environ["FC_RAW_DIR"] = str(raw)
    import common
    recs = []
    for f in sorted(raw.glob("*.jsonl")):
        for line in f.open(encoding="utf-8"):
            if line.strip():
                recs.append(common.remap(json.loads(line)))
    conn = db.connect()
    n = db.upsert(conn, recs)
    for p in plats:
        db.set_state(conn, f"social:{p}", "social", ok[p], sum(1 for r in recs if r["platform"] == p), None if ok[p] else "scraper exited non-zero")
    bad = [p for p in plats if not ok[p]]
    db.run_end(conn, rid, "ok" if not bad else "partial:" + ",".join(bad), n)
    for d in (HERE / "raw_inc").iterdir():  # keep two weeks of raw scrape output
        if d.is_dir() and time.time() - d.stat().st_mtime > 14 * 86400:
            shutil.rmtree(d, ignore_errors=True)
    log(f"done: {len(recs)} scraped, {n} new rows; failed={bad}")


if __name__ == "__main__":
    main()
