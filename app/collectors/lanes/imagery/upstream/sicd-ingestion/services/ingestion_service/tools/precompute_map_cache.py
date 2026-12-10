#!/usr/bin/env python3
"""Pre-build the /analysis/map responses so page loads never compute them.

Builds (and saves to outputs/map_cache/) the exact requests the UI makes:
  source=dnb      region=regional limit=6000   for every available night
  source=quality  region=regional limit=6000   for every available night + "range"
Only missing or stale results are computed (each is stamped with its input files' mtime/size), so the daily
pipeline run only builds the new night. Peak memory ~2-4 GB, one request at a time.

Usage:  python tools/precompute_map_cache.py [YYYY-MM-DD ...] [--force]
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ["JPSS_NO_SCHEDULER"] = "1"      # importing the API must never start the NASA download scheduler
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    force = "--force" in sys.argv
    from jpss_live import api

    nights = args or list(api._available_dnb_dates())
    jobs = [("dnb", n) for n in nights] + [("quality", n) for n in nights]
    if not args:
        jobs.append(("quality", "range"))
    done = skipped = failed = 0
    for source, night in jobs:
        t0 = time.time()
        try:
            stamp = api._analysis_map_stamp(night, source)
            if stamp is None:
                print(f"[skip]  {source:7s} {night}: inputs not available", flush=True)
                skipped += 1
                continue
            if not force and api._map_disk_get(night, 6000, "regional", source, stamp) is not None:
                print(f"[fresh] {source:7s} {night}: already cached", flush=True)
                skipped += 1
                continue
            result = api._analysis_map_compute(night, 6000, "regional", source, None, None, None, None)
            api._map_disk_put(night, 6000, "regional", source, stamp, result)
            print(f"[built] {source:7s} {night}: {result.get('total', 0)} cells, {time.time() - t0:.1f}s", flush=True)
            done += 1
        except Exception as exc:  # one bad night must not stop the rest
            print(f"[FAIL]  {source:7s} {night}: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
            failed += 1
        if api._LIBC is not None:
            try:
                api._LIBC.malloc_trim(0)
            except Exception:
                pass
    print(f"\nmap cache: built {done}, already fresh/skipped {skipped}, failed {failed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
