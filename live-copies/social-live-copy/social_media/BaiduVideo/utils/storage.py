"""
utils/storage.py
================
File helpers for the JSONL archive and the DB-retry queue.

Why JSONL, not one big JSON array (review §3/§5): the old code loaded the
whole history, appended, and rewrote the file every run (O(total), growing
forever), swallowed read errors with ``old_data = []`` and then overwrote the
file with only the new run, and wrote non-atomically.  JSONL is append-only,
needs no read-back, and a crash can at worst leave one truncated last line.
"""

import json
import logging
import os
import tempfile
from pathlib import Path

log = logging.getLogger("BaiduVideoScraper")


def append_jsonl(path, records):
    """Append records, one JSON object per line, and fsync."""
    records = list(records)
    if not records:
        return 0
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return len(records)


def read_jsonl(path):
    """Return (records, bad_line_count).  Never raises on a corrupt line;
    the caller gets the count so it can be logged (nothing is silent)."""
    path = Path(path)
    if not path.exists():
        return [], 0
    records, bad = [], 0
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                bad += 1
    return records, bad


def atomic_write_text(path, content):
    """Write via temp file + os.replace so readers never see a half file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path, obj):
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def atomic_write_jsonl(path, records):
    atomic_write_text(path, "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in records))
