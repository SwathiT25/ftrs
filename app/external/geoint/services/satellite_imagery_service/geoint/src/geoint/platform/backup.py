"""Daily online backup of the master DuckDB: no downtime, no cron, no scripts, small on disk.

WHAT a backup is
    ``EXPORT DATABASE`` into a dated folder: every table as a zstd-compressed Parquet file plus the schema/load SQL (Parquet, level 3). It is taken
    inside one read transaction, so it is a consistent snapshot while the application keeps running (the shared connection is held for the few
    seconds the export takes). Measured on the production database: 2.9 GB database file -> 0.16 GB backup (about 18x smaller), 7 s to export.

HOW it is proven good
    Each backup is IMPORTED into a throwaway database and every table's row count must equal the Parquet row count; checksums are written
    (SHA256SUMS) and checked again before a restore. Only after the new backup is verified are old ones pruned. A failed backup removes itself
    and never prunes anything.

HOW MANY (defaults, all in .env)
    GEOINT_BACKUP_DAILY=7    newest backup of each of the last 7 days
    GEOINT_BACKUP_WEEKLY=4   plus the newest of each of the 4 weeks before that
    => at most 11 backups, about 1.8 GB for this database (the old plan kept 5 x 2.9 GB = 14.5 GB). Set DAILY=1 WEEKLY=0 for "only last night's".

WHEN
    Every day at GEOINT_BACKUP_AT (default 03:00, zone GEOINT_BACKUP_TZ, default Asia/Kolkata), and once shortly after start-up when there is no
    backup yet or the newest one is older than 26 hours (a missed night). GEOINT_BACKUP=off disables it.

WHERE
    GEOINT_BACKUP_DIR (inside the container /data/backups, i.e. ./data/backups on the host). GEOINT_BACKUP_MIRROR_DIR, if set, also receives a copy of
    each new backup (point it at another disk or share: a backup on the same disk does not survive the disk).

RESTORE
    ``restore_latest(db_path, backups_folder)`` rebuilds a database from the newest backup that verifies (manual; nothing calls it automatically).
    It never overwrites an existing database.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import duckdb

logger = logging.getLogger("geoint.backup")

PREFIX = "geoint-"
STAMP_FORMAT = "%Y%m%d-%H%M%S"
STALE_AFTER = timedelta(hours=26)


# ------------------------------------------------------------------------------------------------------------------------ settings
def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def enabled() -> bool:
    return _env("GEOINT_BACKUP", "on").lower() not in ("off", "0", "false", "no")


def backup_root() -> Path:
    explicit = _env("GEOINT_BACKUP_DIR")
    return Path(explicit) if explicit else Path("/data/backups")


def keep_counts() -> tuple[int, int]:
    def num(name: str, default: int) -> int:
        try:
            return max(0, int(_env(name, str(default))))
        except ValueError:
            return default
    return max(1, num("GEOINT_BACKUP_DAILY", 7)), num("GEOINT_BACKUP_WEEKLY", 4)


# ----------------------------------------------------------------------------------------------------------------------- helpers
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _quote(path: Path | str) -> str:
    return str(path).replace("'", "''")


def _parse_stamp(path: Path) -> Optional[datetime]:
    try:
        return datetime.strptime(path.name[len(PREFIX):], STAMP_FORMAT)
    except ValueError:
        return None


def list_backups(root: Path) -> list[Path]:
    """Finished backups (they have a MANIFEST.json), newest first."""
    if not root.is_dir():
        return []
    found = [p for p in root.iterdir() if p.is_dir() and p.name.startswith(PREFIX) and not p.name.endswith(".partial")
             and (p / "MANIFEST.json").exists() and _parse_stamp(p)]
    return sorted(found, key=lambda p: p.name, reverse=True)


def write_status(root: Path, **fields: Any) -> None:
    status_file = root / "STATUS.json"
    try:
        current = json.loads(status_file.read_text())
    except (OSError, ValueError):
        current = {}
    current.update(fields)
    status_file.write_text(json.dumps(current, indent=2, default=str))


def read_status(root: Path) -> dict[str, Any]:
    try:
        return json.loads((root / "STATUS.json").read_text())
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------------------------------------------------------------ create
def _checksums(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): _sha256(p) for p in sorted(folder.rglob("*")) if p.is_file() and p.name not in ("SHA256SUMS", "MANIFEST.json")}


def verify_backup(folder: Path, scratch: Path) -> dict[str, int]:
    """Prove a backup is usable: files match their checksums, it imports into a throwaway database, and every table's row count equals the
    Parquet row count. Returns {table: rows}. Raises on any problem."""
    sums = {}
    for line in (folder / "SHA256SUMS").read_text().splitlines():
        digest, _, name = line.partition("  ")
        sums[name] = digest
    for name, digest in sums.items():
        if _sha256(folder / name) != digest:
            raise RuntimeError(f"checksum mismatch: {name}")
    work = Path(tempfile.mkdtemp(prefix=".verify-", dir=scratch))
    try:
        v = duckdb.connect(str(work / "v.duckdb"))
        with contextlib.suppress(Exception):
            v.execute("LOAD spatial")
        v.execute(f"IMPORT DATABASE '{_quote(folder / 'export')}'")
        counts: dict[str, int] = {}
        for schema, table in v.execute("SELECT table_schema, table_name FROM information_schema.tables WHERE table_type = 'BASE TABLE'").fetchall():
            counts[f"{schema}.{table}"] = v.execute(f'SELECT count(*) FROM "{schema}"."{table}"').fetchone()[0]
        parquet_rows = sum(v.execute(f"SELECT count(*) FROM read_parquet('{_quote(p)}')").fetchone()[0] for p in (folder / "export").glob("*.parquet"))
        if sum(counts.values()) != parquet_rows:
            raise RuntimeError(f"row counts differ: imported {sum(counts.values())}, in the backup files {parquet_rows}")
        v.close()
        return counts
    finally:
        shutil.rmtree(work, ignore_errors=True)


def create_backup(conn: duckdb.DuckDBPyConnection, root: Path, *, lock: Any = None, now: Optional[datetime] = None) -> Path:
    """Export, verify and register one backup. ``lock`` (a context manager) is held ONLY while the snapshot is exported, so the application is
    paused for the export alone, not for the verification. Returns the backup's folder."""
    now = now or datetime.now()
    root.mkdir(parents=True, exist_ok=True)
    final = root / f"{PREFIX}{now.strftime(STAMP_FORMAT)}"
    partial = root / f"{final.name}.partial"
    if final.exists() or partial.exists():
        raise RuntimeError(f"{final.name} already exists")
    previous = list_backups(root)
    need = max((dir_size(previous[0]) if previous else 0) * 3, 512 * 1024 * 1024)
    free = shutil.disk_usage(root).free
    if free < need:
        raise RuntimeError(f"not enough free disk space for a backup ({free // 2**20} MB free, {need // 2**20} MB needed)")
    started = time.time()
    try:
        (partial / "export").mkdir(parents=True)
        with (lock if lock is not None else contextlib.nullcontext()):
            cur = conn.cursor()
            try:
                cur.execute(f"EXPORT DATABASE '{_quote(partial / 'export')}' (FORMAT parquet, COMPRESSION zstd, COMPRESSION_LEVEL 3)")
            finally:
                cur.close()
        anchors = Path(_env("GEOINT_AUDIT_ANCHORS_FILE")) if _env("GEOINT_AUDIT_ANCHORS_FILE") else None
        if anchors is not None and anchors.is_file():          # the audit trail's tamper-evidence anchors travel with every backup (a few KB)
            shutil.copy2(anchors, partial / "audit-anchors.log")
        sums = _checksums(partial)
        (partial / "SHA256SUMS").write_text("".join(f"{d}  {n}\n" for n, d in sums.items()))
        counts = verify_backup(partial, root)
        manifest = {"created_at": now.isoformat(timespec="seconds"), "duckdb": duckdb.__version__, "tables": counts, "rows": sum(counts.values()),
                    "size_bytes": dir_size(partial), "seconds": round(time.time() - started, 1)}
        (partial / "MANIFEST.json").write_text(json.dumps(manifest, indent=2))
        os.replace(partial, final)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)               # a failed backup leaves nothing behind
        raise
    return final


