"""Writer for rocketchat_messages. Works with both column layouts:
   live:  author_*, text, posted_at, collected_at, workspace_url, raw_data
   old:   sender_*, message_text, posted_time, collected_time, message_kind, image_count
Columns are detected at startup; only columns that exist are written.
Dedup key: (workspace_url, message_id) if workspace_url exists, else message_id.
"""
import json
from datetime import datetime, timezone

from sqlalchemy import bindparam, text

TABLE = "rocketchat_messages"
CHUNK = 500

# logical field -> possible real column names (first one that exists wins)
CANDIDATES = {
    "run_id": ["run_id"],
    "message_id": ["message_id"],
    "channel_id": ["channel_id"],
    "channel_name": ["channel_name"],
    "channel_url": ["channel_url"],
    "workspace_url": ["workspace_url"],
    "text": ["text", "message_text"],
    "message_type": ["message_type"],
    "message_kind": ["message_kind"],
    "author_user_id": ["author_user_id", "sender_user_id"],
    "author_name": ["author_name", "sender_name"],
    "author_username": ["author_username", "sender_username"],
    "author_nickname": ["author_nickname"],
    "author_bio": ["author_bio"],
    "author_profile_url": ["author_profile_url", "sender_profile_url"],
    "attachments": ["attachments"],
    "attachment_count": ["attachment_count"],
    "image_count": ["image_count"],
    "research": ["research"],
    "research_status": ["research_status"],
    "posted_at": ["posted_at", "posted_time"],
    "collected_at": ["collected_at", "collected_time"],
    "raw_data": ["raw_data"],
}
JSONB = {"attachments", "research", "raw_data"}
NAIVE_UTC_COLS = {"posted_time", "collected_time"}   # timestamp WITHOUT time zone


def _parse_ts(value):
    if isinstance(value, dict):
        value = value.get("$date")
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _kind(message_type, attachments):
    if message_type:
        return "system"
    if any(a.get("type") == "image" for a in attachments):
        return "image"
    return "file" if attachments else "text"


def _expr(col):
    if col in JSONB:
        return f"CAST(:{col} AS jsonb)"
    if col == "run_id":
        return f"CAST(:{col} AS uuid)"
    return f":{col}"


class RocketChatDB:
    def __init__(self, engine, workspace_url):
        self.engine = engine
        self.workspace_url = workspace_url.rstrip("/")

        with self.engine.connect() as conn:
            rows = conn.execute(
                text("SELECT column_name FROM information_schema.columns "
                     "WHERE table_schema = current_schema() AND table_name = :t"),
                {"t": TABLE},
            )
            have = {r[0] for r in rows}

        if not have:
            raise RuntimeError(f"table {TABLE} not found in the connected database/schema")

        self.map = {}
        for logical, names in CANDIDATES.items():
            for n in names:
                if n in have:
                    self.map[logical] = n
                    break

        for need in ("message_id", "text", "posted_at"):
            if need not in self.map:
                raise RuntimeError(f"{TABLE} has no column for '{need}' (columns: {sorted(have)})")

        self.use_workspace = "workspace_url" in self.map

    # ---------- dedup ----------

    def existing_ids(self, ids):
        """Which of these message ids are already stored."""
        ids = [i for i in ids if i]
        found = set()
        id_col = self.map["message_id"]
        where = f"{id_col} IN :ids"
        params = {}
        if self.use_workspace:
            where = f"workspace_url = :w AND {where}"
            params["w"] = self.workspace_url
        stmt = text(f"SELECT {id_col} FROM {TABLE} WHERE {where}").bindparams(
            bindparam("ids", expanding=True))

        with self.engine.connect() as conn:
            for i in range(0, len(ids), CHUNK):
                rows = conn.execute(stmt, {**params, "ids": ids[i:i + CHUNK]})
                found.update(r[0] for r in rows)
        return found

    def last_posted_time(self, channel_id):
        col = self.map["posted_at"]
        try:
            with self.engine.connect() as conn:
                return conn.execute(
                    text(f"SELECT MAX({col}) FROM {TABLE} WHERE {self.map['channel_id']} = :c"),
                    {"c": channel_id},
                ).scalar()
        except Exception:
            return None

    # ---------- insert ----------

    def _values(self, channel_name, room_id, m, run_id, collected_at):
        person = m.get("person") or {}
        attachments = m.get("attachments") or []
        raw = dict(m)
        raw["workspace_url"] = self.workspace_url
        raw["collected_at"] = collected_at.isoformat()

        return {
            "run_id": str(run_id),
            "message_id": m["message_id"],
            "channel_id": room_id,
            "channel_name": channel_name,
            "channel_url": m.get("channel_url"),
            "workspace_url": self.workspace_url,
            "text": m.get("text") or "",
            "message_type": m.get("message_type"),
            "message_kind": _kind(m.get("message_type"), attachments),
            "author_user_id": person.get("user_id"),
            "author_name": person.get("name"),
            "author_username": person.get("username"),
            "author_nickname": person.get("nickname"),
            "author_bio": person.get("bio"),
            "author_profile_url": person.get("profile_chat_url"),
            "attachments": json.dumps(attachments, ensure_ascii=False, default=str),
            "attachment_count": len(attachments),
            "image_count": sum(1 for a in attachments if a.get("type") == "image"),
            "research": json.dumps(m.get("research") or {}, ensure_ascii=False),
            "research_status": (m.get("research") or {}).get("relevance", "pending_review"),
            "posted_at": _parse_ts(m.get("timestamp")),
            "collected_at": collected_at,
            "raw_data": json.dumps(raw, ensure_ascii=False, default=str),
        }

    def _sql_value(self, logical, value):
        col = self.map[logical]
        if col in NAIVE_UTC_COLS and isinstance(value, datetime):
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return col, value

    def save_messages(self, channel_name, room_id, messages, run_id):
        """Insert only new messages. Returns (inserted, skipped_as_duplicate)."""
        if not messages:
            return 0, 0

        existing = self.existing_ids([m["message_id"] for m in messages])
        collected_at = datetime.now(timezone.utc)

        rows, seen = [], set()
        for m in messages:
            mid = m["message_id"]
            if mid in existing or mid in seen:
                continue
            seen.add(mid)
            vals = self._values(channel_name, room_id, m, run_id, collected_at)
            row = {}
            for logical, value in vals.items():
                if logical in self.map:
                    col, v = self._sql_value(logical, value)
                    row[col] = v
            rows.append(row)

        skipped = len(messages) - len(rows)
        if not rows:
            return 0, skipped

        cols = list(rows[0])
        col_list = ", ".join(f'"{c}"' for c in cols)
        val_list = ", ".join(_expr(c) for c in cols)
        sql = text(f"INSERT INTO {TABLE} ({col_list}) VALUES ({val_list}) ON CONFLICT DO NOTHING")

        with self.engine.begin() as conn:
            conn.execute(sql, rows)

        return len(rows), skipped