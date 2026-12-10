"""Bulk-load JSONL files into fact_checks (idempotent upsert by id).
usage: python load_jsonl.py FILE [FILE ...] [--skip-urls-present]
  --skip-urls-present: ignore rows whose url is already in the table (legacy files that use a different id scheme)"""
import json
import sys
import db

files = [a for a in sys.argv[1:] if not a.startswith("--")]
skip = "--skip-urls-present" in sys.argv
c = db.connect()
rid = db.run_start(c, "load")
total = 0
have = set()
if skip:
    with c.cursor() as cur:
        cur.execute("SELECT rtrim(url, '/') FROM fact_checks WHERE url <> ''")
        have = {x[0] for x in cur.fetchall()}
for f in files:
    batch, n, bad, skipped = [], 0, 0, 0
    for line in open(f, encoding="utf-8"):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            bad += 1
            continue
        if skip and (r.get("url") or "").rstrip("/") in have:
            skipped += 1
            continue
        batch.append(r)
        if len(batch) >= 5000:
            n += db.upsert(c, batch)
            batch = []
    if batch:
        n += db.upsert(c, batch)
    print(f"{f}: new={n} unparsable={bad} skipped_existing_url={skipped}", flush=True)
    total += n
db.run_end(c, rid, "ok", total, " ".join(files))
print("total new", total)
