"""Download GDELT v2 export / mentions / gkg files: md5-verified, unzipped, header prepended, written atomically.

Ported from Gdelt/download_gdelt.py with these changes:
  * every CSV and the manifest are written to a temp name and os.replace()d, so a reader (the ingest step) never sees a partial file;
  * the unit of work is an explicit list of masterlist entries chosen by the caller (the acquire loop skips files the database already
    has, so nothing already loaded is downloaded again);
  * the manifest is keyed by zip file name (unique across types) and pruned to the last MANIFEST_DAYS days.
"""

import hashlib
import io
import json
import os
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import config
from .schema import SCHEMAS

MANIFEST_DAYS = 14
PUBLISH_GRACE_MIN = 60          # GDELT lists a slot before its file can be fetched; a 404 this young is "not yet", not an error


class NotYetPublished(RuntimeError):
    pass


def _slot_age_min(ts, now=None):
    now = now or datetime.now(timezone.utc)
    return (now - datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)).total_seconds() / 60


def make_session(pool_size=8):
    """Session with backoff: a bare get() silently drops files on any recurring schedule. The pool must cover the thread count."""
    s = requests.Session()
    retry = Retry(total=4, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504), allowed_methods=("GET",))
    adapter = HTTPAdapter(max_retries=retry, pool_connections=pool_size, pool_maxsize=pool_size)
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    return s


def fetch_verified(session, url, md5, size):
    """GET the zip and prove it is byte-identical to what the master list advertises (md5 is of the ZIP, so check before unzipping)."""
    last = None
    for attempt in (1, 2):
        resp = session.get(url, timeout=60)
        resp.raise_for_status()
        body = resp.content
        got = hashlib.md5(body).hexdigest()
        if got == md5 and len(body) == size:
            return body, got
        last = f"md5 expected={md5} got={got}, size expected={size} got={len(body)} (attempt {attempt})"
    raise RuntimeError(f"checksum mismatch: {last}")


def csv_name(ts, ftype):
    return f"{ts}.{ftype}.csv"


def csv_path(ts, ftype):
    return config.DATA_DIR / ftype / csv_name(ts, ftype)


def load_manifest():
    try:
        return json.loads(config.MANIFEST.read_text())
    except (OSError, ValueError):
        return {}


def save_manifest(manifest):
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=MANIFEST_DAYS)).strftime("%Y%m%d%H%M%S")
    keep = {k: v for k, v in manifest.items() if k[:14] >= cutoff}
    tmp = config.MANIFEST.with_suffix(".tmp")
    tmp.write_text(json.dumps(keep, indent=1, sort_keys=True))
    os.replace(tmp, config.MANIFEST)


def _atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def download_one(session, entry, manifest, lock):
    """-> 'downloaded' | 'skip'. entry = (ts, ftype, size, md5, url, zip_name)"""
    ts, ftype, size, md5, url, zip_name = entry
    out = csv_path(ts, ftype)
    with lock:
        existing = manifest.get(zip_name)
    if existing and existing.get("downloaded") and out.exists():
        return "skip"
    try:
        zip_bytes, md5_actual = fetch_verified(session, url, md5, size)
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 404 and _slot_age_min(ts) < PUBLISH_GRACE_MIN:
            raise NotYetPublished(f"{zip_name} is listed but not downloadable yet") from exc
        raise
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = zf.namelist()
        if len(names) != 1:
            raise RuntimeError(f"unexpected zip contents for {url}: {names}")
        body = zf.read(names[0])
    data = ("\t".join(SCHEMAS[ftype]) + "\n").encode() + body
    _atomic_write(out, data)
    with lock:
        manifest[zip_name] = {"url": url, "md5_zip": md5, "md5_zip_actual": md5_actual, "md5_verified": True, "zip_size_bytes": size,
                              "csv_path": str(out), "csv_size_bytes": len(data), "downloaded": True,
                              "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    return "downloaded"


def download_entries(entries, workers=8, session=None, log=print):
    """Download the given masterlist entries in parallel. -> dict(downloaded, skip, error, errors={zip_name: msg}, ok=[entries available on disk])"""
    session = session or make_session(workers)
    manifest = load_manifest()
    lock = threading.Lock()
    counts = dict(downloaded=0, skip=0, error=0, pending=0, errors={}, ok=[])
    if not entries:
        return counts
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(download_one, session, e, manifest, lock): e for e in entries}
        for i, fut in enumerate(as_completed(futs), 1):
            e = futs[fut]
            try:
                counts[fut.result()] += 1
                counts["ok"].append(e)
            except NotYetPublished:
                counts["pending"] += 1                                          # retried next cycle; not a failure
            except Exception as exc:                                            # noqa: BLE001 (one bad file must not stop the rest)
                counts["error"] += 1
                counts["errors"][e[5]] = f"{type(exc).__name__}: {exc}"[:200]
                log(f"download ERROR {e[5]}: {exc}")
            if i % 50 == 0:
                with lock:
                    save_manifest(manifest)
    with lock:
        save_manifest(manifest)
    counts["ok"].sort(key=lambda e: (e[0], e[1]))
    return counts


def mark_ingested(zip_names):
    """Record that these files are loaded (audit only; the database's processed-files table is the source of truth)."""
    manifest = load_manifest()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for z in zip_names:
        if z in manifest:
            manifest[z]["ingested_at"] = now
    save_manifest(manifest)