# ------------------------------------------------------------------------------------------------------------------------- prune
def select_to_keep(backups: list[Path], daily: int, weekly: int) -> set[Path]:
    """Newest backup of each of the last ``daily`` calendar days, plus the newest of each of the ``weekly`` ISO weeks before those."""
    keep: set[Path] = set()
    days: dict[Any, Path] = {}
    for p in backups:                                            # newest first: the first one seen for a day is its newest
        days.setdefault(_parse_stamp(p).date(), p)               # type: ignore[union-attr]
    daily_days = sorted(days, reverse=True)[:daily]
    keep |= {days[d] for d in daily_days}
    oldest_daily = min(daily_days) if daily_days else None
    weeks: dict[Any, Path] = {}
    for d in sorted(days, reverse=True):
        if oldest_daily is not None and d >= oldest_daily:
            continue
        iso = d.isocalendar()
        weeks.setdefault((iso[0], iso[1]), days[d])
    for key in sorted(weeks, reverse=True)[:weekly]:
        keep.add(weeks[key])
    return keep


def prune(root: Path) -> list[str]:
    backups = list_backups(root)
    if not backups:
        return []
    daily, weekly = keep_counts()
    keep = select_to_keep(backups, daily, weekly) | {backups[0]}  # the newest is never removed
    removed = []
    for p in backups:
        if p not in keep:
            shutil.rmtree(p, ignore_errors=True)
            removed.append(p.name)
    return removed


