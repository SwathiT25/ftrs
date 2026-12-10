"""Owner-scoped storage for chat fact-check cards (see the package docstring). Uses the chat history's own connection pool."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import unicodedata
from pathlib import Path
from typing import Any, Iterable

logger = logging.getLogger(__name__)

MAX_BYTES = 256 * 1024
MAX_CLAIMS = 8
MAX_ITEMS_PER_LOOKUP = 40


# The table is created on first use (idempotent CREATE ... IF NOT EXISTS), so no deployment needs a manual migration step.
# A failed attempt (database down, missing privilege) is retried on the next call.
_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "001_chat_factchecks.sql"
_schema_lock = threading.Lock()
_schema_ready = False


def _ensure_schema(conn) -> None:
    global _schema_ready
    if _schema_ready:
        return
    with _schema_lock:
        if _schema_ready:
            return
        with conn.cursor() as cur:
            cur.execute(_SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.commit()
        _schema_ready = True


class FactCheckStorageUnavailable(RuntimeError):
    """The table is missing or the database cannot be reached; callers treat the saved cards as absent."""


def _norm(value: Any) -> str:
    s = unicodedata.normalize("NFKC", str(value or ""))
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)          # markdown links keep their label
    return "".join(ch for ch in s.lower() if ch.isalnum())     # letters and digits only: markdown, spacing and punctuation never matter


def answer_key(question: Any, text: Any) -> str:
    """Identifies an answer within a conversation. The same question and answer give the same key live and when replayed from history."""
    return hashlib.sha256(f"{_norm(question)}|{_norm(text)}".encode("utf-8")).hexdigest()[:40]


def validate_card(card: Any) -> dict[str, Any]:
    """Accepts only the shape the card produces, within size limits. Raises ValueError otherwise."""
    if not isinstance(card, dict):
        raise ValueError("card must be an object")
    claims, results = card.get("claims"), card.get("results")
    if not isinstance(claims, list) or len(claims) > MAX_CLAIMS or not all(isinstance(c, dict) for c in claims):
        raise ValueError("claims must be a short list of objects")
    if not isinstance(results, dict) or len(results) > MAX_CLAIMS:
        raise ValueError("results must be an object")
    if card.get("summary") is not None and not isinstance(card.get("summary"), str):
        raise ValueError("summary must be text")
    if card.get("stats") is not None and not isinstance(card.get("stats"), dict):
        raise ValueError("stats must be an object")
    kept = {k: card.get(k) for k in ("key", "claims", "by", "results", "stats", "summary", "summaryBy", "createdAt")}
    if len(json.dumps(kept, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        raise ValueError("card is too large")
    return kept


def _run(fn):
    from auth import session_store as ss          # imported late: this module stays importable (and testable) without a database
    try:                                          # no config / pool exhausted / DB down is "storage unavailable" too, never a raw 500
        pool = ss._get_pool()
        conn = ss._get_conn(pool)
    except Exception as exc:  # noqa: BLE001
        logger.warning("chat_factchecks storage unavailable: %s", exc)
        raise FactCheckStorageUnavailable(str(exc)) from exc
    try:
        _ensure_schema(conn)
        out = fn(conn)
        conn.commit()
        return out
    except Exception as exc:  # noqa: BLE001 - mapped below, the cause is logged
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.warning("chat_factchecks storage error: %s", exc)
        raise FactCheckStorageUnavailable(str(exc)) from exc
    finally:
        ss._release(pool, conn)


def save(owner_id: int, session_id: str, question: Any, text: Any, card: Any) -> str:
    kept = validate_card(card)
    key = answer_key(question, text)

    def work(conn):
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '2500ms'")
            cur.execute(
                "INSERT INTO chat_factchecks (owner_id, session_id, answer_key, data) VALUES (%s, %s, %s, %s::jsonb) "
                "ON CONFLICT (owner_id, session_id, answer_key) DO UPDATE SET data = EXCLUDED.data, updated_at = now()",
                (int(owner_id), str(session_id)[:128], key, json.dumps(kept, ensure_ascii=False)),
            )
    _run(work)
    return key


def lookup(owner_id: int, session_id: str, items: Iterable[tuple[Any, Any]]) -> list[dict[str, Any] | None]:
    keys = [answer_key(q, t) for q, t in items][:MAX_ITEMS_PER_LOOKUP]
    if not keys:
        return []

    def work(conn):
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '2500ms'")
            cur.execute(
                "SELECT answer_key, data FROM chat_factchecks WHERE owner_id = %s AND session_id = %s AND answer_key = ANY(%s)",
                (int(owner_id), str(session_id)[:128], keys),
            )
            return {k: (json.loads(d) if isinstance(d, str) else d) for k, d in cur.fetchall()}
    found = _run(work)
    return [found.get(k) for k in keys]


def delete_session(owner_id: int, session_id: str) -> int:
    """Removes every card of a conversation. Best effort for callers that delete a conversation: a failure is logged, never raised."""
    def work(conn):
        with conn.cursor() as cur:
            cur.execute("DELETE FROM chat_factchecks WHERE owner_id = %s AND session_id = %s", (int(owner_id), str(session_id)[:128]))
            return cur.rowcount
    try:
        return _run(work)
    except FactCheckStorageUnavailable:
        return 0
