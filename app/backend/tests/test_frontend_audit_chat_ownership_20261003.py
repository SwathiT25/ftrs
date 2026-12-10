"""Offline regression tests for the 2026-10-03 chat ownership remediation."""
import asyncio
import contextvars
import importlib.util
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from news_backend.services.session_store import (
    SessionOwnershipError, _assert_session_owner, _session_owner,
)
from social_media_service.modules.social.infrastructure.session_store import (
    SessionOwnershipError as SocialSessionOwnershipError,
    _assert_owner,
)
from social_media_service.modules.social.infrastructure import session_store as social_store


@pytest.mark.parametrize("row", [{"owner_id": None}, {"owner_id": "user-A"}])
def test_news_rejects_legacy_unowned_and_foreign_sessions(row):
    cursor = MagicMock()
    cursor.fetchone.return_value = row
    with pytest.raises(SessionOwnershipError):
        _assert_session_owner(cursor, "session-x", "user-B")


def test_news_allows_missing_session_for_explicit_new_creation():
    cursor = MagicMock()
    cursor.fetchone.return_value = None
    assert _assert_session_owner(cursor, "new-session", "user-A") is False


def test_news_requires_authenticated_owner():
    with pytest.raises(SessionOwnershipError):
        _assert_session_owner(MagicMock(), "session-x", None)


@pytest.mark.parametrize("row", [{"owner_id": None}, {"owner_id": "user-A"}])
def test_social_rejects_legacy_unowned_and_foreign_sessions(row):
    cursor = MagicMock()
    cursor.fetchone.return_value = row
    with pytest.raises(SocialSessionOwnershipError):
        _assert_owner(cursor, "session-x", "user-B")


def test_social_allows_unknown_session_to_be_created_by_caller():
    cursor = MagicMock()
    cursor.fetchone.return_value = None
    _assert_owner(cursor, "new-session", "user-A")


_MISSING = object()


class _SocialWriteConnection:
    """Deterministic committed-row appearance between precheck and INSERT.

    The competing row is outside this transaction and survives its rollback.
    Caller writes are staged until commit, making ownership/timestamp changes
    observable even if an unsafe caller would eventually roll back.
    """

    closed = False

    def __init__(self, *, existing_owner=_MISSING, concurrent_owner=_MISSING, sequence=0):
        self.row = None if existing_owner is _MISSING else {
            "session_id": "session-race", "owner_id": existing_owner, "updated_at": "unchanged",
        }
        self.concurrent_owner = concurrent_owner
        self.sequence = sequence
        self.statements = []
        self.session_updates = 0
        self.owner_claims = 0
        self.sequence_reads = 0
        self.turn_inserts = []
        self.outcome_inserts = []
        self.locked = False
        self.commits = 0
        self.rollbacks = 0
        self.staged_row = None

    def cursor(self, **_kwargs):
        connection = self

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, sql, params):
                query = " ".join(sql.split())
                connection.statements.append((query, params))
                self.result = None
                if query.startswith("SELECT owner_id FROM social_sessions"):
                    self.result = connection.row
                elif query.startswith("INSERT INTO social_sessions"):
                    assert params[0] == "session-race"
                    if connection.concurrent_owner is not _MISSING:
                        assert connection.row is None
                        connection.row = {
                            "session_id": params[0], "owner_id": connection.concurrent_owner,
                            "updated_at": "unchanged",
                        }
                        connection.concurrent_owner = _MISSING
                    if connection.row is None:
                        connection.staged_row = {
                            "session_id": params[0], "owner_id": params[1], "updated_at": "created",
                        }
                    elif "DO UPDATE" in query:
                        # Model the old unsafe upsert too: the regressions must
                        # catch its timestamp touch and NULL-owner claim.
                        connection.session_updates += 1
                        connection.staged_row = {**connection.row, "updated_at": "touched"}
                        if connection.row["owner_id"] is None and params[1] is not None:
                            connection.owner_claims += 1
                            connection.staged_row["owner_id"] = params[1]
                elif "FROM social_sessions" in query and query.endswith("FOR UPDATE"):
                    connection.locked = True
                    self.result = connection.staged_row or connection.row
                elif query.startswith("UPDATE social_sessions"):
                    assert connection.locked, "timestamp update must follow the row lock"
                    connection.session_updates += 1
                    connection.staged_row = {**(connection.staged_row or connection.row), "updated_at": "touched"}
                elif "MAX(sequence)" in query:
                    assert connection.locked, "sequence allocation must follow the row lock"
                    connection.sequence_reads += 1
                    self.result = {"next_sequence": connection.sequence + 1}
                elif query.startswith("INSERT INTO social_turns "):
                    assert connection.locked
                    connection.turn_inserts.append(params)
                elif query.startswith("INSERT INTO social_turn_outcomes "):
                    connection.outcome_inserts.append(params)
                else:
                    raise AssertionError(f"Unexpected fixture SQL: {query}")

            def fetchone(self):
                return self.result

        return Cursor()

    def commit(self):
        self.commits += 1
        if self.staged_row is not None:
            self.row = self.staged_row
            self.staged_row = None

    def rollback(self):
        self.rollbacks += 1
        self.staged_row = None


