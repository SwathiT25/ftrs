"""JSON-file persistence for the daily digest subscription (settings) and
run history.

This backend serves one user locally, not a multi-tenant service -- a
single settings blob plus an append-only history list is enough, and a
plain file avoids standing up Postgres for it (this backend deliberately
has no database at all otherwise; see summarizer_service.py's __init__.py
docstring for the same reasoning applied to yukta).
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from threading import Lock

_DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
_SETTINGS_PATH = _DATA_DIR / "digest_settings.json"
_HISTORY_PATH = _DATA_DIR / "digest_history.json"
_MAX_HISTORY = 90

_lock = Lock()


def load_settings() -> dict | None:
    if not _SETTINGS_PATH.exists():
        return None
    with _lock:
        return json.loads(_SETTINGS_PATH.read_text(encoding="utf-8"))


def save_settings(settings: dict) -> None:
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        _SETTINGS_PATH.write_text(json.dumps(settings, indent=2), encoding="utf-8")


def _read_history_locked() -> list[dict]:
    """Caller must hold _lock. Backfills `id` on entries written before the
    delete feature existed -- falls back to `sent_at`, which was already
    unique per entry in practice, so old rows stay deletable/stable instead
    of failing DigestHistoryEntry's now-required `id` field."""
    if not _HISTORY_PATH.exists():
        return []
    history = json.loads(_HISTORY_PATH.read_text(encoding="utf-8"))
    changed = False
    for entry in history:
        if "id" not in entry:
            entry["id"] = entry.get("sent_at") or uuid.uuid4().hex
            changed = True
    if changed:
        _HISTORY_PATH.write_text(json.dumps(history, indent=2), encoding="utf-8")
    return history


def load_history() -> list[dict]:
    with _lock:
        return _read_history_locked()


def append_history(entry: dict) -> dict:
    """Returns the stored entry (with its generated `id`) so callers can
    hand it straight back as an API response instead of re-reading history."""
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
    entry = {"id": uuid.uuid4().hex, **entry}
    with _lock:
        history = _read_history_locked()
        history.insert(0, entry)
        del history[_MAX_HISTORY:]
        _HISTORY_PATH.write_text(json.dumps(history, indent=2), encoding="utf-8")
    return entry


def delete_history_entry(entry_id: str) -> bool:
    """Returns True if an entry was actually removed."""
    with _lock:
        history = _read_history_locked()
        remaining = [entry for entry in history if entry.get("id") != entry_id]
        if len(remaining) == len(history):
            return False
        _HISTORY_PATH.write_text(json.dumps(remaining, indent=2), encoding="utf-8")
        return True
