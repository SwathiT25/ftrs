"""GDELT master file list: refresh (atomic, conditional) and tail-reading.

The list is ~125 MB of history that only grows at the end, so entries are read from the tail instead of parsing the whole file every cycle.
A refresh never leaves a half-written file: it streams to a temp file, validates it, then os.replace()s it. A conditional GET (ETag /
Last-Modified) skips the 125 MB transfer when nothing changed. Staleness is measured by the newest entry's timestamp, not the file mtime,
because a stale list makes acquisition report "nothing new" forever without erroring.
"""

import json
import os
import re
import time
from datetime import datetime, timezone

import requests

from . import config

LINE_RE = re.compile(r"^(\d+) ([0-9a-f]{32}) (http\S*/(\d{14})\.(export|mentions|gkg)\.(?:CSV|csv)\.zip)$")


def parse_line(line):
    """-> (ts, ftype, size, md5, url, zip_name) or None"""
    m = LINE_RE.match(line.strip())
    if not m:
        return None
    size, md5, url, ts, ftype = m.groups()
    return ts, ftype, int(size), md5, url, url.rsplit("/", 1)[-1]


def read_entries(since_ts, path=None):
    """Entries whose 14-digit timestamp >= since_ts, oldest first, read from the end of the file."""
    path = path or config.MASTERLIST
    if not path.exists():
        return []
    size = path.stat().st_size
    chunk = 1 << 20
    with path.open("rb") as f:
        while True:
            start = max(0, size - chunk)
            f.seek(start)
            data = f.read(size - start).decode("utf-8", errors="replace")
            lines = data.split("\n")
            if start > 0:
                lines = lines[1:]                       # first line is cut off
            first = next((parse_line(x) for x in lines if parse_line(x)), None)
            if start == 0 or (first and first[0] < since_ts):
                break
            chunk *= 4
    out = [e for e in (parse_line(x) for x in lines) if e and e[0] >= since_ts]
    out.sort(key=lambda e: (e[0], e[1]))
    return out


def newest_ts(path=None):
    """Timestamp of the newest entry in the list (last parseable line), or None."""
    path = path or config.MASTERLIST
    if not path.exists() or path.stat().st_size == 0:
        return None
    size = path.stat().st_size
    with path.open("rb") as f:
        f.seek(max(0, size - 65536))
        tail = f.read().decode("utf-8", errors="replace").split("\n")
    for line in reversed(tail):
        e = parse_line(line)
        if e:
            return e[0]
    return None


def lag_minutes(path=None, now=None):
    """Minutes between now (UTC) and the newest entry's timestamp; None when there is no list. Never negative: GDELT lists a slot up to
    ~10 minutes before the clock reaches its timestamp."""
    ts = newest_ts(path)
    if not ts:
        return None
    now = now or datetime.now(timezone.utc)
    t = datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    return max(0.0, (now - t).total_seconds() / 60.0)


def _read_meta():
    try:
        return json.loads(config.MASTERLIST_META.read_text())
    except (OSError, ValueError):
        return {}


def _write_meta(meta):
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = config.MASTERLIST_META.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=1, sort_keys=True))
    os.replace(tmp, config.MASTERLIST_META)


OVERLAP = 4096


def _try_append(url, path, session, timeout):
    """Fetch only the bytes added since the local copy was written (the list is append-only). The first OVERLAP bytes of the response
    must equal the local tail, otherwise the list was rewritten and the caller does a full download.
    -> dict(status='updated'|'unchanged', bytes) or None (not possible / not trustworthy)"""
    size = path.stat().st_size if path.exists() else 0
    if size <= OVERLAP:
        return None
    r = session.get(url, headers={"Range": f"bytes={size - OVERLAP}-"}, timeout=timeout)
    if r.status_code == 416:                                   # nothing beyond what we have
        return dict(status="unchanged", bytes=0)
    if r.status_code != 206:
        return None
    body = r.content
    with path.open("rb") as f:
        f.seek(size - OVERLAP)
        tail = f.read(OVERLAP)
    if len(body) < OVERLAP or body[:OVERLAP] != tail:
        return None
    extra = body[OVERLAP:]
    if not extra:
        return dict(status="unchanged", bytes=0)
    with path.open("ab") as f:                                 # a crash mid-append leaves a cut last line, which the parser ignores
        f.write(extra)                                         # and the next refresh overwrites (its overlap window covers it)
        f.flush()
        os.fsync(f.fileno())
    return dict(status="updated", bytes=len(extra))


def refresh(url=None, path=None, timeout=120, session=None):
    """Fetch the master list if it changed. -> dict(status=updated|unchanged|failed, bytes, newest_ts, lag_min, seconds, error)

    Validation before the swap: it must parse, end on an entry at least as new as the current file's, and not shrink. A failed or invalid
    download leaves the current file untouched.
    """
    url = url or config.MASTERLIST_URL
    path = path or config.MASTERLIST
    path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    meta = _read_meta()
    headers = {}
    if path.exists():
        if meta.get("etag"):
            headers["If-None-Match"] = meta["etag"]
        if meta.get("last_modified"):
            headers["If-Modified-Since"] = meta["last_modified"]
    s = session or requests
    tmp = path.with_name(path.name + ".new")
    res = dict(status="failed", bytes=0, newest_ts=newest_ts(path), lag_min=lag_minutes(path), seconds=0.0, error=None, mode="full")
    try:
        got = _try_append(url, path, s, timeout)
        if got is not None:
            res.update(status=got["status"], bytes=got["bytes"], mode="append", newest_ts=newest_ts(path), lag_min=lag_minutes(path))
            meta["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            meta.pop("etag", None)                              # the validators no longer describe the local bytes
            meta.pop("last_modified", None)
            _write_meta(meta)
            res["seconds"] = round(time.time() - t0, 2)
            return res
        r = s.get(url, headers=headers, timeout=timeout, stream=True)
        if r.status_code == 304:
            res["status"] = "unchanged"
            meta["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            _write_meta(meta)
        else:
            r.raise_for_status()
            n = 0
            with tmp.open("wb") as fh:
                for part in r.iter_content(1 << 20):
                    fh.write(part)
                    n += len(part)
            if n == 0:
                raise RuntimeError("empty master list download")
            new_ts = newest_ts(tmp)
            if not new_ts:
                raise RuntimeError("downloaded master list has no parseable entry")
            old_ts, old_size = newest_ts(path), (path.stat().st_size if path.exists() else 0)
            if old_ts and new_ts < old_ts:
                raise RuntimeError(f"downloaded list is OLDER than the current one ({new_ts} < {old_ts})")
            if old_size and n < old_size * 0.9:
                raise RuntimeError(f"downloaded list shrank ({n} < 90% of {old_size} bytes)")
            os.replace(tmp, path)
            meta.update(etag=r.headers.get("ETag"), last_modified=r.headers.get("Last-Modified"), bytes=n, newest_ts=new_ts,
                        checked_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            _write_meta(meta)
            res.update(status="updated", bytes=n, newest_ts=new_ts, lag_min=lag_minutes(path))
    except Exception as exc:                                                    # noqa: BLE001 (network, disk, validation: never swap)
        res["error"] = f"{type(exc).__name__}: {exc}"[:300]
        if tmp.exists():
            tmp.unlink()
    res["seconds"] = round(time.time() - t0, 2)
    return res
