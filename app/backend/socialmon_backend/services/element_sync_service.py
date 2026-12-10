"""Keeps the Element data stores in step.

  SQLite pipeline_runs  -> Postgres scraper_runs (best effort, so the global health
                           monitor and failure alerts can see Element runs)

Rooms are no longer synced: they live in monitor_targets (element/channel) and
sync_rooms() is a no-op kept for callers. Runs automatically (throttled by the
SQLite file modification time) when the Overview, Pipelines and Statistics
endpoints are called.
By hand, from the backend folder:

    python -m services.element_sync_service
"""
import json
import uuid
from datetime import datetime

from sqlalchemy import text

from socialmon_backend.services.element_paths import DB_FILE, SCRAPER_PIPELINE, SCRAPER_SCRIPTS
from socialmon_backend.services.element_sqlite import query

PLATFORM = "element"
_last_signature = None


def _mtime(path):
    try:
        return path.stat().st_mtime if path.exists() else 0
    except OSError:
        return 0


def sync_rooms() -> int:
    """No-op: rooms are read from monitor_targets, nothing is mirrored to SQLite."""
    return 0


def _run_status(row) -> str:
    raw = str(row.get("status") or "").lower()
    if raw == "success":
        return "PARTIAL" if row.get("error_text") else "SUCCESS"
    return {"failed": "FAILED", "running": "RUNNING", "stopped": "PARTIAL"}.get(raw, raw.upper())


def _parse_ts(value):
    try:
        return datetime.fromisoformat(str(value)[:19]) if value else None
    except ValueError:
        return None


def sync_runs(limit: int = 200) -> dict:
    """Copy finished scraper runs into Postgres scraper_runs (idempotent, uuid5 per run)."""
    try:
        from socialmon_backend.database import engine
    except Exception as exc:
        return {"skipped": f"Postgres engine unavailable: {exc}"}

    marks = ",".join("?" * len(SCRAPER_SCRIPTS))
    runs = query(
        f"SELECT * FROM pipeline_runs WHERE status <> 'running' AND script IN ({marks}) "
        f"ORDER BY run_id DESC LIMIT ?", tuple(SCRAPER_SCRIPTS) + (limit,))
    if not runs:
        return {"inserted": 0}

    inserted, errors = 0, []
    with engine.begin() as conn:
        cols = {
            r[0]: r[1] for r in conn.execute(text("""
                SELECT column_name, data_type FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'scraper_runs'
            """)).all()
        }
        if "run_id" not in cols:
            return {"skipped": "scraper_runs table or run_id column not found"}

        def ph(name):
            kind = cols.get(name)
            if kind == "uuid":
                return f"CAST(:{name} AS uuid)"
            if kind in ("jsonb", "json"):
                return f"CAST(:{name} AS jsonb)"
            return f":{name}"

        for run in reversed(runs):
            rid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"element-run:{run['run_id']}"))
            if conn.execute(text(f"SELECT 1 FROM scraper_runs WHERE run_id = {ph('run_id')} LIMIT 1"),
                            {"run_id": rid}).first():
                continue

            status = _run_status(run)
            added, enriched = run.get("rows_added") or 0, run.get("rows_enriched") or 0
            error_text = run.get("error_text")
            values = {
                "run_id": rid,
                "platform": PLATFORM,
                "scraper_name": SCRAPER_PIPELINE,
                "target_type": "room",
                "status": status,
                "started_at": _parse_ts(run.get("started_at")),
                "finished_at": _parse_ts(run.get("finished_at")),
                "targets_loaded": 1,
                "targets_processed": 0 if status == "FAILED" else 1,
                "items_processed": added + enriched,
                "items_saved": added,
                "duplicates": 0,
                "errors": 1 if status == "FAILED" else 0,
                "error_summary": json.dumps({"error": error_text}) if error_text else None,
                "status_message": error_text or f"{added} new messages saved, {enriched} older records completed",
            }
            values = {k: v for k, v in values.items() if k in cols}
            sql = (f"INSERT INTO scraper_runs ({', '.join(values)}) "
                   f"VALUES ({', '.join(ph(k) for k in values)})")
            try:
                with conn.begin_nested():
                    conn.execute(text(sql), values)
                inserted += 1
            except Exception as exc:   # e.g. a NOT NULL column we do not know about
                errors.append(str(exc).splitlines()[0][:200])

    result = {"inserted": inserted}
    if errors:
        result["errors"] = errors[:3]
    return result


def sync_all(force: bool = False):
    """Throttled full sync. Never raises: the UI must still load if this fails."""
    global _last_signature
    try:
        signature = (
            _mtime(DB_FILE),
            _mtime(DB_FILE.with_name(DB_FILE.name + "-wal")),   # WAL mode: runs land here first
        )
        if not force and signature == _last_signature:
            return None
        result = {"rooms": sync_rooms(), "runs": sync_runs()}  # rooms: no-op
        _last_signature = signature
        return result
    except Exception as exc:
        print(f"[Element] sync failed: {exc}")
        return None


if __name__ == "__main__":
    print(json.dumps(sync_all(force=True), indent=2, default=str))