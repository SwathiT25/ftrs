"""Column mapper for the rocketchat_messages table.

get_message_columns(db_or_conn) -> set of column names actually present.
exprs(cols) -> dict of SQL expressions (sender, text, posted, url, kind,
collected, att) built from whichever column names exist, so the pages keep
working whatever the scraper named them.
"""
from sqlalchemy import text

MESSAGES_TABLE = "rocketchat_messages"

_CANDIDATES = {
    "sender": ("sender_name", "sender_username", "sender", "username", "user_name",
               "author", "from_user", "user"),
    "text": ("text", "message", "msg", "content", "body", "message_text"),
    "posted": ("posted_at", "message_timestamp", "timestamp", "ts", "sent_at",
               "message_time", "created_at"),
    "url": ("url", "permalink", "message_url", "link"),
    "kind": ("message_type", "type", "kind", "msg_type", "t"),
    "collected": ("collected_at", "scraped_at", "fetched_at", "inserted_at", "created_at"),
}


def get_message_columns(db) -> set[str]:
    rows = db.execute(
        text(
            """
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = :t
            """
        ),
        {"t": MESSAGES_TABLE},
    ).scalars().all()
    return set(rows)


def _pick(cols: set[str], names, fallback: str) -> str:
    for name in names:
        if name in cols:
            return f'"{name}"'
    return fallback


def exprs(cols: set[str]) -> dict:
    x = {
        "sender": _pick(cols, _CANDIDATES["sender"], "NULL::text"),
        "text": _pick(cols, _CANDIDATES["text"], "NULL::text"),
        "posted": _pick(cols, _CANDIDATES["posted"], "NULL::timestamp"),
        "url": _pick(cols, _CANDIDATES["url"], "NULL::text"),
        "kind": _pick(cols, _CANDIDATES["kind"], "NULL::text"),
        "collected": _pick(cols, _CANDIDATES["collected"], "NULL::timestamp"),
    }

    if "attachment_count" in cols:
        x["att"] = 'COALESCE("attachment_count", 0)'
    elif "attachments_count" in cols:
        x["att"] = 'COALESCE("attachments_count", 0)'
    elif "has_attachments" in cols:
        x["att"] = 'CASE WHEN "has_attachments" THEN 1 ELSE 0 END'
    elif "has_attachment" in cols:
        x["att"] = 'CASE WHEN "has_attachment" THEN 1 ELSE 0 END'
    else:
        x["att"] = "0"
    return x