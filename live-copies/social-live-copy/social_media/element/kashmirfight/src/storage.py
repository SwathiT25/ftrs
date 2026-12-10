"""Storage: SQLite-backed load/save, make IDs, detect duplicates.

Same public API as the old JSON version (load_database / save_database /
merge_new / fill_null_fields / dedupe_key), so every scraper script keeps
working unchanged. The `path` argument is kept for compatibility but ignored;
the database file is db.DB_PATH (env KF_DB overrides).

Safety rules in this file:
  * Existing records are NEVER overwritten with blanks; only NULL fields get filled.
  * Every save is one SQL transaction (all-or-nothing).
  * Every insert/update is tagged with the pipeline run that made it.
"""
import hashlib
import json
import logging
import sqlite3
from pathlib import Path

import db

log = logging.getLogger("storage")

FIELDS = [
    "username", "room_name", "message_id", "message_content", "timestamp", "message_type",
    "image_url", "video_url", "document_url", "source_url", "media_filename",
    "media_type", "local_path", "file_size", "room_id", "element_web_link",
    "element_app_link", "poll_question", "time_text",
]


def new_database(room_name):
    return {"room_name": room_name, "messages": []}


_snapshot = {}  # id -> fingerprint of the record as last loaded/saved

FLAT_KEYS = FIELDS + ["id", "links", "dedupe_key"]


def _flat(rec):
    out = {k: rec.get(k) for k in FLAT_KEYS}
    out["links"] = [
        {"url": l.get("url"), "title": l.get("title")} for l in (rec.get("links") or []) if l.get("url")
    ]
    return out


def _fp(rec):
    return json.dumps(_flat(rec), sort_keys=True, ensure_ascii=False, default=str)


def _size_out(row):
    if row["file_size_bytes"] is not None:
        return row["file_size_bytes"]
    return row["file_size_text"]


def load_database(path, room_name: str) -> dict:
    """Read ALL messages (every room) from the database as flat dicts."""
    conn = db.init_db()
    links = {}
    for l in conn.execute("SELECT message_id_fk, url, title FROM links ORDER BY link_pk"):
        links.setdefault(l["message_id_fk"], []).append({"url": l["url"], "title": l["title"]})
    msgs = []
    q = """SELECT m.*, r.room_name, r.matrix_room_id AS room_id, u.username,
                  md.image_url, md.video_url, md.document_url, md.source_url,
                  md.media_filename, md.media_type, md.local_path,
                  md.file_size_bytes, md.file_size_text
           FROM messages m
           LEFT JOIN rooms r ON r.room_pk = m.room_pk
           LEFT JOIN users u ON u.user_pk = m.user_pk
           LEFT JOIN media md ON md.message_id_fk = m.id
           ORDER BY m.id"""
    for row in conn.execute(q):
        rec = {k: row[k] for k in (
            "id", "username", "room_name", "message_id", "message_content", "timestamp",
            "message_type", "image_url", "video_url", "document_url", "source_url",
            "media_filename", "media_type", "local_path", "room_id", "element_web_link",
            "element_app_link", "poll_question", "time_text", "dedupe_key")}
        rec["file_size"] = _size_out(row)
        rec["links"] = links.get(row["id"], [])
        msgs.append(rec)
        _snapshot[rec["id"]] = _fp(rec)
    conn.close()
    log.info("Loaded %d messages from %s", len(msgs), db.DB_PATH)
    return {"room_name": room_name, "messages": msgs}


