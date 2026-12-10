"""Retention for the files this pipeline generates. Only touches this folder, only the patterns below, only files older than the limit.

The live folder had no retention: reports/ grew by ~4,600 files and populations/ by 883 MB without bound, and no log was ever rotated.
Never touched: reports/cycle_status.json, reports/evidence/, reports/build/, anything not matching a pattern.
"""

import gzip
import os
import re
import shutil
import time
from pathlib import Path

from config.settings import REPORTS_DIR, ROOT, get

LOG_MAX_BYTES = int(get("GTM_LOG_MAX_MB", "50")) * 1024 * 1024
LOG_KEEP = int(get("GTM_LOG_KEEP", "5"))
RETAIN_REPORT_DAYS = int(get("GTM_RETAIN_REPORT_DAYS", "30"))
RETAIN_POPULATION_DAYS = int(get("GTM_RETAIN_POPULATION_DAYS", "14"))
STALE_PARTIAL_HOURS = 6

REPORT_PATTERNS = [re.compile(p) for p in (r"^map_[0-9_]+\.(json|md)$", r"^map_[0-9_]+_dry_run\.(json|md)$", r"^stage2_run_\d+\.json$",
                                           r"^stage2_qa_run\d+\.(json|md)$", r"^stage2_qa_run\d+_content_changed\.csv$",
                                           r"^metrics_build_\d+\.(json|md)$")]
POPULATION_PATTERN = re.compile(r"^(CYCLE|PUBLISHED)_.*\.(json|csv)$")


def _old(path, days, now):
    return (now - path.stat().st_mtime) > days * 86400


def rotate_logs(log_dir=None, now=None, dry_run=False):
    """copy-truncate: the writers keep their file handle (nohup >> redirects), so the file is copied to .1.gz and emptied in place"""
    log_dir = Path(log_dir or ROOT / "logs")
    out = []
    for p in sorted(log_dir.glob("*")):
        if not p.is_file() or p.suffix == ".gz" or re.search(r"\.\d+$", p.name) or p.stat().st_size <= LOG_MAX_BYTES:
            continue
        out.append(p.name)
        if dry_run:
            continue
        for i in range(LOG_KEEP, 0, -1):
            src, dst = p.with_name(f"{p.name}.{i}.gz"), p.with_name(f"{p.name}.{i + 1}.gz")
            if src.exists():
                if i == LOG_KEEP:
                    src.unlink()
                else:
                    os.replace(src, dst)
        with p.open("rb") as fi, gzip.open(p.with_name(f"{p.name}.1.gz"), "wb") as fo:
            shutil.copyfileobj(fi, fo)
        with p.open("r+b") as fh:
            fh.truncate(0)
    return out


def prune(now=None, dry_run=False, reports_dir=None, populations_dir=None, data_dir=None):
    now = now or time.time()
    reports_dir, populations_dir = Path(reports_dir or REPORTS_DIR), Path(populations_dir or ROOT / "populations")
    data_dir = Path(data_dir or ROOT / "data")
    removed = dict(reports=0, populations=0, partial_downloads=0, bytes=0)

    def rm(p, key):
        removed[key] += 1
        removed["bytes"] += p.stat().st_size
        if not dry_run:
            p.unlink()

    if reports_dir.is_dir():
        for p in reports_dir.iterdir():
            if p.is_file() and any(rx.match(p.name) for rx in REPORT_PATTERNS) and _old(p, RETAIN_REPORT_DAYS, now):
                rm(p, "reports")
    if populations_dir.is_dir():
        for p in populations_dir.iterdir():
            if p.is_file() and POPULATION_PATTERN.match(p.name) and _old(p, RETAIN_POPULATION_DAYS, now):
                rm(p, "populations")
    if data_dir.is_dir():                                          # a crashed download or a CSV that never loaded
        for p in data_dir.rglob("*"):
            if p.is_file() and (p.suffix == ".part" or p.suffix == ".csv") and (now - p.stat().st_mtime) > STALE_PARTIAL_HOURS * 3600:
                rm(p, "partial_downloads")
    return removed


def run(dry_run=False):
    return dict(rotated=rotate_logs(dry_run=dry_run), pruned=prune(dry_run=dry_run), dry_run=dry_run)
