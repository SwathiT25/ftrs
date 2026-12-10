"""Acquisition settings. Everything resolves inside this folder (or an explicit env override); nothing outside it is read.

Env (all optional):
  GTM_RAW_SCHEMA        target schema for the raw GDELT tables              (default: raw)
  GTM_DATA_DIR          where downloaded CSVs are staged                    (default: <root>/data)
  GTM_KEEP_CSV          1 = keep each CSV after it is ingested              (default: 0; the disk is tight and the DB is the copy)
  GTM_LOOKBACK_HOURS    how far back every cycle looks for unprocessed files (default: 48; heals gaps without a watermark)
  GTM_MASTERLIST_URL    GDELT master file list
"""

import re
from datetime import timedelta, timezone
from pathlib import Path

from config.settings import ROOT, get

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")

STATE_DIR = ROOT / "state"
LOG_DIR = ROOT / "logs"
SOURCE_DIR = ROOT / "source_reff"
MASTERLIST = SOURCE_DIR / "masterfilelist.txt"
MASTERLIST_META = STATE_DIR / "masterlist.meta.json"
MANIFEST = STATE_DIR / "manifest.json"
MASTERLIST_URL = get("GTM_MASTERLIST_URL", "https://data.gdeltproject.org/gdeltv2/masterfilelist.txt")

DATA_DIR = Path(get("GTM_DATA_DIR") or ROOT / "data")
KEEP_CSV = (get("GTM_KEEP_CSV", "0") or "0").strip().lower() in ("1", "true", "yes", "on")
LOOKBACK_HOURS = int(get("GTM_LOOKBACK_HOURS", "48"))

# the three GDELT file types and the raw tables they land in (same names the live feed uses)
FTYPES = ("export", "mentions", "gkg")
TABLES = {"export": "gdelt_events", "mentions": "gdelt_mentions", "gkg": "gdelt_gkg"}
PROCESSED_TABLE = "gdelt_processed_files"     # file-level idempotency, keyed by the zip file name
DAY_LOG_TABLE = "gdelt_ingest_log"           # per-day summary, keyed (target_date, ftype); a day is the UTC+5:30 day
IST = timezone(timedelta(hours=5, minutes=30))
FILES_PER_DAY = 96

# advisory lock numbers in use by the pipeline: 1 metrics build, 2 cycle, 3 publication (tmc/publication.py). Acquisition uses 10 and 11.
LOCK_INGEST_N = 10
LOCK_MASTERLIST_N = 11


def raw_schema(override=None):
    s = override or get("GTM_RAW_SCHEMA", "raw")
    if not _SCHEMA_RE.match(s):
        raise ValueError(f"invalid raw schema name {s!r}")
    return s