def _upsert(conn, rec, default_room, run_id):
    """Insert or update one record. Returns 'added' or 'enriched'."""
    room_pk = db.get_room_pk(conn, rec.get("room_name") or default_room, rec.get("room_id"))
    user_pk = db.get_user_pk(conn, rec.get("username"))
    exists = conn.execute("SELECT 1 FROM messages WHERE id=?", (rec["id"],)).fetchone()
    vals = dict(
        room_pk=room_pk, user_pk=user_pk, message_id=rec.get("message_id"),
        message_content=rec.get("message_content"), timestamp=rec.get("timestamp"),
        message_type=rec.get("message_type") or "text", time_text=rec.get("time_text"),
        poll_question=rec.get("poll_question"), element_web_link=rec.get("element_web_link"),
        element_app_link=rec.get("element_app_link"), dedupe_key=rec.get("dedupe_key") or dedupe_key(rec),
    )
    if exists:
        sets = ", ".join(f"{k}=:{k}" for k in vals)
        conn.execute(f"UPDATE messages SET {sets}, last_run_id=:run, "
                     "updated_at=strftime('%Y-%m-%dT%H:%M:%S','now','localtime') WHERE id=:id",
                     {**vals, "run": run_id, "id": rec["id"]})
        status = "enriched"
    else:
        cols = ", ".join(vals)
        ph = ", ".join(f":{k}" for k in vals)
        conn.execute(f"INSERT INTO messages(id, {cols}, first_run_id, last_run_id) VALUES (:id, {ph}, :run, :run)",
                     {**vals, "id": rec["id"], "run": run_id})
        status = "added"

    fs = rec.get("file_size")
    fs_bytes = fs_text = None
    if isinstance(fs, (int, float)) and not isinstance(fs, bool):
        fs_bytes = int(fs)
    elif isinstance(fs, str) and fs.strip():
        fs_bytes, fs_text = (int(fs), None) if fs.strip().isdigit() else (None, fs.strip())
    media = dict(
        kind=rec.get("message_type") if rec.get("message_type") in ("image", "video", "audio", "document") else None,
        image_url=rec.get("image_url"), video_url=rec.get("video_url"), document_url=rec.get("document_url"),
        source_url=rec.get("source_url"), media_filename=rec.get("media_filename"),
        media_type=rec.get("media_type"), local_path=rec.get("local_path"),
        file_size_bytes=fs_bytes, file_size_text=fs_text,
    )
    if any(v is not None for k, v in media.items() if k != "kind"):
        cols = ", ".join(media)
        ph = ", ".join(f":{k}" for k in media)
        upd = ", ".join(f"{k}=excluded.{k}" for k in media)
        conn.execute(f"INSERT INTO media(message_id_fk, {cols}) VALUES (:mid, {ph}) "
                     f"ON CONFLICT(message_id_fk) DO UPDATE SET {upd}", {**media, "mid": rec["id"]})
    for l in rec.get("links") or []:
        if l.get("url"):
            conn.execute("INSERT INTO links(message_id_fk, url, title) VALUES (?,?,?) "
                         "ON CONFLICT(message_id_fk, url) DO UPDATE SET title=COALESCE(excluded.title, links.title)",
                         (rec["id"], l["url"], l.get("title")))
    return status


def save_database(path, data: dict) -> None:
    """Write new/changed records to SQLite in ONE transaction; track counts on the pipeline run."""
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list):
        raise ValueError("Database must contain a 'messages' list")
    conn = db.init_db()
    run_id = db.current_run()
    added = enriched = 0
    done = {}
    try:
        for rec in messages:
            if not rec.get("id"):
                continue
            fp = _fp(rec)
            if _snapshot.get(rec["id"]) == fp:
                continue
            if not rec.get("dedupe_key"):
                rec["dedupe_key"] = dedupe_key(rec)
            try:
                conn.execute("SAVEPOINT rec")
                status = _upsert(conn, rec, data.get("room_name"), run_id)
                conn.execute("RELEASE rec")
            except sqlite3.IntegrityError as exc:
                conn.execute("ROLLBACK TO rec"); conn.execute("RELEASE rec")
                log.warning("Skipped record id=%s (%s)", rec.get("id"), exc)
                continue
            added += status == "added"
            enriched += status == "enriched"
            done[rec["id"]] = _fp(rec)
        conn.commit()
    except Exception:
        conn.rollback(); raise
    finally:
        conn.close()
    _snapshot.update(done)
    if added or enriched:
        db.bump(added, enriched)


def remove_message(data: dict, record: dict, kept_id, reason, url):
    """Move a duplicate out of `messages` into `removed_duplicates` (used by clean_data)."""
    conn = db.init_db()
    conn.execute(
        "INSERT OR IGNORE INTO removed_duplicates(removed_id, kept_id, reason, duplicate_url, removed_record, run_id) "
        "VALUES (?,?,?,?,?,?)",
        (record.get("id"), kept_id, reason, url, json.dumps(record, ensure_ascii=False), db.current_run()))
    conn.execute("DELETE FROM messages WHERE id=?", (record.get("id"),))
    conn.commit(); conn.close()
    _snapshot.pop(record.get("id"), None)


