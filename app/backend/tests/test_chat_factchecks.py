"""Pure-logic tests for the chat fact-check store (no database)."""
import pytest

from chat_factchecks import store


def test_answer_key_ignores_markdown_spacing_and_case():
    a = store.answer_key("What's popping on YouTube?", "A **court** ruled [N-016](http://x.y/z)\n\nthat it did.")
    b = store.answer_key("whats popping on youtube", "a court ruled N-016 that it did")
    assert a == b and len(a) == 40
    assert store.answer_key("q", "one answer") != store.answer_key("q", "another answer")


def _card(**over):
    base = {"key": "k", "claims": [{"id": 0, "text": "t", "cites": []}], "by": "model", "results": {"0": {"index": 0}}, "stats": {"claims": 1}, "summary": "s", "summaryBy": "model", "createdAt": "x"}
    base.update(over)
    return base


def test_validate_card_accepts_the_card_shape_and_drops_unknown_keys():
    out = store.validate_card(_card(extra="ignored"))
    assert "extra" not in out and out["summary"] == "s"


@pytest.mark.parametrize("bad", [
    "not a dict", _card(claims="x"), _card(claims=[1]), _card(claims=[{}] * 9), _card(results=[]), _card(summary=5), _card(stats=[]),
    _card(summary="x" * (store.MAX_BYTES + 10)),
])
def test_validate_card_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        store.validate_card(bad)


def test_delete_session_never_raises_when_storage_is_unavailable(monkeypatch):
    monkeypatch.setattr(store, "_run", lambda fn: (_ for _ in ()).throw(store.FactCheckStorageUnavailable("down")))
    assert store.delete_session(1, "abc") == 0


class _Cur:
    def __init__(self, log, fail):
        self.log, self.fail = log, fail

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, *a):
        if self.fail:
            raise RuntimeError("db down")
        self.log.append(sql)


class _Conn:
    def __init__(self, fail=False):
        self.log, self.fail, self.commits = [], fail, 0

    def cursor(self, *a, **k):
        return _Cur(self.log, self.fail)

    def commit(self):
        self.commits += 1


def test_schema_is_created_once_on_first_use(monkeypatch):
    monkeypatch.setattr(store, "_schema_ready", False)
    conn = _Conn()
    store._ensure_schema(conn)
    store._ensure_schema(conn)
    assert len(conn.log) == 1 and "CREATE TABLE IF NOT EXISTS chat_factchecks" in conn.log[0]


def test_failed_schema_creation_is_retried(monkeypatch):
    monkeypatch.setattr(store, "_schema_ready", False)
    with pytest.raises(RuntimeError):
        store._ensure_schema(_Conn(fail=True))
    ok = _Conn()
    store._ensure_schema(ok)
    assert len(ok.log) == 1


def test_no_database_is_storage_unavailable_not_a_raw_error(monkeypatch):
    # Getting the pool/connection fails (missing config, DB down, pool exhausted): save/lookup must map it to
    # FactCheckStorageUnavailable (-> 503) and delete_session must swallow it, or deleting a chat answers 500.
    from auth import session_store as ss

    def boom(*_a, **_k):
        raise RuntimeError("no database configured")

    monkeypatch.setattr(ss, "_get_pool", boom)
    with pytest.raises(store.FactCheckStorageUnavailable):
        store.lookup(1, "s", [("q", "a")])
    assert store.delete_session(1, "s") == 0
