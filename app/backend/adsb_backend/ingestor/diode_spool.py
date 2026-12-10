"""Atomic JSON/JSON.GZ spool queue for one-way data diode ADS-B ingestion.

Both the network collector (online side) and the DB consumer (offline side)
share this module:

- On a single internet-connected server (`ADSB_DIODE_MODE=spool`), the
  collector writes each freshly fetched network batch atomically into
  ``<spool_dir>/inbox/`` as JSON (gzip-compressed by default), and the consumer
  drains ``inbox/`` into PostgreSQL immediately on the same host.
- When split across two servers with a one-way data diode, ``diode_collector.py``
  runs on the network server writing into ``inbox/``, the diode ships files
  unidirectionally to the offline server's ``inbox/``, and ``diode_consumer.py``
  drains ``inbox/`` into the offline ShaktiDB without ever needing network
  access or a return channel.
"""

from __future__ import annotations

import gzip
import json
import os
import threading
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Optional

SCHEMA_VERSION = 1

_WRITE_SEQ = 0
_SEQ_LOCK = threading.Lock()


def default_spool_dir() -> Path:
    env_dir = (os.getenv("ADSB_DIODE_SPOOL_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    if Path("/app/data").is_dir():
        return Path("/app/data/adsb_diode_spool")
    repo_data = Path(__file__).resolve().parents[2] / "data"
    return repo_data / "adsb_diode_spool"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, (set, tuple)):
        return list(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def parse_iso_utc(value: Any, fallback: Optional[datetime] = None) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return fallback if fallback is not None else datetime.now(timezone.utc)


def make_envelope(
    feed_type: str,
    records: Iterable[dict],
    *,
    collected_at: Optional[datetime] = None,
    poll_count: Optional[int] = None,
    refreshed_sources: Optional[list[str]] = None,
    extra: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Create a versioned JSON envelope for one diode batch."""
    global _WRITE_SEQ
    ts = parse_iso_utc(collected_at)
    with _SEQ_LOCK:
        _WRITE_SEQ = (_WRITE_SEQ + 1) % 1_000_000
        seq = _WRITE_SEQ
    rec_list = list(records)
    ts_compact = ts.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    batch_id = f"{ts_compact}_{seq:06d}_{uuid.uuid4().hex[:8]}"
    env: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "batch_id": batch_id,
        "feed_type": feed_type,
        "collected_at": ts.astimezone(timezone.utc).isoformat(),
        "poll_count": poll_count,
        "refreshed_sources": refreshed_sources or [],
        "record_count": len(rec_list),
        "records": rec_list,
    }
    if extra:
        env["extra"] = extra
    return env


class DiodeSpool:
    """Manages inbox / processed / failed directories for atomic JSON batches."""

    def __init__(
        self,
        root_dir: Optional[str | Path] = None,
        *,
        compress: Optional[bool] = None,
        processed_ttl_hours: Optional[float] = None,
    ) -> None:
        self.root = Path(root_dir) if root_dir else default_spool_dir()
        self.inbox = self.root / "inbox"
        self.processed = self.root / "processed"
        self.failed = self.root / "failed"
        self.compress = _env_bool("ADSB_DIODE_COMPRESS", True) if compress is None else compress
        self.processed_ttl_hours = (
            _env_float("ADSB_DIODE_PROCESSED_TTL_HOURS", 6.0)
            if processed_ttl_hours is None
            else processed_ttl_hours
        )
        self.ensure_dirs()

    def ensure_dirs(self) -> None:
        for d in (self.inbox, self.processed, self.failed):
            d.mkdir(parents=True, exist_ok=True)

    def write_batch(self, envelope: dict[str, Any]) -> Path:
        """Atomically write an envelope to inbox/ (.json.gz or .json)."""
        self.ensure_dirs()
        batch_id = str(envelope.get("batch_id") or uuid.uuid4().hex)
        feed_type = str(envelope.get("feed_type") or "batch").replace("/", "_")
        ext = ".json.gz" if self.compress else ".json"
        final_name = f"{batch_id}_{feed_type}{ext}"
        tmp_path = self.inbox / f".tmp_{final_name}"
        final_path = self.inbox / final_name

        payload_bytes = json.dumps(
            envelope,
            default=_json_default,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")

        if self.compress:
            with open(tmp_path, "wb") as raw_fh:
                with gzip.GzipFile(fileobj=raw_fh, mode="wb", compresslevel=3) as gz_fh:
                    gz_fh.write(payload_bytes)
                raw_fh.flush()
                os.fsync(raw_fh.fileno())
        else:
            with open(tmp_path, "wb") as raw_fh:
                raw_fh.write(payload_bytes)
                raw_fh.flush()
                os.fsync(raw_fh.fileno())

        os.replace(tmp_path, final_path)
        return final_path

    def list_inbox(self, limit: Optional[int] = None) -> list[Path]:
        """Return inbox files sorted chronologically by filename."""
        if not self.inbox.is_dir():
            return []
        files = sorted(
            p
            for p in self.inbox.iterdir()
            if p.is_file()
            and not p.name.startswith(".")
            and (p.name.endswith(".json") or p.name.endswith(".json.gz"))
        )
        return files[:limit] if limit is not None else files

    @staticmethod
    def read_batch(path: Path) -> dict[str, Any]:
        """Load and parse a .json or .json.gz batch file."""
        if path.name.endswith(".gz"):
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                return json.load(fh)
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)

    def mark_processed(self, path: Path) -> Path:
        day_dir = self.processed / datetime.now(timezone.utc).strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        dest = day_dir / path.name
        os.replace(path, dest)
        return dest

    def mark_failed(self, path: Path, error: str) -> Path:
        self.failed.mkdir(parents=True, exist_ok=True)
        dest = self.failed / path.name
        if path.exists():
            os.replace(path, dest)
        err_path = self.failed / f"{path.name}.err.txt"
        err_path.write_text(f"{datetime.now(timezone.utc).isoformat()}\n{error}\n", encoding="utf-8")
        return dest

    def prune_processed(self, keep_hours: Optional[float] = None) -> int:
        """Delete archived batches older than keep_hours (0 disables pruning)."""
        hours = self.processed_ttl_hours if keep_hours is None else keep_hours
        if hours <= 0 or not self.processed.is_dir():
            return 0
        cutoff = datetime.now(timezone.utc).timestamp() - (hours * 3600.0)
        removed = 0
        for root_dir, dirs, files in os.walk(self.processed, topdown=False):
            root_path = Path(root_dir)
            for fname in files:
                fpath = root_path / fname
                try:
                    if fpath.stat().st_mtime < cutoff:
                        fpath.unlink()
                        removed += 1
                except OSError:
                    pass
            if root_path != self.processed:
                try:
                    if not any(root_path.iterdir()):
                        root_path.rmdir()
                except OSError:
                    pass
        return removed