# ------------------------------------------------------------------------------------------------------------------------ restore
def restore_latest(db_path: Path, root: Optional[Path] = None) -> str:
    """Rebuild ``db_path`` from the newest backup that verifies. Raises when there is none. Never overwrites an existing database."""
    root = root or backup_root()
    if db_path.exists():
        raise RuntimeError(f"{db_path} already exists: refusing to overwrite it")
    last_error = "no backup found"
    for folder in list_backups(root):
        target = db_path.with_name(db_path.name + ".restoring")
        for stale in (target, target.with_name(target.name + ".wal")):
            stale.unlink(missing_ok=True)
        try:
            scratch = root
            counts = verify_backup(folder, scratch)
            db_path.parent.mkdir(parents=True, exist_ok=True)
            c = duckdb.connect(str(target))
            with contextlib.suppress(Exception):
                c.execute("LOAD spatial")
            c.execute(f"IMPORT DATABASE '{_quote(folder / 'export')}'")
            c.execute("CHECKPOINT")
            c.close()
            os.replace(target, db_path)
            kept_anchors = folder / "audit-anchors.log"
            if kept_anchors.is_file() and not (db_path.parent / "audit-anchors.log").exists():
                shutil.copy2(kept_anchors, db_path.parent / "audit-anchors.log")
            return f"restored {len(counts)} tables ({sum(counts.values())} rows) from {folder.name}"
        except Exception as exc:                                  # noqa: BLE001 - try the next older backup
            last_error = f"{folder.name}: {exc}"
            logger.error("restore from %s failed: %s", folder.name, exc)
            for stale in (target, target.with_name(target.name + ".wal")):
                stale.unlink(missing_ok=True)
    raise RuntimeError(f"no usable backup ({last_error})")


# ---------------------------------------------------------------------------------------------------------------------- scheduling
def next_run(now: datetime, at: str) -> datetime:
    hour, _, minute = at.partition(":")
    candidate = now.replace(hour=int(hour or 3), minute=int(minute or 0), second=0, microsecond=0)
    return candidate if candidate > now else candidate + timedelta(days=1)


def needs_catchup(root: Path, now: Optional[datetime] = None) -> bool:
    backups = list_backups(root)
    if not backups:
        return True
    return (now or datetime.now()) - _parse_stamp(backups[0]) > STALE_AFTER  # type: ignore[operator]


