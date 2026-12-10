#!/usr/bin/env python3
"""Auto-import ACLED website exports dropped into an inbox folder (run from cron).

  inbox/            put downloaded .csv files here
  inbox/processed/  successfully imported files (timestamped)
  inbox/failed/     files that could not be imported (see logs/watch_imports.log)

File type is detected from the header:
  has event_id_cnty            -> event-level  -> scripts/import_csv.py      (raw.acled_events + JSON batches)
  has week + events columns    -> aggregated   -> scripts/import_aggregated.py (raw.acled_weekly_aggregated)
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
INBOX = BASE / "inbox"
DONE, FAILED = INBOX / "processed", INBOX / "failed"
LOG_DIR = BASE / "logs"
for d in (INBOX, DONE, FAILED, LOG_DIR):
    d.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s",
                    handlers=[logging.FileHandler(LOG_DIR / "watch_imports.log"), logging.StreamHandler(sys.stdout)])
log = logging.getLogger("watch_imports")


def detect(path: Path) -> str | None:
    with path.open("r", encoding="utf-8-sig", newline="") as h:
        first = h.readline()
    delim = max(("\t", ",", ";"), key=first.count)
    cols = {c.strip().strip('"') for c in first.rstrip("\r\n").split(delim)}
    if "event_id_cnty" in cols:
        return "import_csv.py"
    if {"week", "events", "fatalities"} <= cols:
        return "import_aggregated.py"
    return None


def main() -> int:
    files = sorted(p for p in INBOX.glob("*.csv") if p.is_file())
    if not files:
        log.info("Inbox empty: nothing to import (%s)", INBOX)
        return 0
    rc_total = 0
    for f in files:
        script = detect(f)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        if script is None:
            log.error("%s: unrecognized columns (not event-level or aggregated) -> failed/", f.name)
            shutil.move(str(f), FAILED / f"{stamp}_{f.name}")
            rc_total = 1
            continue
        log.info("%s -> %s", f.name, script)
        res = subprocess.run([sys.executable, str(BASE / "scripts" / script), str(f)],
                             cwd=str(BASE / "scripts"), capture_output=True, text=True)
        tail = (res.stdout.strip().splitlines() or [""])[-1][:300]
        if res.returncode == 0:
            log.info("%s imported OK: %s", f.name, tail)
            shutil.move(str(f), DONE / f"{stamp}_{f.name}")
        else:
            log.error("%s FAILED (exit %s): %s %s", f.name, res.returncode, tail, res.stderr.strip()[-300:])
            shutil.move(str(f), FAILED / f"{stamp}_{f.name}")
            rc_total = 1
    return rc_total


if __name__ == "__main__":
    raise SystemExit(main())