def _install_social_write_fixture(monkeypatch, **kwargs):
    conn = _SocialWriteConnection(**kwargs)
    pool = MagicMock()
    monkeypatch.setattr(social_store, "_get_pool", lambda: pool)
    monkeypatch.setattr(social_store, "_get_conn", lambda _pool: conn)
    return social_store.SessionStore(), conn, pool


@pytest.mark.parametrize("concurrent_owner", ["user-A", None])
def test_social_first_writer_race_rejects_foreign_or_null_owner_before_mutation(monkeypatch, concurrent_owner):
    store, conn, pool = _install_social_write_fixture(monkeypatch, concurrent_owner=concurrent_owner)
    with pytest.raises(SocialSessionOwnershipError):
        store.record_turn("session-race", "B question", "B answer", owner_id="user-B")
    assert conn.statements[0][0].startswith("SELECT owner_id")
    assert conn.locked
    assert conn.row["owner_id"] == concurrent_owner
    assert conn.row["updated_at"] == "unchanged"
    assert conn.owner_claims == conn.session_updates == conn.sequence_reads == 0
    assert conn.turn_inserts == conn.outcome_inserts == []
    assert conn.staged_row is None
    assert conn.rollbacks == 1
    assert conn.commits == 0
    pool.putconn.assert_called_once_with(conn, close=False)


@pytest.mark.parametrize("row_source", ["new", "existing", "concurrent-same-owner"])
def test_social_first_writer_and_same_owner_writes_succeed(monkeypatch, row_source):
    kwargs = {"sequence": 2 if row_source == "existing" else 0}
    if row_source == "existing":
        kwargs["existing_owner"] = "user-A"
    elif row_source == "concurrent-same-owner":
        kwargs["concurrent_owner"] = "user-A"
    store, conn, pool = _install_social_write_fixture(monkeypatch, **kwargs)
    expected_turn = "T3" if row_source == "existing" else "T1"
    assert store.record_turn("session-race", "A question", "A answer", owner_id="user-A") == expected_turn
    assert conn.row["owner_id"] == "user-A"
    assert conn.owner_claims == 0
    assert conn.session_updates == conn.sequence_reads == 1
    assert len(conn.turn_inserts) == len(conn.outcome_inserts) == 1
    assert conn.turn_inserts[0][:5] == (expected_turn, "session-race", conn.sequence + 1, "A question", "A answer")
    assert conn.commits == 1
    assert conn.rollbacks == 0
    queries = [query for query, _params in conn.statements]
    lock_index = next(i for i, query in enumerate(queries) if query.endswith("FOR UPDATE"))
    update_index = next(i for i, query in enumerate(queries) if query.startswith("UPDATE social_sessions"))
    sequence_index = next(i for i, query in enumerate(queries) if "MAX(sequence)" in query)
    turn_index = next(i for i, query in enumerate(queries) if query.startswith("INSERT INTO social_turns "))
    assert lock_index < update_index < sequence_index < turn_index
    pool.putconn.assert_called_once_with(conn, close=False)