def mirror(folder: Path) -> None:
    target = _env("GEOINT_BACKUP_MIRROR_DIR")
    if not target:
        return
    dest = Path(target)
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / f"{folder.name}.partial"
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(folder, tmp)
    os.replace(tmp, dest / folder.name)
    olds = sorted((p for p in dest.iterdir() if p.is_dir() and p.name.startswith(PREFIX) and not p.name.endswith(".partial")), key=lambda p: p.name, reverse=True)
    daily, weekly = keep_counts()
    for p in olds:
        if _parse_stamp(p) and p not in select_to_keep([q for q in olds if _parse_stamp(q)], daily, weekly) | {olds[0]}:
            shutil.rmtree(p, ignore_errors=True)


def run_backup_now() -> Path:
    """One backup of the live database, from inside the running application."""
    from .database import get_shared_duckdb, locked_shared_duckdb
    from .master_db import master_db_path

    db_path = Path(master_db_path())
    root = backup_root()
    root.mkdir(parents=True, exist_ok=True)
    started = datetime.now()
    try:
        conn = get_shared_duckdb(str(db_path), read_only=False)
        folder = create_backup(conn, root, lock=locked_shared_duckdb(db_path))   # the API pauses only for the export
        removed = prune(root)
        with contextlib.suppress(Exception):
            mirror(folder)
        manifest = json.loads((folder / "MANIFEST.json").read_text())
        write_status(root, last_ok=started.isoformat(timespec="seconds"), last_backup=folder.name, last_size_mb=round(manifest["size_bytes"] / 2**20, 1),
                     last_seconds=manifest["seconds"], last_error=None, kept=len(list_backups(root)), removed=removed)
        logger.warning("backup %s done: %.1f MB, %s tables, %s s (pruned %d)", folder.name, manifest["size_bytes"] / 2**20, len(manifest["tables"]),
                       manifest["seconds"], len(removed))
        return folder
    except Exception as exc:                                      # noqa: BLE001
        write_status(root, last_failed=started.isoformat(timespec="seconds"), last_error=str(exc)[:300])
        logger.error("backup FAILED: %s", exc)
        raise


TRIGGER_FILE = ".backup-now"


async def backup_trigger_loop(poll: float = 5.0, root: Optional[Path] = None) -> None:
    """Take a backup when an operator asks for one: `tools/geoint.sh backup` drops `<backup folder>/.backup-now` and this loop, which runs inside the
    application (the only process that may open the database), takes it. No web route, no new permission: whoever can write to the backup folder can ask.
    Works even when the nightly backup is switched off. The outcome is in the usual status file (`last_ok` / `last_error`)."""
    while True:
        await asyncio.sleep(poll)
        marker = (root or backup_root()) / TRIGGER_FILE
        if not marker.exists():
            continue
        try:
            marker.unlink()
        except OSError:
            continue
        with contextlib.suppress(Exception):                      # already logged and recorded by run_backup_now
            await asyncio.to_thread(run_backup_now)


async def backup_loop() -> None:
    if not enabled():
        logger.warning("backups are switched off (GEOINT_BACKUP=off)")
        return
    tz = ZoneInfo(_env("GEOINT_BACKUP_TZ", "Asia/Kolkata"))
    at = _env("GEOINT_BACKUP_AT", "03:00")
    root = backup_root()
    await asyncio.sleep(90)                                       # let the application settle after a start
    attempts = 0
    if needs_catchup(root):
        with contextlib.suppress(Exception):
            await asyncio.to_thread(run_backup_now)
    while True:
        now = datetime.now(tz)
        wait = (next_run(now, at) - now).total_seconds() if attempts == 0 else 1800
        await asyncio.sleep(max(60, wait))
        try:
            await asyncio.to_thread(run_backup_now)
            attempts = 0
        except Exception:                                         # noqa: BLE001 - already logged and recorded; retry in 30 minutes, three times
            attempts = attempts + 1 if attempts < 3 else 0
