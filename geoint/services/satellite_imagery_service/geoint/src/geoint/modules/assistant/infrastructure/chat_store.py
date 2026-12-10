"""Durable, per-user assistant chat history and background answers.

Every question and every answer is a row in ``assistant_messages`` (in the operations database, beside the scans), owned by the signed-in
user. An answer is written *while it is made*: status ``running`` with a live progress line and the draft so far, then ``done`` with the final
text and the full response. The browser only reads these rows, so closing, minimising or refreshing the panel loses nothing, and the answer
is waiting when the user comes back. A server restart marks an answer that was still running ``interrupted`` (nothing is working on it).

Owners never see each other's chats: every function takes the owner and filters on it.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from geoint.modules.medium_resolution.store.schema import with_ops_read, with_ops_write
from geoint.sdk import scope as _scope

logger = logging.getLogger(__name__)

HISTORY_TURNS = 8                     # prior turns handed to the model
HISTORY_TURN_CHARS = 3000
DRAFT_FLUSH_SECONDS = 0.6             # how often the streamed draft is written (a write per token would flood the database)
MAX_TITLE = 80
MAX_LIST = 200

_CANCEL: set[str] = set()             # message ids whose user pressed Stop
_RUNNING: set[str] = set()            # messages this process is working on right now
_LOCK = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def current_owner() -> str:
    """Who is asking. With sign-in on it is the account; on an open workstation (no sign-in) every request is the one local user."""
    s = _scope.current_scope()
    if s is not None and (s.user_id or s.actor):
        return str(s.user_id or s.actor)
    return "local"


def _title_from(text: str) -> str:
    one = " ".join((text or "").split())
    return (one[: MAX_TITLE - 1] + "…") if len(one) > MAX_TITLE else (one or "New chat")


def _iso(value: Any) -> Optional[str]:
    return value.isoformat(timespec="seconds") + "Z" if hasattr(value, "isoformat") else (str(value) if value is not None else None)


def _message_row(row: tuple) -> Dict[str, Any]:
    (message_id, conversation_id, seq, role, mode, text, context, status, progress, draft, response_json, error, change_run_id, created, updated) = row
    try:
        response = json.loads(response_json) if response_json else None
    except ValueError:
        response = None
    return {
        "message_id": message_id, "conversation_id": conversation_id, "seq": int(seq), "role": role, "mode": mode,
        "text": text or "", "context": context, "status": status, "progress": progress, "draft": draft or "",
        "response": response, "error": error, "change_run_id": change_run_id,
        "created_at": _iso(created), "updated_at": _iso(updated),
    }


_MESSAGE_COLUMNS = ("message_id, conversation_id, seq, role, mode, text, context, status, progress, draft, response_json, error, "
                    "change_run_id, created_at, updated_at")


# ----------------------------------------------------------------------------------------------------------------- conversations
def _owned(conn: Any, conversation_id: str, owner: str) -> bool:
    return conn.execute("SELECT 1 FROM assistant_conversations WHERE conversation_id = ? AND owner = ? AND deleted_at IS NULL",
                        [conversation_id, owner]).fetchone() is not None


def list_conversations(owner: str, limit: int = 50) -> List[Dict[str, Any]]:
    limit = max(1, min(int(limit), MAX_LIST))

    def work(conn: Any) -> List[Dict[str, Any]]:
        rows = conn.execute(
            """SELECT c.conversation_id, c.title, c.created_at, c.updated_at,
                      (SELECT COUNT(*) FROM assistant_messages m WHERE m.conversation_id = c.conversation_id) AS n,
                      (SELECT COUNT(*) FROM assistant_messages m WHERE m.conversation_id = c.conversation_id AND m.status = 'running') AS running
                 FROM assistant_conversations c
                WHERE c.owner = ? AND c.deleted_at IS NULL
                ORDER BY c.updated_at DESC LIMIT ?""", [owner, limit]).fetchall()
        return [{"conversation_id": r[0], "title": r[1] or "New chat", "created_at": _iso(r[2]), "updated_at": _iso(r[3]),
                 "message_count": int(r[4] or 0), "running": int(r[5] or 0) > 0} for r in rows]
    return with_ops_read(work)


def create_conversation(owner: str, title: Optional[str] = None) -> Dict[str, Any]:
    conversation_id = str(uuid.uuid4())
    now = _now()
    with_ops_write(lambda conn: conn.execute(
        "INSERT INTO assistant_conversations (conversation_id, owner, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        [conversation_id, owner, (title or "").strip()[:MAX_TITLE] or None, now, now]))
    return {"conversation_id": conversation_id, "title": title or "New chat", "created_at": _iso(now), "updated_at": _iso(now),
            "message_count": 0, "running": False}


def rename_conversation(owner: str, conversation_id: str, title: str) -> bool:
    def work(conn: Any) -> bool:
        if not _owned(conn, conversation_id, owner):
            return False
        conn.execute("UPDATE assistant_conversations SET title = ?, updated_at = ? WHERE conversation_id = ?",
                     [(title or "").strip()[:MAX_TITLE] or "New chat", _now(), conversation_id])
        return True
    return with_ops_write(work)


def delete_conversation(owner: str, conversation_id: str) -> bool:
    """Soft delete (the rows stay for the audit trail, the owner no longer sees them). Anything still running for it is stopped."""
    def work(conn: Any) -> Optional[List[str]]:
        if not _owned(conn, conversation_id, owner):
            return None
        conn.execute("UPDATE assistant_conversations SET deleted_at = ? WHERE conversation_id = ?", [_now(), conversation_id])
        return [r[0] for r in conn.execute("SELECT message_id FROM assistant_messages WHERE conversation_id = ? AND status = 'running'",
                                           [conversation_id]).fetchall()]
    running = with_ops_write(work)
    if running is None:
        return False
    with _LOCK:
        _CANCEL.update(running)
    return True


def get_messages(owner: str, conversation_id: str, after_seq: int = 0) -> Optional[List[Dict[str, Any]]]:
    """The messages of one of the owner's conversations (None when it is not theirs)."""
    def work(conn: Any) -> Optional[List[Dict[str, Any]]]:
        if not _owned(conn, conversation_id, owner):
            return None
        rows = conn.execute(f"SELECT {_MESSAGE_COLUMNS} FROM assistant_messages WHERE conversation_id = ? AND seq > ? ORDER BY seq",
                            [conversation_id, int(after_seq)]).fetchall()
        return [_message_row(r) for r in rows]
    return with_ops_read(work)