@pytest.mark.parametrize("existing_owner", [_MISSING, None, "user-A"])
def test_social_none_owner_dev_policy_is_preserved_without_claiming_rows(monkeypatch, existing_owner):
    store, conn, _pool = _install_social_write_fixture(monkeypatch, existing_owner=existing_owner)
    assert store.record_turn("session-race", "dev question", "dev answer", owner_id=None) == "T1"
    assert conn.row["owner_id"] == (None if existing_owner is _MISSING else existing_owner)
    assert conn.owner_claims == 0
    assert conn.commits == 1
    assert conn.rollbacks == 0


def test_concurrent_news_chat_routes_propagate_distinct_owners_into_worker(monkeypatch):
    """Exercise the route's pipeline failure path and to_thread persistence offline."""
    if "jwt" not in sys.modules and importlib.util.find_spec("jwt") is None:
        # The handler is invoked with fixture identities (auth itself is not
        # under test), so stub the absent crypto package without installing it.
        jwt_stub = types.ModuleType("jwt")
        jwt_stub.PyJWTError = type("PyJWTError", (Exception,), {})
        jwt_stub.ExpiredSignatureError = type("ExpiredSignatureError", (jwt_stub.PyJWTError,), {})
        jwt_stub.encode = lambda *_args, **_kwargs: "offline-token"
        jwt_stub.decode = lambda *_args, **_kwargs: {}
        sys.modules["jwt"] = jwt_stub
    from news_backend.routers import chat as news_chat_router
    from news_backend.schemas.chat import ChatRequest
    seen = []

    async def offline_to_thread(function, *args, **kwargs):
        # This runner cannot create native threads (even a trivial
        # asyncio.to_thread(lambda: None) stalls). Preserve the documented
        # to_thread ContextVar contract while running its callback inline.
        task_context = contextvars.copy_context()
        await asyncio.sleep(0)
        return task_context.run(function, *args, **kwargs)

    def record_failure(session_id, *_args, **_kwargs):
        seen.append((session_id, _session_owner.get()))
        return "T1"

    monkeypatch.setattr(news_chat_router, "classify", lambda _query: SimpleNamespace(kind="query"))
    monkeypatch.setattr(news_chat_router.asyncio, "to_thread", offline_to_thread)
    monkeypatch.setattr(news_chat_router.pipeline_holder, "get", lambda: (_ for _ in ()).throw(RuntimeError("offline fixture")))
    monkeypatch.setattr(news_chat_router.session_store, "record_failure", record_failure)

    async def run_routes():
        return await asyncio.gather(
            news_chat_router.chat(ChatRequest(query="current events?", session_id="session-A"), {"id": 101}),
            news_chat_router.chat(ChatRequest(query="current events?", session_id="session-B"), {"id": 202}),
            return_exceptions=True,
        )

    results = asyncio.run(run_routes())
    assert all(isinstance(result, Exception) for result in results)
    assert set(seen) == {("session-A", "101"), ("session-B", "202")}
    assert _session_owner.get() is None


