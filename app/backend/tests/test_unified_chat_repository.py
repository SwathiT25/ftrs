"""Offline tests for PostgresUnifiedChatRepository using a scripted fake DB-API connection."""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import threading
import uuid
from datetime import datetime, timezone

import pytest

from unified_chat.persistence import (
    Claim, PostgresUnifiedChatRepository, RepositoryConflict, RepositoryUnavailable, SessionNotFound,
)

OWNER = 17
OTHER = 99
SID = str(uuid.uuid4())
RID = str(uuid.uuid4())
TID = str(uuid.uuid4())
HASH = "h" * 64
NOW = datetime(2026, 10, 6, tzinfo=timezone.utc)


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rows = []
        self.rowcount = -1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        sql = " ".join(sql.split())
        self.conn.log.append((sql, params))
        self.rows, self.rowcount = [], -1
        for needle, rows, rowcount in self.conn.rules:
            if needle in sql:
                self.rows = list(rows() if callable(rows) else rows)
                self.rowcount = rowcount
                break

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)


class FakeConn:
    def __init__(self, rules=()):
        self.rules = list(rules)  # (sql substring, rows, rowcount); first match wins
        self.log = []
        self.commits = self.rollbacks = 0

    def cursor(self, cursor_factory=None):
        return FakeCursor(self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commits += 1
        else:
            self.rollbacks += 1
        return False

    def rollback(self):
        self.rollbacks += 1

    def statements(self):
        return [s for s, _ in self.log]

    def find(self, needle):
        return [(s, p) for s, p in self.log if needle in s]


def make_repo(conn, **kw):
    released = []
    pool = object()
    repo = PostgresUnifiedChatRepository(
        pool_factory=lambda: pool, acquire=lambda p: conn,
        release=lambda p, c: released.append((p, c)), **kw,
    )
    repo.released = released
    repo.pool = pool
    return repo


def turn_row(**over):
    row = {
        "turn_id": TID, "session_id": SID, "sequence_no": 4, "payload_hash": HASH, "mode": "news",
        "status": "complete", "response_json": {"answer": "x"}, "claim_token": "tok",
        "claim_version": 2, "lease_until": NOW, "lease_live": False,
    }
    row.update(over)
    return row


def session_row(**over):
    row = {
        "session_id": SID, "owner_id": OWNER, "next_sequence": 3, "active_request_id": None,
        "active_claim_token": None, "active_lease_until": None, "active_lease_live": False,
    }
    row.update(over)
    return row


def claim_kwargs(**over):
    kw = dict(owner_id=str(OWNER), session_id=SID, session_id_supplied=True, request_id=RID,
              payload_hash=HASH, submitted_query="q", mode="news", lease_seconds=120)
    kw.update(over)
    return kw


async def claim(conn, **over):
    return await make_repo(conn).claim_turn(**claim_kwargs(**over))


# ------------------------------------------------------------------ claim_turn

async def test_claim_new_turn_inserts_owner_bound_turn_and_session_state():
    conn = FakeConn([
        ("FROM unified_chat_turns WHERE owner_id=%s AND request_id=%s FOR UPDATE", [], 0),
        ("FROM unified_chat_sessions WHERE session_id=%s FOR UPDATE", [session_row(next_sequence=3)], 1),
    ])
    result = await claim(conn)
    assert (result.session_id, result.sequence, result.claim_version, result.replay) == (SID, 3, 1, None)
    assert result.claim_token and result.mode == "news"
    existing_q = conn.find("WHERE owner_id=%s AND request_id=%s FOR UPDATE")
    assert existing_q and existing_q[0][1] == (OWNER, RID)
    ins = conn.find("INSERT INTO unified_chat_turns")[0]
    assert ins[1][2] == OWNER and ins[1][3] == 3
    upd = conn.find("UPDATE unified_chat_sessions SET next_sequence")[0]
    assert "owner_id=%s" in upd[0] and upd[1][-1] == OWNER and upd[1][0] == 4
    assert conn.commits == 1


async def test_claim_without_supplied_session_creates_it_for_the_owner():
    conn = FakeConn([("FROM unified_chat_sessions WHERE session_id=%s FOR UPDATE", [session_row()], 1)])
    await claim(conn, session_id_supplied=False)
    ins = conn.find("INSERT INTO unified_chat_sessions")[0]
    assert ins[1] == (SID, OWNER)


async def test_claim_other_owners_session_is_session_not_found_and_writes_nothing():
    conn = FakeConn([("FROM unified_chat_sessions WHERE session_id=%s FOR UPDATE", [session_row(owner_id=OTHER)], 1)])
    with pytest.raises(SessionNotFound):
        await claim(conn)
    assert not conn.find("INSERT INTO unified_chat_turns")
    assert not conn.find("UPDATE unified_chat_sessions")
    assert conn.rollbacks >= 1


async def test_claim_missing_session_is_session_not_found():
    conn = FakeConn([])
    with pytest.raises(SessionNotFound):
        await claim(conn)


@pytest.mark.parametrize("status", ["complete", "partial", "failed", "cancelled"])
async def test_claim_completed_row_same_payload_is_replay(status):
    conn = FakeConn([("FOR UPDATE", [turn_row(status=status, response_json=json.dumps({"answer": "x"}))], 1)])
    result = await claim(conn)
    assert result.replay == {"answer": "x"} and result.claim_token == ""
    assert (result.turn_id, result.sequence, result.mode) == (TID, 4, "news")
    assert not conn.find("INSERT") and not conn.find("UPDATE unified_chat")


async def test_claim_replay_with_different_payload_hash_conflicts():
    conn = FakeConn([("FOR UPDATE", [turn_row(payload_hash="z" * 64)], 1)])
    with pytest.raises(RepositoryConflict):
        await claim(conn)
    assert not conn.find("INSERT") and not conn.find("UPDATE unified_chat")


async def test_claim_same_request_with_different_session_conflicts():
    conn = FakeConn([("FOR UPDATE", [turn_row(session_id=str(uuid.uuid4()))], 1)])
    with pytest.raises(RepositoryConflict):
        await claim(conn)


async def test_claim_live_lease_on_same_request_conflicts():
    conn = FakeConn([
        ("WHERE owner_id=%s AND request_id=%s FOR UPDATE", [turn_row(status="pending", lease_live=True)], 1),
        ("FROM unified_chat_sessions WHERE session_id=%s FOR UPDATE", [session_row(active_request_id=RID)], 1),
    ])
    with pytest.raises(RepositoryConflict, match="in progress"):
        await claim(conn)
    assert not conn.find("UPDATE unified_chat")


async def test_claim_expired_own_request_reclaims_with_bumped_version():
    conn = FakeConn([
        ("WHERE owner_id=%s AND request_id=%s FOR UPDATE", [turn_row(status="pending", claim_version=2)], 1),
        ("FROM unified_chat_sessions WHERE session_id=%s FOR UPDATE", [session_row(active_request_id=RID)], 1),
    ])
    result = await claim(conn)
    assert result.claim_version == 3 and result.turn_id == TID and result.replay is None
    assert conn.find("UPDATE unified_chat_turns SET claim_token")[0][1][1] == 3
    assert conn.find("UPDATE unified_chat_sessions")[0][1][-1] == OWNER


async def test_claim_superseded_request_conflicts():
    conn = FakeConn([
        ("WHERE owner_id=%s AND request_id=%s FOR UPDATE", [turn_row(status="pending")], 1),
        ("FROM unified_chat_sessions WHERE session_id=%s FOR UPDATE",
         [session_row(active_request_id=str(uuid.uuid4()))], 1),
    ])
    with pytest.raises(RepositoryConflict, match="superseded"):
        await claim(conn)


async def test_claim_session_with_other_live_active_request_conflicts():
    conn = FakeConn([("FROM unified_chat_sessions WHERE session_id=%s FOR UPDATE",
                      [session_row(active_request_id=str(uuid.uuid4()), active_lease_live=True)], 1)])
    with pytest.raises(RepositoryConflict, match="in-progress"):
        await claim(conn)
    assert not conn.find("INSERT INTO unified_chat_turns")


async def test_claim_fences_expired_active_request_before_inserting_new_turn():
    stale = str(uuid.uuid4())
    conn = FakeConn([("FROM unified_chat_sessions WHERE session_id=%s FOR UPDATE",
                      [session_row(active_request_id=stale, active_lease_live=False)], 1)])
    result = await claim(conn)
    stmts = conn.statements()
    fence_idx = next(i for i, s in enumerate(stmts) if "SET status='failed'" in s)
    insert_idx = next(i for i, s in enumerate(stmts) if "INSERT INTO unified_chat_turns" in s)
    assert fence_idx < insert_idx
    sql, params = conn.log[fence_idx]
    assert "owner_id=%s AND request_id=%s AND status='pending'" in sql
    assert "claim_version=claim_version+1" in sql and "lease_until=NULL" in sql
    assert json.loads(params[1]) == {"status": "failed", "error": "claim_expired"}
    assert params[2:] == (OWNER, stale)
    assert params[0] != result.claim_token  # fenced worker's token differs from the new claim's
    assert conn.commits == 1


# ------------------------------------------------------------------ complete / fail

def finish_rules(rowcount):
    return [("UPDATE unified_chat_turns SET status", [], rowcount)]


CLAIM = Claim(SID, TID, 3, "tok-1", 5)


async def test_complete_turn_matches_claim_token_version_pending_and_clears_session():
    conn = FakeConn(finish_rules(1))
    await make_repo(conn).complete_turn(
        CLAIM, owner_id=str(OWNER), response={"a": 1}, answer_markdown="md", citations=[], coverage={}, timings_ms={})
    sql, params = conn.find("UPDATE unified_chat_turns SET status")[0]
    assert "WHERE turn_id=%s AND owner_id=%s AND claim_token=%s AND claim_version=%s AND status='pending'" in sql
    assert params[0] == "complete" and params[-4:] == (TID, OWNER, "tok-1", 5)
    s_sql, s_params = conn.find("UPDATE unified_chat_sessions")[0]
    for col in ("active_request_id=NULL", "active_claim_token=NULL", "active_lease_until=NULL"):
        assert col in s_sql
    assert "owner_id=%s AND active_claim_token=%s AND active_claim_version=%s" in s_sql
    assert s_params == (SID, OWNER, "tok-1", 5)
    assert conn.commits == 1 and conn.rollbacks == 0


@pytest.mark.parametrize("status", ["failed", "cancelled"])
async def test_fail_turn_clears_session_claim_in_same_transaction(status):
    conn = FakeConn(finish_rules(1))
    await make_repo(conn).fail_turn(CLAIM, owner_id=str(OWNER), status=status, response={"status": status})
    assert conn.find("UPDATE unified_chat_turns SET status")[0][1][0] == status
    assert "active_lease_until=NULL" in conn.find("UPDATE unified_chat_sessions")[0][0]
    assert conn.commits == 1


async def test_complete_status_partial_is_passed_through():
    conn = FakeConn(finish_rules(1))
    await make_repo(conn).complete_turn(
        CLAIM, owner_id=str(OWNER), status="partial", response={}, answer_markdown="", citations=[],
        coverage={}, timings_ms={})
    assert conn.find("UPDATE unified_chat_turns SET status")[0][1][0] == "partial"


@pytest.mark.parametrize("rowcount", [0, 2, -1])
async def test_finish_with_rowcount_not_one_conflicts_and_leaves_session_alone(rowcount):
    conn = FakeConn(finish_rules(rowcount))
    repo = make_repo(conn)
    with pytest.raises(RepositoryConflict):
        await repo.fail_turn(CLAIM, owner_id=str(OWNER))
    assert not conn.find("UPDATE unified_chat_sessions")
    assert conn.commits == 0 and conn.rollbacks >= 1
    assert repo.released == [(repo.pool, conn)]


async def test_finish_for_other_owner_binds_that_owner():
    conn = FakeConn(finish_rules(0))
    with pytest.raises(RepositoryConflict):
        await make_repo(conn).fail_turn(CLAIM, owner_id=str(OTHER))
    assert conn.find("UPDATE unified_chat_turns SET status")[0][1][-3] == OTHER


# ------------------------------------------------------------------ get_memory

def mem_row(seq, **over):
    row = {"turn_id": f"t{seq}", "user_message": f"q{seq}", "mode": "news", "status": "complete",
           "created_at": NOW, "resolved_question": None, "dialogue_topics": None,
           "response_status": None, "assistant_clarification": None}
    row.update(over)
    return row


async def test_get_memory_query_shape_and_chronological_order():
    conn = FakeConn([("FROM unified_chat_turns t", [mem_row(3), mem_row(2), mem_row(1)], 3)])
    rows = await make_repo(conn).get_memory(owner_id=str(OWNER), session_id=SID, allowed_modes={"news"}, limit=3)
    assert [r["turn_id"] for r in rows] == ["t1", "t2", "t3"]
    sql, params = conn.find("FROM unified_chat_turns t")[0]
    assert "t.owner_id=%s" in sql and "s.owner_id=t.owner_id" in sql
    assert "t.status IN ('complete','partial')" in sql and "t.mode = ANY(%s)" in sql
    assert "ORDER BY t.sequence_no DESC LIMIT %s" in sql
    assert params == (OWNER, SID, ["news"], 3)


@pytest.mark.parametrize("asked,expected", [(100, 6), (6, 6), (2, 2), (-5, 0)])
async def test_get_memory_limit_is_capped_at_six(asked, expected):
    conn = FakeConn([("FROM unified_chat_turns t", [], 0)])
    await make_repo(conn).get_memory(owner_id=str(OWNER), session_id=SID, allowed_modes={"news"}, limit=asked)
    assert conn.find("FROM unified_chat_turns t")[0][1][-1] == expected


async def test_get_memory_parses_json_columns_and_clarification():
    capsule = {"standalone": "who is X"}
    conn = FakeConn([("FROM unified_chat_turns t", [
        mem_row(2, resolved_question=json.dumps(capsule), dialogue_topics=["a", "b"],
                response_status="clarification_required", assistant_clarification="which X?"),
        mem_row(1, resolved_question={"already": "dict"}),
    ], 2)])
    rows = await make_repo(conn).get_memory(owner_id=str(OWNER), session_id=SID, allowed_modes={"news", "social"})
    assert rows[0]["response_json"] == {"resolved_question": {"already": "dict"}}
    assert rows[1]["response_json"] == {
        "resolved_question": capsule, "dialogue_topics": ["a", "b"],
        "status": "clarification_required", "assistant_clarification": "which X?"}
    assert "resolved_question" not in rows[1] and "response_status" not in rows[1]


async def test_get_memory_ignores_malformed_json_without_crashing():
    conn = FakeConn([("FROM unified_chat_turns t", [
        mem_row(1, resolved_question="{not json", dialogue_topics="[1, 2"),
        mem_row(2, resolved_question="null", dialogue_topics="also bad"),
    ], 2)])
    rows = await make_repo(conn).get_memory(owner_id=str(OWNER), session_id=SID, allowed_modes={"news"})
    assert [r["response_json"] for r in rows] == [{}, {}]


async def test_get_memory_other_owner_gets_nothing():
    conn = FakeConn([("FROM unified_chat_turns t", [], 0)])
    rows = await make_repo(conn).get_memory(owner_id=str(OTHER), session_id=SID, allowed_modes={"news"})
    assert rows == [] and conn.find("FROM unified_chat_turns t")[0][1][0] == OTHER


async def test_get_memory_pgcode_02000_maps_to_session_not_found():
    class NoSession(Exception):
        pgcode = "02000"

    conn = FakeConn()
    repo = make_repo(conn)
    repo._acquire = lambda p: conn
    conn.cursor = lambda cursor_factory=None: (_ for _ in ()).throw(NoSession("x"))
    with pytest.raises(SessionNotFound):
        await repo.get_memory(owner_id=str(OWNER), session_id=SID, allowed_modes={"news"})
    assert repo.released


async def test_get_memory_invalid_session_uuid_is_wrapped_unavailable():
    with pytest.raises(RepositoryUnavailable):
        await make_repo(FakeConn()).get_memory(owner_id=str(OWNER), session_id="nope", allowed_modes={"news"})


# ------------------------------------------------------------------ list / history / delete

async def test_list_sessions_is_owner_scoped_sorted_modes_and_limit_clamped():
    rows = [{"session_id": SID, "created_at": NOW, "updated_at": NOW}]
    conn = FakeConn([("FROM unified_chat_sessions s", rows, 1)])
    out = await make_repo(conn).list_sessions(str(OWNER), {"social", "news"}, limit=1000)
    assert out == rows
    sql, params = conn.find("FROM unified_chat_sessions s")[0]
    assert "s.owner_id=%s" in sql and "t.owner_id=s.owner_id" in sql and "t.mode = ANY(%s)" in sql
    # one card per conversation, same shape as the News/Social session lists
    for column in ("AS turn_count", "AS title", "AS last_question", "AS modes", "t.status IN ('complete','partial')"):
        assert column in sql, column
    assert params == (OWNER, ["news", "social"], 100)
    conn2 = FakeConn([("FROM unified_chat_sessions s", [], 0)])
    await make_repo(conn2).list_sessions(str(OTHER), {"news"}, limit=0)
    assert conn2.find("FROM unified_chat_sessions s")[0][1] == (OTHER, ["news"], 1)


async def test_history_other_owner_session_is_not_found_and_turns_not_queried():
    conn = FakeConn([("SELECT 1 FROM unified_chat_sessions", [], 0)])
    with pytest.raises(SessionNotFound):
        await make_repo(conn).get_history(str(OTHER), SID, {"news"})
    sql, params = conn.find("SELECT 1 FROM unified_chat_sessions")[0]
    assert "owner_id=%s AND session_id=%s" in sql and params == (OTHER, SID)
    assert not conn.find("FROM unified_chat_turns")
    assert conn.rollbacks >= 1


async def test_history_returns_owner_and_mode_filtered_turns_in_order():
    rows = [{"turn_id": "a"}, {"turn_id": "b"}]
    conn = FakeConn([("SELECT 1 FROM unified_chat_sessions", [{"?column?": 1}], 1),
                     ("FROM unified_chat_turns", rows, 2)])
    out = await make_repo(conn).get_history(str(OWNER), SID, {"news", "social"})
    assert out == rows
    sql, params = conn.find("FROM unified_chat_turns")[0]
    assert "owner_id=%s AND session_id=%s" in sql and "status IN ('complete','partial')" in sql
    assert "mode = ANY(%s)" in sql and "ORDER BY sequence_no ASC" in sql
    assert params[:2] == (OWNER, SID) and sorted(params[2]) == ["news", "social"]


async def test_delete_session_binds_owner_and_reports_rowcount():
    conn = FakeConn([("DELETE FROM unified_chat_sessions", [], 1)])
    assert await make_repo(conn).delete_session(str(OWNER), SID) is True
    sql, params = conn.find("DELETE FROM unified_chat_sessions")[0]
    assert "owner_id=%s AND session_id=%s" in sql and params == (OWNER, SID)
    conn = FakeConn([("DELETE FROM unified_chat_sessions", [], 0)])
    assert await make_repo(conn).delete_session(str(OTHER), SID) is False
    assert conn.find("DELETE")[0][1][0] == OTHER


async def test_delete_turn_binds_owner_and_never_deletes_pending():
    conn = FakeConn([("DELETE FROM unified_chat_turns", [], 1)])
    assert await make_repo(conn).delete_turn(str(OWNER), SID, TID) is True
    sql, params = conn.find("DELETE FROM unified_chat_turns")[0]
    assert "owner_id=%s AND session_id=%s AND turn_id=%s" in sql and "status <> 'pending'" in sql
    assert params == (OWNER, SID, TID)
    conn = FakeConn([("DELETE FROM unified_chat_turns", [], 0)])
    assert await make_repo(conn).delete_turn(str(OTHER), SID, TID) is False


@pytest.mark.parametrize("bad", ["x", "", "1234"])
async def test_delete_with_malformed_ids_is_unavailable_not_a_query(bad):
    conn = FakeConn()
    with pytest.raises(RepositoryUnavailable):
        await make_repo(conn).delete_session(str(OWNER), bad)
    with pytest.raises(RepositoryUnavailable):
        await make_repo(conn).delete_turn(str(OWNER), SID, bad)
    assert not conn.find("DELETE")


async def test_non_integer_owner_id_never_reaches_sql():
    conn = FakeConn()
    with pytest.raises(RepositoryUnavailable):
        await make_repo(conn).delete_session("1; DROP TABLE x", SID)
    assert not conn.find("DELETE")


# ------------------------------------------------------------------ timeouts / release

OPS = {
    "is_available": lambda r: r.is_available(),
    "claim": lambda r: r.claim_turn(**claim_kwargs()),
    "memory": lambda r: r.get_memory(owner_id=str(OWNER), session_id=SID, allowed_modes={"news"}),
    "complete": lambda r: r.complete_turn(CLAIM, owner_id=str(OWNER), response={}, answer_markdown="",
                                          citations=[], coverage={}, timings_ms={}),
    "fail": lambda r: r.fail_turn(CLAIM, owner_id=str(OWNER)),
    "list": lambda r: r.list_sessions(str(OWNER), {"news"}),
    "history": lambda r: r.get_history(str(OWNER), SID, {"news"}),
    "delete_session": lambda r: r.delete_session(str(OWNER), SID),
    "delete_turn": lambda r: r.delete_turn(str(OWNER), SID, TID),
}


def permissive_conn():
    return FakeConn([
        ("FROM unified_chat_sessions WHERE session_id=%s FOR UPDATE", [session_row()], 1),
        ("SELECT 1 FROM unified_chat_sessions", [{"x": 1}], 1),
        ("to_regclass", [(True,)], 1),
        ("UPDATE unified_chat_turns SET status", [], 1),
        ("DELETE", [], 1),
    ])


@pytest.mark.parametrize("name", sorted(OPS))
async def test_every_operation_sets_local_statement_timeout_first_and_releases_connection(name):
    conn = permissive_conn()
    repo = make_repo(conn)
    await OPS[name](repo)
    first_sql = conn.log[0][0]
    assert first_sql.startswith("SET LOCAL statement_timeout = '") and first_sql.endswith("ms'")
    assert repo.released == [(repo.pool, conn)]


async def test_claim_also_sets_lock_timeout():
    conn = permissive_conn()
    await OPS["claim"](make_repo(conn))
    assert any(s.startswith("SET LOCAL lock_timeout") for s in conn.statements()[:3])


@pytest.mark.parametrize("name", sorted(OPS))
async def test_connection_is_released_when_the_query_fails(name):
    class Boom(Exception):
        pass

    conn = permissive_conn()
    conn.cursor = lambda cursor_factory=None: (_ for _ in ()).throw(Boom("host=10.1.2.3 password=hunter2"))
    repo = make_repo(conn)
    with pytest.raises(RepositoryUnavailable) as err:
        await OPS[name](repo)
    assert "hunter2" not in str(err.value) and "10.1.2.3" not in str(err.value)
    assert repo.released == [(repo.pool, conn)]


# ------------------------------------------------------------------ _run

async def test_run_busy_slots_raise_unavailable_without_running_work():
    repo = make_repo(FakeConn())
    repo._slots = threading.BoundedSemaphore(1)
    repo._slots.acquire()
    ran = []
    with pytest.raises(RepositoryUnavailable, match="busy"):
        await repo._run(lambda: ran.append(1))
    assert ran == []


async def test_run_timeout_raises_unavailable_and_slot_frees_when_worker_finishes():
    repo = make_repo(FakeConn(), operation_timeout_s=0.2)
    repo._slots = threading.BoundedSemaphore(1)
    gate = threading.Event()
    with pytest.raises(RepositoryUnavailable, match="timed out"):
        await repo._run(lambda: gate.wait(5))
    assert repo._slots.acquire(blocking=False) is False  # still held by the running worker
    gate.set()
    for _ in range(100):
        await asyncio.sleep(0.02)
        if repo._slots.acquire(blocking=False):
            break
    else:
        pytest.fail("slot was never released")


async def test_run_wraps_driver_errors_without_leaking_detail():
    repo = make_repo(FakeConn())

    def boom():
        raise RuntimeError('connection to "db.internal:5432" failed: password authentication failed for "svc"')

    with pytest.raises(RepositoryUnavailable) as err:
        await repo._run(boom)
    assert str(err.value) == "Unified chat persistence is unavailable"
    assert "db.internal" not in str(err.value) and "svc" not in str(err.value)
    assert repo._slots.acquire(blocking=False)  # slot released after failure


@pytest.mark.parametrize("exc", [RepositoryConflict("c"), SessionNotFound("s"), RepositoryUnavailable("u")])
async def test_run_passes_domain_errors_through_unchanged(exc):
    repo = make_repo(FakeConn())

    def raiser():
        raise exc

    with pytest.raises(type(exc)) as err:
        await repo._run(raiser)
    assert err.value is exc


async def test_run_executor_submit_failure_is_unavailable_and_releases_slot():
    repo = make_repo(FakeConn())
    repo._executor.shutdown()
    with pytest.raises(RepositoryUnavailable, match="unavailable"):
        await repo._run(lambda: 1)
    assert repo._slots.acquire(blocking=False)


async def test_operation_timeout_is_clamped():
    assert make_repo(FakeConn(), operation_timeout_s=0)._operation_timeout_s == 0.2
    assert make_repo(FakeConn(), operation_timeout_s=999)._operation_timeout_s == 10.0


async def test_is_available_reflects_schema_probe():
    conn = FakeConn([("to_regclass", [(True,)], 1)])
    assert await make_repo(conn).is_available() is True
    conn = FakeConn([("to_regclass", [(False,)], 1)])
    assert await make_repo(conn).is_available() is False
    conn = FakeConn([("to_regclass", [], 0)])
    assert await make_repo(conn).is_available() is False


def _sync(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return wrapper


# No pytest-asyncio in the image: run every async test on its own event loop.
for _name, _obj in list(globals().items()):
    if _name.startswith("test_") and inspect.iscoroutinefunction(_obj):
        globals()[_name] = _sync(_obj)