def get_message(owner: str, message_id: str) -> Optional[Dict[str, Any]]:
    def work(conn: Any) -> Optional[Dict[str, Any]]:
        row = conn.execute(
            f"""SELECT {', '.join('m.' + c.strip() for c in _MESSAGE_COLUMNS.split(','))}
                  FROM assistant_messages m JOIN assistant_conversations c ON c.conversation_id = m.conversation_id
                 WHERE m.message_id = ? AND c.owner = ? AND c.deleted_at IS NULL""", [message_id, owner]).fetchone()
        return _message_row(row) if row else None
    return with_ops_read(work)


def recent_history(conversation_id: str, before_seq: Optional[int] = None) -> List[Dict[str, Any]]:
    """The finished turns the model sees (oldest first), read from the database so a reopened chat continues where it stopped."""
    def work(conn: Any) -> List[Dict[str, Any]]:
        rows = conn.execute(
            """SELECT role, text, context FROM assistant_messages
                WHERE conversation_id = ? AND status = 'done' AND COALESCE(text, '') <> '' AND seq < ?
                ORDER BY seq DESC LIMIT ?""", [conversation_id, before_seq if before_seq is not None else 2**31 - 1, HISTORY_TURNS]).fetchall()
        return [{"role": r[0], "content": (r[1] or "")[:HISTORY_TURN_CHARS], "context": r[2]} for r in reversed(rows)]
    return with_ops_read(work)


# --------------------------------------------------------------------------------------------------------------------- answering
def _update(message_id: str, **fields: Any) -> None:
    """Write some columns of one message (never the indexed ones). Failures are logged, never raised: a lost progress line must not kill an answer."""
    if not fields:
        return
    fields["updated_at"] = _now()
    names = ", ".join(f"{k} = ?" for k in fields)
    try:
        with_ops_write(lambda conn: conn.execute(f"UPDATE assistant_messages SET {names} WHERE message_id = ?", [*fields.values(), message_id]))
    except Exception:  # noqa: BLE001
        logger.warning("Could not save the progress of chat message %s", message_id, exc_info=True)