def test_concurrent_news_rag_route_keeps_owner_through_pipeline_and_store(monkeypatch):
    """Drive the successful RAG branch with offline pipeline/store fixtures."""
    if "jwt" not in sys.modules and importlib.util.find_spec("jwt") is None:
        jwt_stub = types.ModuleType("jwt")
        jwt_stub.PyJWTError = type("PyJWTError", (Exception,), {})
        jwt_stub.ExpiredSignatureError = type("ExpiredSignatureError", (jwt_stub.PyJWTError,), {})
        jwt_stub.encode = lambda *_args, **_kwargs: "offline-token"
        jwt_stub.decode = lambda *_args, **_kwargs: {}
        sys.modules["jwt"] = jwt_stub
    from news_backend.routers import chat as news_chat_router
    from news_backend.schemas.chat import ChatRequest

    observed = []
    result = SimpleNamespace(
        ok=True,
        answer=SimpleNamespace(draft=object(), specialist_routing={}),
        evidence=SimpleNamespace(metrics=SimpleNamespace(to_dict=lambda: {})),
        resolved_query="fixture query",
        is_follow_up=False,
        failed_stage=None,
    )

    async def offline_to_thread(function, *args, **kwargs):
        task_context = contextvars.copy_context()
        await asyncio.sleep(0)
        return task_context.run(function, *args, **kwargs)

    def get_memory(session_id, **kwargs):
        # This second call is deliberately made indirectly by the fake RAG
        # runner without an owner argument, modeling a global-store helper.
        observed.append(("read", session_id, _session_owner.get(), kwargs.get("owner_id")))
        return {}

    def record_result(session_id, **kwargs):
        observed.append(("write", session_id, _session_owner.get(), kwargs.get("owner_id")))
        return "T1"

    def run_rag(_pipeline, _query, *, session_id, **_kwargs):
        news_chat_router.session_store.get_memory(session_id)
        return result

    monkeypatch.setattr(news_chat_router, "classify", lambda _query: SimpleNamespace(kind="query"))
    monkeypatch.setattr(news_chat_router.asyncio, "to_thread", offline_to_thread)
    monkeypatch.setattr(news_chat_router.pipeline_holder, "get", lambda: SimpleNamespace(reasoner=SimpleNamespace(config=SimpleNamespace(model="fixture"))))
    monkeypatch.setattr(news_chat_router, "run_rag_timed", run_rag)
    monkeypatch.setattr(news_chat_router, "_turn_span_attributes", lambda _result: {})
    monkeypatch.setattr(news_chat_router, "_linkify_citations", lambda *_args: ("fixture answer", []))
    monkeypatch.setattr(news_chat_router, "sanitize_answer", lambda answer: answer)
    monkeypatch.setattr(news_chat_router, "_degradations", lambda _result: [])
    monkeypatch.setattr(news_chat_router, "_india_relevance_out", lambda _result: None)
    monkeypatch.setattr(news_chat_router.session_store, "get_memory", get_memory)
    monkeypatch.setattr(news_chat_router.session_store, "record_result", record_result)

    async def run_routes():
        return await asyncio.gather(
            news_chat_router.chat(ChatRequest(query="current events?", session_id="rag-A"), {"id": 101}),
            news_chat_router.chat(ChatRequest(query="current events?", session_id="rag-B"), {"id": 202}),
        )

    responses = asyncio.run(run_routes())
    assert [response.session_id for response in responses] == ["rag-A", "rag-B"]
    assert {item[2] for item in observed} == {"101", "202"}
    assert all(item[3] in (None, "101", "202") for item in observed)
    assert _session_owner.get() is None


# --- owner-scoped "list my conversations" ---------------------------------

from datetime import datetime, timedelta, timezone as _tz

from news_backend.services import session_store as news_store

_T0 = datetime(2026, 10, 1, 12, 0, tzinfo=_tz.utc)


class _ListPool:
    """In-memory stand-in for the aggregate query: applies the owner filter,
    ordering and limit that the SQL promises, from (owner, sid, questions)."""

    def __init__(self, data):
        self.data = data
        self.executed = []
        pool = self
        class Cur:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def execute(s, sql, params):
                pool.executed.append((" ".join(sql.split()), params))
                owner, limit = params
                rows = []
                for o, sid, qs, t in pool.data:
                    if o != owner or not qs:  # exact match; NULL never equals
                        continue
                    last = t + timedelta(minutes=len(qs))
                    rows.append({"session_id": sid, "created_at": t, "updated_at": last,
                                 "turn_count": len(qs), "title": qs[0][:120],
                                 "last_question": qs[-1][:200]})
                rows.sort(key=lambda r: (-r["updated_at"].timestamp(), r["session_id"]))
                s.rows = rows[:limit]
            def fetchall(s): return s.rows
        conn = MagicMock()
        conn.cursor = MagicMock(return_value=Cur())
        self.pool = MagicMock()
        self.pool.getconn.return_value = conn


