"""Maps collector records into the SQLite archive (rooms, users, messages, media, links).
Never raises: a DB problem is logged and the JSON archive still gets the data."""

import hashlib
import logging
import sqlite3
from pathlib import Path

from element_pipeline_logger import DB_PATH

log = logging.getLogger("archive_store")
MEDIA_TYPES = ("image", "video", "audio", "document")


def _connect(db_path):
    conn = sqlite3.connect(str(db_path), timeout=30, isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def load_rooms_from_archive(db_path=DB_PATH):
    """Enabled rooms that have a Matrix ID/alias, from the rooms table."""
    if not Path(db_path).exists():
        return []
    try:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                "SELECT room_name, matrix_room_id FROM rooms "
                "WHERE enabled = 1 AND matrix_room_id IS NOT NULL ORDER BY room_pk"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        log.warning("Could not read rooms table: %s", exc)
        return []
    return [{"room_id": i + 1, "enabled": True, "room_name": n, "matrix_room_id": ref}
            for i, (n, ref) in enumerate(rows)]


def dedupe_key(r):
    parts = (r.get("room_id"), r.get("username"), (r.get("timestamp") or "")[:10],
             r.get("message_content"), r.get("media_filename"), r.get("poll_question"))
    return hashlib.sha1("|".join(str(p or "") for p in parts).encode("utf-8")).hexdigest()


class ArchiveStore:
    """Records without a resolved sender are skipped here (they reappear with one
    on the next overlapping scroll); all_data.json keeps them regardless."""

    def __init__(self, run_id=None, db_path=DB_PATH):
        self.run_id = run_id
        self.db_path = db_path

    def save(self, records):
        rows = [r for r in records if r.get("username") and r.get("room_id")]
        if not rows:
            return 0
        try:
            conn = _connect(self.db_path)
        except sqlite3.Error as exc:
            log.warning("Archive DB unavailable: %s", exc)
            return 0
        try:
            conn.execute("BEGIN")
            for r in rows:
                self._save_one(conn, r)
            conn.execute("COMMIT")
            return len(rows)
        except Exception as exc:
            log.warning("Archive save failed, rolled back: %s", exc)
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            return 0
        finally:
            conn.close()

    def _save_one(self, conn, r):
        conn.execute(
            "INSERT INTO rooms (room_name, matrix_room_id) VALUES (?, ?) "
            "ON CONFLICT(matrix_room_id) DO UPDATE SET room_name = excluded.room_name",
            (r.get("room_name"), r["room_id"]))
        room_pk = conn.execute("SELECT room_pk FROM rooms WHERE matrix_room_id = ?",
                               (r["room_id"],)).fetchone()[0]
        conn.execute("INSERT OR IGNORE INTO users (username) VALUES (?)", (r["username"],))
        user_pk = conn.execute("SELECT user_pk FROM users WHERE username = ?",
                               (r["username"],)).fetchone()[0]

        key = dedupe_key(r)
        conn.execute(
            """INSERT INTO messages
                 (room_pk, user_pk, message_id, message_content, timestamp, message_type,
                  poll_question, dedupe_key, first_run_id, last_run_id)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(dedupe_key) DO UPDATE SET
                 timestamp = CASE WHEN length(COALESCE(excluded.timestamp,''))
                                     > length(COALESCE(messages.timestamp,''))
                                  THEN excluded.timestamp ELSE messages.timestamp END,
                 message_type = excluded.message_type,
                 last_run_id = excluded.last_run_id,
                 updated_at = strftime('%Y-%m-%dT%H:%M:%S','now','localtime')""",
            (room_pk, user_pk, r.get("message_id"), r.get("message_content"),
             r.get("timestamp"), r.get("message_type") or "text", r.get("poll_question"),
             key, self.run_id, self.run_id))
        msg_id = conn.execute("SELECT id FROM messages WHERE dedupe_key = ?", (key,)).fetchone()[0]

        if r.get("message_type") in MEDIA_TYPES:
            conn.execute(
                """INSERT INTO media
                     (message_id_fk, kind, image_url, video_url, document_url, source_url,
                      media_filename, media_type, local_path, file_size_text)
                   VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(message_id_fk) DO UPDATE SET
                     image_url = COALESCE(media.image_url, excluded.image_url),
                     video_url = COALESCE(media.video_url, excluded.video_url),
                     document_url = COALESCE(media.document_url, excluded.document_url),
                     source_url = COALESCE(media.source_url, excluded.source_url),
                     media_filename = COALESCE(media.media_filename, excluded.media_filename),
                     media_type = COALESCE(media.media_type, excluded.media_type),
                     file_size_text = COALESCE(media.file_size_text, excluded.file_size_text)""",
                (msg_id, r["message_type"], r.get("image_url"), r.get("video_url"),
                 r.get("document_url"), r.get("source_url"), r.get("media_filename"),
                 r.get("media_type"), r.get("local_path"), r.get("file_size")))

        for link in r.get("links") or []:
            if link.get("url"):
                conn.execute(
                    "INSERT OR IGNORE INTO links (message_id_fk, url, title) VALUES (?,?,?)",
                    (msg_id, link["url"], link.get("title")))