def start_answer(owner: str, conversation_id: Optional[str], query: str, mode: str,
                 run: Callable[..., Dict[str, Any]], build_response: Callable[[Dict[str, Any]], Dict[str, Any]],
                 on_result: Optional[Callable[[Dict[str, Any], str, str], Optional[str]]] = None) -> Dict[str, Any]:
    """Save the question, start answering it in the background, and return at once with the ids to follow.

    ``run(query, on_progress=, on_token=, history=, mode=)`` is the assistant pipeline; ``build_response(result)`` turns its result into the JSON the
    browser shows; ``on_result(result, owner, message_id)`` may store the result elsewhere (e.g. the change store) and return its change-run id.
    """
    query = (query or "").strip()
    if not query:
        raise ValueError("Query must not be empty.")
    now = _now()
    user_id, assistant_id = str(uuid.uuid4()), str(uuid.uuid4())

    def create(conn: Any) -> tuple[str, int]:
        cid = conversation_id
        if cid:
            if not _owned(conn, cid, owner):
                raise LookupError("conversation")
        else:
            cid = str(uuid.uuid4())
            conn.execute("INSERT INTO assistant_conversations (conversation_id, owner, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                         [cid, owner, _title_from(query), now, now])
        seq = int(conn.execute("SELECT COALESCE(MAX(seq), 0) FROM assistant_messages WHERE conversation_id = ?", [cid]).fetchone()[0])
        # One answer at a time per conversation: a second question while one is running would interleave two replies.
        if conn.execute("SELECT 1 FROM assistant_messages WHERE conversation_id = ? AND status = 'running' LIMIT 1", [cid]).fetchone():
            raise RuntimeError("busy")
        conn.execute("UPDATE assistant_conversations SET updated_at = ?, title = COALESCE(title, ?) WHERE conversation_id = ?", [now, _title_from(query), cid])
        conn.execute("INSERT INTO assistant_messages (message_id, conversation_id, seq, role, mode, text, status, created_at, updated_at) "
                     "VALUES (?, ?, ?, 'user', ?, ?, 'done', ?, ?)", [user_id, cid, seq + 1, mode, query, now, now])
        conn.execute("INSERT INTO assistant_messages (message_id, conversation_id, seq, role, mode, text, status, progress, created_at, updated_at) "
                     "VALUES (?, ?, ?, 'assistant', ?, '', 'running', 'Starting…', ?, ?)", [assistant_id, cid, seq + 2, mode, now, now])
        return cid, seq + 2

    cid, _seq = with_ops_write(create)
    history = recent_history(cid, before_seq=_seq - 1)          # the turns before this question (the question itself is passed separately)
    with _LOCK:
        _RUNNING.add(assistant_id)

    import contextvars
    context = contextvars.copy_context()           # the caller's region scope must follow the request into the worker thread

    def worker() -> None:
        last_flush = 0.0
        draft = ""

        def on_progress(message: str) -> None:
            if _cancelled(assistant_id):
                raise _Cancelled()
            _update(assistant_id, progress=str(message)[:500])

        def on_token(piece: Optional[str]) -> None:
            nonlocal draft, last_flush
            if _cancelled(assistant_id):
                raise _Cancelled()
            draft = "" if piece is None else draft + piece
            if time.monotonic() - last_flush >= DRAFT_FLUSH_SECONDS:
                last_flush = time.monotonic()
                _update(assistant_id, draft=draft)

        try:
            result = run(query, on_progress=on_progress, on_token=on_token, history=history, mode=mode)
            if _cancelled(assistant_id):
                raise _Cancelled()
            response = build_response(result)
            change_run_id = None
            if on_result is not None:
                try:
                    change_run_id = on_result(result, owner, assistant_id)
                except Exception:  # noqa: BLE001 - storing the result elsewhere must never lose the answer itself
                    logger.exception("Could not store the change result of chat message %s", assistant_id)
            text = str(response.get("summary_deterministic") if (response.get("flow") != "live" and response.get("summary_deterministic"))
                       else (response.get("summary") or ""))
            _update(assistant_id, text=text, context=response.get("context"), status="done", progress=None, draft="",
                    response_json=json.dumps(response, default=str), change_run_id=change_run_id, error=None)
        except _Cancelled:
            _update(assistant_id, status="cancelled", progress=None, text=draft or "", error="Stopped.")
        except Exception as exc:  # noqa: BLE001
            logger.exception("Assistant answer %s failed", assistant_id)
            _update(assistant_id, status="error", progress=None, error=str(exc)[:1000], text=draft or "")
        finally:
            with _LOCK:
                _RUNNING.discard(assistant_id)
                _CANCEL.discard(assistant_id)

    threading.Thread(target=context.run, args=(worker,), name=f"assistant-answer-{assistant_id[:8]}", daemon=True).start()
    return {"conversation_id": cid, "user_message_id": user_id, "assistant_message_id": assistant_id}


class _Cancelled(Exception):
    pass


def _cancelled(message_id: str) -> bool:
    with _LOCK:
        return message_id in _CANCEL


def cancel_answer(owner: str, message_id: str) -> bool:
    message = get_message(owner, message_id)
    if not message or message["status"] != "running":
        return False
    with _LOCK:
        running_here = message_id in _RUNNING
        _CANCEL.add(message_id)
    if not running_here:                       # nothing in this process is working on it (a stale row): close it now
        _update(message_id, status="cancelled", progress=None, error="Stopped.")
        with _LOCK:
            _CANCEL.discard(message_id)
    return True


def recover_interrupted() -> int:
    """Once at start-up: an answer still marked running was lost with the previous process. Mark it so the browser stops waiting for it."""
    def work(conn: Any) -> int:
        rows = conn.execute("SELECT message_id FROM assistant_messages WHERE status = 'running'").fetchall()
        for (mid,) in rows:
            conn.execute("UPDATE assistant_messages SET status = 'interrupted', progress = NULL, "
                         "error = 'The server restarted while this answer was being made. Ask again to retry.', updated_at = ? WHERE message_id = ?",
                         [_now(), mid])
        return len(rows)
    try:
        count = with_ops_write(work)
    except Exception:  # noqa: BLE001
        logger.warning("Could not check for interrupted chat answers", exc_info=True)
        return 0
    if count:
        logger.warning("Marked %d chat answer(s) interrupted by the restart", count)
    return count