_LIST_DATA = [
    ("A", "a-old", ["q1"], _T0),
    ("A", "a-new", ["first", "second"], _T0 + timedelta(hours=1)),
    ("B", "b-1", ["bq"], _T0),
    (None, "legacy", ["lq"], _T0),
    ("A", "a-empty", [], _T0),
]


@pytest.fixture(params=["news", "social"])
def list_store(request, monkeypatch):
    mod = news_store if request.param == "news" else social_store
    fake = _ListPool(_LIST_DATA)
    monkeypatch.setattr(mod, "_get_pool", lambda: fake.pool)
    store = mod.SessionStore()
    return store, fake


def test_list_sessions_owner_scoping_and_order(list_store):
    store, fake = list_store
    a = store.list_sessions("A", 50)
    assert [r["session_id"] for r in a] == ["a-new", "a-old"]
    assert a[0]["turn_count"] == 2 and a[0]["title"] == "first" and a[0]["last_question"] == "second"
    assert [r["session_id"] for r in store.list_sessions("B", 50)] == ["b-1"]
    assert store.list_sessions("C", 50) == []  # user without sessions
    sql = fake.executed[0][0]
    assert "s.owner_id = %s" in sql and "IS NULL" not in sql and "ORDER BY MAX(t.created_at) DESC" in sql


def test_list_sessions_excludes_null_owner_and_blank_owner(list_store):
    store, fake = list_store
    assert store.list_sessions(None, 50) == []
    assert store.list_sessions("", 50) == []
    assert not fake.executed
    assert "legacy" not in [r["session_id"] for r in store.list_sessions("A", 50)]


@pytest.mark.parametrize("given,expected", [(0, 1), (-1, 1), (9999, 200), (50, 50)])
def test_list_sessions_limit_clamped(list_store, given, expected):
    store, fake = list_store
    store.list_sessions("A", given)
    assert fake.executed[-1][1] == ("A", expected)


def _load_social_api():
    return pytest.importorskip("social_media_service.api")


def _inline_to_thread(monkeypatch, module):
    async def run(function, *args, **kwargs):
        return function(*args, **kwargs)
    monkeypatch.setattr(module.asyncio, "to_thread", run)


def test_news_list_route_scopes_to_caller_and_serialises(monkeypatch):
    from news_backend.routers import chat as router_mod
    _inline_to_thread(monkeypatch, router_mod)
    seen = []
    naive = datetime(2026, 10, 1, 12, 0)

    def fake_list(owner, limit):
        seen.append((owner, limit))
        return [{"session_id": "s", "title": "t", "turn_count": 2, "created_at": naive,
                 "updated_at": _T0, "last_question": "lq"}]

    monkeypatch.setattr(router_mod.session_store, "list_sessions", fake_list)
    out = asyncio.run(router_mod.list_sessions(limit=9999, user={"id": 7}))
    assert seen == [("7", 200)]
    row = out["sessions"][0]
    assert row["created_at"].endswith("+00:00") and row["updated_at"].endswith("+00:00")
    assert set(row) == {"session_id", "title", "turn_count", "created_at", "updated_at", "last_question"}
    seen.clear()
    asyncio.run(router_mod.list_sessions(limit=0, user={"id": 7}))
    assert seen == [("7", 1)]


def test_social_list_route_scopes_to_caller_and_empty(monkeypatch):
    api = _load_social_api()
    _inline_to_thread(monkeypatch, api)
    seen = []
    monkeypatch.setattr(api.session_store, "list_sessions", lambda o, l: seen.append((o, l)) or [])
    caller = SimpleNamespace(user_id="9")
    assert asyncio.run(api.list_sessions(limit=50, caller=caller)) == {"sessions": []}
    assert seen == [("9", 50)]


def test_list_routes_dispatch_to_owning_apps():
    import unified_api as u
    assert u._pick_child("/api/sessions") is u._news_app
    assert u._pick_child("/api/social/sessions") is u._social_app
    assert u._pick_child("/api/sessions/abc/history") is u._news_app