def _is_missing(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _normalize_field(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def dedupe_key(record: dict) -> str:
    """Unique fingerprint of a message.

    Element's real Matrix event ID is not visible in the normal UI, so we
    cannot rely on it. If a real message_id was captured we use that;
    otherwise we hash username + timestamp + content + filename.
    This is a LOCAL fingerprint, not a Matrix ID, and is stored in the
    extra field 'dedupe_key'.
    """
    room_id = _normalize_field(record.get("room_id"))
    prefix = f"room:{room_id}|" if room_id is not None else ""
    message_id = _normalize_field(record.get("message_id"))
    if message_id is not None:
        return prefix + "id:" + str(message_id)
    basis = "|".join(
        str(_normalize_field(record.get(k)) or "")
        for k in (
            "username", "timestamp", "message_content", "media_filename",
            "image_url", "video_url", "document_url",
        )
    )
    return prefix + "h:" + hashlib.sha256(basis.encode("utf-8")).hexdigest()


def fill_null_fields(record: dict, values: dict) -> bool:
    """Fill missing record values without changing existing values or IDs."""
    changed = False
    for field in (
        "message_id", "room_name", "room_id", "element_web_link", "element_app_link",
        "local_path", "source_url", "file_size",
    ):
        current = record.get(field)
        value = values.get(field)
        if _is_missing(current) and not _is_missing(value):
            record[field] = value
            changed = True
    if record.get("message_id"):
        record["dedupe_key"] = dedupe_key(record)
    return changed


FILL_FIELDS = [
    "room_name", "room_id", "message_id", "timestamp", "image_url", "video_url", "document_url",
    "source_url", "local_path", "file_size",
]


def _loose_key(rec):
    """Identity ignoring timestamp/URLs, used to complete older records."""
    links = tuple(l.get("url") for l in (rec.get("links") or []))
    return (
        rec.get("room_id"), rec.get("username"), rec.get("message_content"),
        rec.get("media_filename"), links,
    )


def merge_new(data: dict, candidates: list):
    """Append unseen messages. Also COMPLETE older records whose timestamp/URL
    is null (never overwrites a value that already exists).
    Returns (added, enriched)."""
    msgs = data["messages"]
    existing = {
        key
        for record in msgs
        for key in (record.get("dedupe_key"), dedupe_key(record))
        if key
    }
    unfilled = {}
    for r in msgs:
        if _is_missing(r.get("timestamp")):
            unfilled.setdefault(_loose_key(r), []).append(r)
    next_id = max((r.get("id", 0) for r in msgs), default=0) + 1
    added = enriched = 0

    for cand in candidates:
        key = dedupe_key(cand)
        if key in existing:
            for old in msgs:
                if old.get("dedupe_key") == key or dedupe_key(old) == key:
                    changed = False
                    for field in FILL_FIELDS:
                        if _is_missing(old.get(field)) and not _is_missing(cand.get(field)):
                            old[field] = cand[field]
                            changed = True
                    if changed:
                        enriched += 1
                    break
            continue
        slot = unfilled.get(_loose_key(cand))
        candidate_ts = cand.get("timestamp")
        if slot and not _is_missing(candidate_ts):
            old = slot.pop(0)
            for f in FILL_FIELDS:
                if _is_missing(old.get(f)) and not _is_missing(cand.get(f)):
                    old[f] = cand[f]
            old["dedupe_key"] = dedupe_key(old)
            existing.add(old["dedupe_key"]); existing.add(key)
            enriched += 1
            continue
        rec = {"id": next_id}
        for field in FIELDS:
            rec[field] = cand.get(field)
        if cand.get("links") is not None:
            rec["links"] = cand["links"]
        rec["dedupe_key"] = key
        msgs.append(rec)
        existing.add(key)
        next_id += 1
        added += 1
    return added, enriched


def append_new(data: dict, candidates: list) -> int:
    """Backward-compatible wrapper: returns only how many were added."""
    return merge_new(data, candidates)[0]