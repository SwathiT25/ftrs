"""Saved assistant chats: per-user privacy, answers made in the background and kept in the database, history, stop, restart recovery."""
from __future__ import annotations

import threading
import time

import pytest

from geoint.modules.assistant.infrastructure import chat_store
from geoint.modules.medium_resolution.store import schema


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "ops.duckdb"
    monkeypatch.setenv("FORTRESS_OPS_DB_PATH", str(path))
    monkeypatch.setenv("FORTRESS_LOCK_DIR", str(tmp_path / "locks"))
    schema.ensure_schema(path)
    chat_store._CANCEL.clear()
    chat_store._RUNNING.clear()
    return path


def _wait(owner, message_id, want=("done", "error", "cancelled", "interrupted"), timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        m = chat_store.get_message(owner, message_id)
        if m and m["status"] in want:
            return m
        time.sleep(0.05)
    raise AssertionError("answer did not finish")


def _fake_run(answer="Hello there", seen=None):
    def run(query, *, on_progress, on_token, history, mode):
        if seen is not None:
            seen.append((query, list(history), mode))
        on_progress("Resolving…")
        for piece in answer.split(" "):
            on_token(piece + " ")
        return {"flow": "general", "answer": answer, "context": f"ctx:{query}"}
    return run


def _resp(result):
    return {"flow": result["flow"], "summary": result["answer"], "context": result["context"]}


def test_answer_is_saved_in_the_background_and_history_comes_back(db):
    seen: list = []
    first = chat_store.start_answer("alice", None, "What is NDVI?", "hybrid", _fake_run("A vegetation index", seen), _resp)
    done = _wait("alice", first["assistant_message_id"])
    assert done["status"] == "done" and done["text"] == "A vegetation index" and done["context"] == "ctx:What is NDVI?"
    assert done["response"]["flow"] == "general" and done["draft"] == "" and done["progress"] is None
    # the second question continues the same conversation and the model sees the first turn, read from the database
    second = chat_store.start_answer("alice", first["conversation_id"], "And EVI?", "hybrid", _fake_run("Another index", seen), _resp)
    _wait("alice", second["assistant_message_id"])
    assert seen[0][1] == []                                                       # nothing before the first question
    assert [t["role"] for t in seen[1][1]] == ["user", "assistant"] and seen[1][1][0]["content"] == "What is NDVI?"
    messages = chat_store.get_messages("alice", first["conversation_id"])
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"] and [m["seq"] for m in messages] == [1, 2, 3, 4]
    convo = chat_store.list_conversations("alice")
    assert len(convo) == 1 and convo[0]["title"] == "What is NDVI?" and convo[0]["message_count"] == 4 and not convo[0]["running"]


def test_each_user_only_sees_their_own_chats(db):
    a = chat_store.start_answer("alice", None, "Alice question", "hybrid", _fake_run(), _resp)
    _wait("alice", a["assistant_message_id"])
    assert chat_store.list_conversations("bob") == []
    assert chat_store.get_messages("bob", a["conversation_id"]) is None
    assert chat_store.get_message("bob", a["assistant_message_id"]) is None
    assert chat_store.rename_conversation("bob", a["conversation_id"], "mine now") is False
    assert chat_store.delete_conversation("bob", a["conversation_id"]) is False
    with pytest.raises(LookupError):
        chat_store.start_answer("bob", a["conversation_id"], "sneaky", "hybrid", _fake_run(), _resp)
    assert chat_store.cancel_answer("bob", a["assistant_message_id"]) is False
    assert len(chat_store.list_conversations("alice")) == 1


def test_one_running_answer_per_chat_and_stop(db):
    gate = threading.Event()

    def slow(query, *, on_progress, on_token, history, mode):
        on_progress("Working…")
        for _ in range(200):
            if gate.is_set():
                break
            on_token("x")
            time.sleep(0.02)
        return {"flow": "general", "answer": "late", "context": None}

    s = chat_store.start_answer("alice", None, "Long job", "hybrid", slow, _resp)
    running = chat_store.get_message("alice", s["assistant_message_id"])
    assert running["status"] == "running"
    with pytest.raises(RuntimeError, match="busy"):
        chat_store.start_answer("alice", s["conversation_id"], "Another", "hybrid", _fake_run(), _resp)
    assert any(c["running"] for c in chat_store.list_conversations("alice"))
    assert chat_store.cancel_answer("alice", s["assistant_message_id"]) is True
    stopped = _wait("alice", s["assistant_message_id"])
    assert stopped["status"] == "cancelled"
    # the chat is free again
    again = chat_store.start_answer("alice", s["conversation_id"], "Next", "hybrid", _fake_run("ok"), _resp)
    assert _wait("alice", again["assistant_message_id"])["status"] == "done"


def test_a_failed_answer_is_kept_as_an_error(db):
    def boom(query, **_):
        raise RuntimeError("model down")
    s = chat_store.start_answer("alice", None, "Q", "hybrid", boom, _resp)
    m = _wait("alice", s["assistant_message_id"])
    assert m["status"] == "error" and "model down" in m["error"]
    # a failed answer is not fed back to the model as history
    assert chat_store.recent_history(s["conversation_id"]) == [{"role": "user", "content": "Q", "context": None}]


def test_restart_marks_running_answers_interrupted(db):
    first = chat_store.start_answer("alice", None, "Q", "hybrid", _fake_run(), _resp)
    _wait("alice", first["assistant_message_id"])             # a finished answer is never touched by the recovery
    # simulate a process that died mid-answer: a row still 'running' that nothing is working on
    def seed(conn):
        conn.execute("INSERT INTO assistant_conversations VALUES ('c1','alice','t', now(), now(), NULL)")
        conn.execute("INSERT INTO assistant_messages (message_id, conversation_id, seq, role, status, created_at, updated_at) VALUES ('m1','c1',1,'assistant','running', now(), now())")
    schema.with_ops_write(seed)
    assert chat_store.recover_interrupted() == 1
    m = chat_store.get_message("alice", "m1")
    assert m["status"] == "interrupted" and "restarted" in m["error"]
    # Stop on such a stale row simply closes it
    schema.with_ops_write(lambda c: c.execute("UPDATE assistant_messages SET status = 'running' WHERE message_id = 'm1'"))
    assert chat_store.cancel_answer("alice", "m1") is True
    assert chat_store.get_message("alice", "m1")["status"] == "cancelled"


def test_rename_and_delete(db):
    s = chat_store.start_answer("alice", None, "Q", "hybrid", _fake_run(), _resp)
    _wait("alice", s["assistant_message_id"])
    assert chat_store.rename_conversation("alice", s["conversation_id"], "Renamed")
    assert chat_store.list_conversations("alice")[0]["title"] == "Renamed"
    assert chat_store.delete_conversation("alice", s["conversation_id"]) is True
    assert chat_store.list_conversations("alice") == []
    assert chat_store.get_messages("alice", s["conversation_id"]) is None
