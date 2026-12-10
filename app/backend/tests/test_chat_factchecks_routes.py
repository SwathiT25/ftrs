"""The chat fact-check routes, with the store replaced by an in-memory fake (no database)."""
import pytest
from fastapi.testclient import TestClient

from auth.deps import require_user
from chat_factchecks import store
from unified_chat.router import app

CARD = {"key": "k", "claims": [{"id": 0, "text": "t", "cites": []}], "by": "model", "results": {"0": {"index": 0}}, "stats": {"claims": 1}, "summary": "s", "summaryBy": "model", "createdAt": "x"}


@pytest.fixture()
def client(monkeypatch):
    rows = {}
    def fake_run(fn):
        raise AssertionError("the database must not be used in this test")
    monkeypatch.setattr(store, "_run", fake_run)
    monkeypatch.setattr(store, "save", lambda owner, sid, q, t, card: rows.__setitem__((owner, sid, store.answer_key(q, t)), store.validate_card(card)) or store.answer_key(q, t))
    monkeypatch.setattr(store, "lookup", lambda owner, sid, items: [rows.get((owner, sid, store.answer_key(q, t))) for q, t in items])
    app.dependency_overrides[require_user] = lambda: {"id": 7}
    yield TestClient(app), rows
    app.dependency_overrides.clear()


def test_save_then_lookup_roundtrip_is_per_owner_and_session(client):
    c, rows = client
    assert c.put("/api/unified-chat/factchecks", json={"session_id": "s1", "question": "Q?", "text": "An **answer**", "card": CARD}).json()["saved"] is True
    got = c.post("/api/unified-chat/factchecks/lookup", json={"session_id": "s1", "items": [{"question": "q", "text": "an answer"}, {"question": "q", "text": "other"}]}).json()
    assert got["results"][0]["summary"] == "s" and got["results"][1] is None
    other = c.post("/api/unified-chat/factchecks/lookup", json={"session_id": "s2", "items": [{"question": "q", "text": "an answer"}]}).json()
    assert other["results"] == [None]


def test_bad_requests_are_rejected(client):
    c, _ = client
    assert c.put("/api/unified-chat/factchecks", json={"session_id": "", "card": CARD}).status_code == 422
    assert c.put("/api/unified-chat/factchecks", json={"session_id": "s1", "question": "q", "text": "a", "card": {"claims": "x"}}).status_code == 422
    assert c.post("/api/unified-chat/factchecks/lookup", json={"session_id": "s1", "items": "nope"}).status_code == 422


def test_storage_down_answers_503(client, monkeypatch):
    c, _ = client
    def boom(*a, **k):
        raise store.FactCheckStorageUnavailable("no table")
    monkeypatch.setattr(store, "save", boom); monkeypatch.setattr(store, "lookup", boom)
    assert c.put("/api/unified-chat/factchecks", json={"session_id": "s1", "question": "q", "text": "a", "card": CARD}).status_code == 503
    assert c.post("/api/unified-chat/factchecks/lookup", json={"session_id": "s1", "items": []}).status_code == 503
