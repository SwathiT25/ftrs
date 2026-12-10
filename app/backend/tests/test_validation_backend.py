"""Offline tests for validation_backend: schemas, the step-gating store logic, and the routes.

No database: ``store.connection`` is replaced by a fake that records SQL, and the routes run
against ``store`` functions that are monkeypatched.
"""

from __future__ import annotations

import contextlib
import pathlib

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from auth.deps import require_admin, require_user
from validation_backend import main as vmain
from validation_backend import store
from validation_backend.schemas import MineIn, ValidationStepIn, ValidationSubmitIn

URL = "https://example.com/a"


def step(**kw):
    return ValidationStepIn(article_url=URL, **kw)


# --- schemas -----------------------------------------------------------------------------------


def test_relevance_step_needs_an_answer():
    with pytest.raises(ValidationError):
        step(step="relevance")
    assert step(step="relevance", relevance="relevant").relevance == "relevant"


def test_location_wrong_needs_a_correction():
    with pytest.raises(ValidationError):
        step(step="location", location_ok=False)
    ok = step(step="location", location_ok=False, location_corrected={"place": "Delhi", "country": "India"})
    assert ok.location_corrected.place == "Delhi"
    assert step(step="location", location_ok=True).location_corrected is None


def test_location_correction_rejects_out_of_range_coordinates():
    with pytest.raises(ValidationError):
        step(step="location", location_ok=False, location_corrected={"lat": 120})


def test_taxonomy_wrong_needs_a_valid_code():
    with pytest.raises(ValidationError):
        step(step="taxonomy", taxonomy_is_correct=False)
    with pytest.raises(ValidationError):
        step(step="taxonomy", taxonomy_is_correct=False, taxonomy_suggested="not a code")
    for code in ("D00", "D03", "D03.T02", "D03.T02.C01"):
        assert step(step="taxonomy", taxonomy_is_correct=False, taxonomy_suggested=code).taxonomy_suggested == code


def test_severity_needs_expected_colour_and_cleans_metrics():
    with pytest.raises(ValidationError):
        step(step="severity")
    s = step(
        step="severity",
        expected_colour="red",
        metrics_edited={"cas_kill": 3, "actor1code": " IND ", "junk": "dropped", "tone_mean": ""},
    )
    assert s.metrics_edited["cas_kill"] == 3
    assert s.metrics_edited["actor1code"] == "IND"
    assert s.metrics_edited["tone_mean"] is None
    assert "junk" not in s.metrics_edited


def test_metric_numbers_must_be_numbers():
    with pytest.raises(ValidationError):
        step(step="severity", expected_colour="red", metrics_edited={"cas_kill": "many"})


def test_unknown_fields_and_steps_are_rejected():
    with pytest.raises(ValidationError):
        step(step="relevance", relevance="relevant", user_id=5)
    with pytest.raises(ValidationError):
        step(step="bogus", relevance="relevant")


def test_mine_trims_and_caps():
    assert MineIn(urls=[" a ", "", "b"]).urls == ["a", "b"]
    with pytest.raises(ValidationError):
        MineIn(urls=["x"] * 501)


# --- store -------------------------------------------------------------------------------------


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.row = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.conn.statements.append((" ".join(sql.split()), params))
        if sql.lstrip().upper().startswith("SELECT RELEVANCE"):
            self.row = self.conn.existing
        else:
            self.row = {"article_url": URL, "completed_step": 1}

    def fetchone(self):
        return self.row


class FakeConn:
    def __init__(self, existing=None):
        self.existing = existing
        self.statements = []

    def cursor(self, cursor_factory=None):
        return FakeCursor(self)


@pytest.fixture
def fake_db(monkeypatch):
    holder = {}

    def install(existing=None):
        holder["conn"] = FakeConn(existing)

        @contextlib.contextmanager
        def connection():
            yield holder["conn"]

        monkeypatch.setattr(store, "connection", connection)
        return holder["conn"]

    return install


def payload(**kw):
    return {"article_url": URL, "user_id": 1, **kw}


def test_first_step_inserts_the_row(fake_db):
    conn = fake_db(existing=None)
    store.upsert_step(7, "Ann", payload(step="relevance", relevance="relevant"))
    sql, params = conn.statements[-1]
    assert sql.startswith("INSERT INTO article_validation")
    assert 7 in params and "Ann" in params and "relevant" in params


def test_later_step_updates_only_its_own_columns(fake_db):
    conn = fake_db(existing={"relevance": "relevant"})
    store.upsert_step(7, "Ann", payload(step="location", location_ok=True))
    sql, params = conn.statements[-1]
    assert sql.startswith("UPDATE article_validation SET location_ok = %s, location_corrected = %s,")
    set_clause = sql.split(" WHERE ")[0]
    assert "taxonomy" not in set_clause and "relevance" not in set_clause and "metrics" not in set_clause
    assert params[-2:] == (URL, 7)


def test_later_step_without_relevance_is_locked(fake_db):
    fake_db(existing=None)
    with pytest.raises(store.StepLocked) as e:
        store.upsert_step(7, "Ann", payload(step="taxonomy", taxonomy_is_correct=True))
    assert e.value.code == "relevance_first"


def test_not_relevant_locks_later_steps(fake_db):
    fake_db(existing={"relevance": "not_relevant"})
    with pytest.raises(store.StepLocked) as e:
        store.upsert_step(7, "Ann", payload(step="severity", expected_colour="red"))
    assert e.value.code == "not_relevant"


def test_correct_taxonomy_clears_a_stale_suggestion():
    cols = store.step_columns({"step": "taxonomy", "taxonomy_is_correct": True, "taxonomy_suggested": "D01"})
    assert cols == {"taxonomy_is_correct": True, "taxonomy_suggested": ""}


def test_correct_location_clears_a_stale_correction():
    cols = store.step_columns({"step": "location", "location_ok": True, "location_corrected": {"place": "x"}})
    assert cols["location_corrected"] is None


def test_relevant_answer_never_keeps_a_stale_reason():
    cols = store.step_columns({"step": "relevance", "relevance": "relevant", "relevance_reason": "Other"})
    assert cols == {"relevance": "relevant", "relevance_reason": ""}
    cols = store.step_columns({"step": "relevance", "relevance": "not_relevant", "relevance_reason": "Other"})
    assert cols["relevance_reason"] == "Other"


def test_all_sql_is_parameterised():
    src = pathlib.Path(store.__file__).read_text(encoding="utf-8")
    assert "% (" not in src and ".format(" not in src


# --- routes ------------------------------------------------------------------------------------


USER = {"id": 5, "username": "ann", "full_name": "Ann A", "role": "user"}
ADMIN = {"id": 1, "username": "root", "role": "admin"}


@pytest.fixture
def client(monkeypatch):
    calls = {}

    def upsert(uid, name, data):
        calls["upsert"] = (uid, name, data)
        return {"article_url": data["article_url"], "completed_step": 1}

    monkeypatch.setattr(store, "upsert_step", upsert)
    monkeypatch.setattr(store, "get_mine", lambda url, uid: calls.setdefault("get", (url, uid)) and None)
    monkeypatch.setattr(store, "mine_summary", lambda urls, uid: {u: {"relevance": "relevant", "completed_step": 5} for u in urls})
    monkeypatch.setattr(store, "list_all", lambda limit, offset, url: [{"article_url": "u", "limit": limit}])
    vmain.app.dependency_overrides[require_user] = lambda: USER
    c = TestClient(vmain.app)
    c.calls = calls
    yield c
    vmain.app.dependency_overrides.clear()


def test_identity_comes_from_the_token_not_the_body(client):
    r = client.put("/api/validation/article", json={"article_url": URL, "step": "relevance", "relevance": "relevant"})
    assert r.status_code == 200
    uid, name, data = client.calls["upsert"]
    assert (uid, name) == (5, "Ann A")
    r = client.put("/api/validation/article", json={"article_url": URL, "step": "relevance", "relevance": "relevant", "user_id": 1})
    assert r.status_code == 422 and r.json()["error"] == "validation_error"


def test_locked_step_is_409(client, monkeypatch):
    def locked(*a):
        raise store.StepLocked("not_relevant", "nope")

    monkeypatch.setattr(store, "upsert_step", locked)
    r = client.put("/api/validation/article", json={"article_url": URL, "step": "review"})
    assert r.status_code == 409 and r.json()["error"] == "not_relevant"


def test_store_failure_is_503(client, monkeypatch):
    def boom(*a):
        raise RuntimeError("db down")

    monkeypatch.setattr(store, "upsert_step", boom)
    r = client.put("/api/validation/article", json={"article_url": URL, "step": "relevance", "relevance": "relevant"})
    assert r.status_code == 503 and r.json()["error"] == "service_unavailable"


def test_get_article_returns_null_when_unseen(client):
    r = client.get("/api/validation/article", params={"url": URL})
    assert r.status_code == 200 and r.json() == {"validation": None}


def test_mine_reports_the_callers_rows(client):
    r = client.post("/api/validation/mine", json={"urls": [URL]})
    assert r.json() == {"validated": {URL: {"relevance": "relevant", "completed_step": 5}}}


def test_all_is_admin_only(client):
    # `require_admin` re-reads the account; with only require_user overridden it must not pass.
    r = client.get("/api/validation/all")
    assert r.status_code in (401, 403, 503)
    vmain.app.dependency_overrides[require_admin] = lambda: ADMIN
    r = client.get("/api/validation/all", params={"limit": 10})
    assert r.status_code == 200 and r.json()["validations"][0]["limit"] == 10


def test_migration_is_idempotent_by_construction():
    sql = (pathlib.Path(store.__file__).parent / "migrations" / "article_validation.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS article_validation" in sql
    assert "UNIQUE (article_url, user_id)" in sql
    assert sql.count("CREATE INDEX") == sql.count("CREATE INDEX IF NOT EXISTS")


def test_unified_api_routes_the_prefix_to_this_app():
    import unified_api

    assert unified_api._pick_child("/api/validation/article") is unified_api._validation_app
    assert unified_api._pick_child("/api/validation") is unified_api._validation_app
    assert unified_api._pick_child("/api/validationx") is not unified_api._validation_app


# --- submit (the drawer's single final save) -------------------------------------------------


def full(**kw):
    base = dict(
        article_url=URL, relevance="relevant", location_ok=True, taxonomy_is_correct=True,
        expected_colour="red", expected_event_colour="yellow", metrics_edited={"cas_kill": 1},
    )
    base.update(kw)
    return base


def test_submit_needs_every_step_for_a_relevant_article():
    assert ValidationSubmitIn(**full()).relevance == "relevant"
    for missing in ("location_ok", "taxonomy_is_correct", "expected_colour", "expected_event_colour"):
        with pytest.raises(ValidationError):
            ValidationSubmitIn(**full(**{missing: None}))
    with pytest.raises(ValidationError):
        ValidationSubmitIn(**full(relevance=None))


def test_submit_wrong_answers_need_their_corrections():
    with pytest.raises(ValidationError):
        ValidationSubmitIn(**full(location_ok=False))
    with pytest.raises(ValidationError):
        ValidationSubmitIn(**full(taxonomy_is_correct=False))
    ok = ValidationSubmitIn(**full(location_ok=False, location_corrected={"place": "X"}, taxonomy_is_correct=False, taxonomy_suggested="D02"))
    assert ok.taxonomy_suggested == "D02"


def test_submit_not_relevant_needs_only_relevance():
    s = ValidationSubmitIn(article_url=URL, relevance="not_relevant", relevance_reason="Off topic")
    assert s.location_ok is None and s.expected_colour is None


def test_submit_rejects_a_step_field():
    with pytest.raises(ValidationError):
        ValidationSubmitIn(**full(step="relevance"))


def test_submit_is_one_upsert_statement(fake_db):
    conn = fake_db(existing=None)
    data = ValidationSubmitIn(**full(location_ok=False, location_corrected={"place": "Delhi"})).model_dump(mode="json")
    store.submit_all(7, "Ann", data)
    assert len(conn.statements) == 1          # one INSERT .. ON CONFLICT: all answers stored, or none
    sql, params = conn.statements[-1]
    assert sql.startswith("INSERT INTO article_validation") and "ON CONFLICT (article_url, user_id) DO UPDATE SET" in sql
    assert "completed_step = EXCLUDED.completed_step" in sql and "updated_at = now()" in sql
    assert 5 in params and "red" in params and 7 in params


def test_submit_update_keeps_first_seen_context(fake_db):
    conn = fake_db(existing=None)
    store.submit_all(7, "Ann", ValidationSubmitIn(**full()).model_dump(mode="json"))
    update_part = conn.statements[-1][0].split("DO UPDATE SET")[1].split("RETURNING")[0]
    for kept in ("globaleventid", "category_id_at_review", "hybrid_w_at_review", "hybrid_band_at_review", "user_id", "article_url"):
        assert kept not in update_part


def test_submit_not_relevant_clears_skipped_steps(fake_db):
    conn = fake_db(existing=None)
    store.submit_all(7, "Ann", ValidationSubmitIn(article_url=URL, relevance="not_relevant").model_dump(mode="json"))
    sql, params = conn.statements[-1]
    # every skipped step's column is written (to its empty value), so stale answers cannot survive
    for col in ("location_ok", "taxonomy_suggested", "metrics_edited", "expected_colour", "preview_band"):
        assert f"{col} = EXCLUDED.{col}" in sql
    assert "red" not in params


def test_submit_route_uses_the_token_identity(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(store, "submit_all", lambda uid, name, data: seen.update(uid=uid, name=name, data=data) or {"article_url": URL, "completed_step": 5})
    r = client.post("/api/validation/submit", json=full())
    assert r.status_code == 200 and r.json()["validation"]["completed_step"] == 5
    assert (seen["uid"], seen["name"]) == (5, "Ann A")
    r = client.post("/api/validation/submit", json=full(user_id=1))
    assert r.status_code == 422
    r = client.post("/api/validation/submit", json=full(expected_colour=None))
    assert r.status_code == 422 and r.json()["error"] == "validation_error"


def test_submit_route_store_failure_is_503(client, monkeypatch):
    def boom(*a):
        raise RuntimeError("db down")

    monkeypatch.setattr(store, "submit_all", boom)
    r = client.post("/api/validation/submit", json=full())
    assert r.status_code == 503 and r.json()["error"] == "service_unavailable"


def test_submit_stores_both_expected_colours_and_the_grid_colour(fake_db):
    conn = fake_db(existing=None)
    body = ValidationSubmitIn(**full(grid_band_at_review="green", expected_colour="red", expected_event_colour="yellow")).model_dump(mode="json")
    store.submit_all(7, "Ann", body)
    sql, params = conn.statements[-1]
    assert "expected_event_colour = EXCLUDED.expected_event_colour" in sql
    assert "grid_band_at_review" in sql.split("VALUES")[0]
    assert "grid_band_at_review = EXCLUDED" not in sql          # first-seen context is not overwritten
    assert "red" in params and "yellow" in params and "green" in params


def test_colours_and_grid_band_are_closed_sets():
    for bad in ({"expected_event_colour": "amber"}, {"expected_colour": "orange"}, {"grid_band_at_review": "purple"}):
        with pytest.raises(ValidationError):
            ValidationSubmitIn(**full(**bad))


def test_not_relevant_clears_the_event_colour_too(fake_db):
    conn = fake_db(existing=None)
    store.submit_all(7, "Ann", ValidationSubmitIn(article_url=URL, relevance="not_relevant").model_dump(mode="json"))
    assert "expected_event_colour = EXCLUDED.expected_event_colour" in conn.statements[-1][0]


def test_migration_adds_the_new_columns_idempotently():
    sql = (pathlib.Path(store.__file__).parent / "migrations" / "article_validation.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS expected_event_colour" in sql
    assert "ADD COLUMN IF NOT EXISTS grid_band_at_review" in sql
    assert "article_validation_event_colour_chk" in sql and "article_validation_grid_band_chk" in sql


# --- article text (the drawer's reader panel) ---------------------------------------------------------------------


def test_url_variants_cover_scheme_www_slash_and_fragment():
    from validation_backend import article_text as at

    v = at.url_variants("https://www.site.com/news/1/#top")
    assert v[0] == "https://www.site.com/news/1/#top"          # as given, first
    for want in ("https://www.site.com/news/1/", "https://site.com/news/1", "http://site.com/news/1",
                 "http://www.site.com/news/1/", "https://site.com/news/1/"):
        assert want in v
    assert len(v) == len(set(v)) and len(v) <= 24
    assert at.url_variants("   ") == []
    assert at.url_variants("not a url") == ["not a url"]


def _fake_conn(rows_by_table):
    """A connection whose cursor answers each scrape table's SELECT with its rows."""
    class Cur:
        def __init__(self):
            self.rows = []

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=None):
            self.rows = []
            for table, rows in rows_by_table.items():
                if f"FROM {table} " in sql:
                    self.rows = [dict(r) for r in rows]

        def fetchall(self):
            return self.rows

    class Conn:
        def cursor(self, **kw):
            return Cur()

    @contextlib.contextmanager
    def connection():
        yield Conn()

    return connection


def test_article_text_prefers_the_row_with_text_and_never_selects_raw_html(monkeypatch):
    from validation_backend import article_text as at

    seen = []
    base = _fake_conn({"raw.scraped_articles": [{"sourceurl": "https://a.org/x", "article_title": " T ", "article_content": "Body text.",
                                                  "scraped_at": None, "author": None, "published": None, "language": None, "outlet": None}]})

    @contextlib.contextmanager
    def spy():
        with base() as conn:
            real = conn.cursor

            def cursor(**kw):
                c = real(**kw)
                orig = c.execute
                c.execute = lambda sql, params=None: (seen.append(sql), orig(sql, params))[1]
                return c
            conn.cursor = cursor
            yield conn

    monkeypatch.setattr(store, "connection", spy)
    out = at.get_article_text("https://a.org/x")
    assert out["found"] and out["source"] == "gdelt" and out["title"] == "T" and out["text"] == "Body text."
    assert not any("raw_html" in s for s in seen)


def test_article_text_trusted_wins_and_empty_text_is_reported_as_found_without_text(monkeypatch):
    from validation_backend import article_text as at

    trusted = {"sourceurl": "https://t.org/a", "article_title": "Trusted", "article_content": "Full story", "scraped_at": None,
               "author": "A. Writer", "published": None, "language": "en", "outlet": "t.org"}
    monkeypatch.setattr(store, "connection", _fake_conn({"raw.scraped_articles_trusted": [trusted]}))
    assert at.get_article_text("https://t.org/a")["source"] == "trusted"

    empty = dict(trusted, article_content="   ")
    monkeypatch.setattr(store, "connection", _fake_conn({"raw.scraped_articles_trusted": [empty]}))
    out = at.get_article_text("https://t.org/a")
    assert out["found"] is True and out["text"] == ""

    monkeypatch.setattr(store, "connection", _fake_conn({}))
    assert at.get_article_text("https://nowhere.org/z")["found"] is False


def test_article_text_is_capped(monkeypatch):
    from validation_backend import article_text as at

    big = {"sourceurl": "https://a.org/x", "article_title": None, "article_content": "x" * (at.MAX_TEXT_CHARS + 50), "scraped_at": None,
           "author": None, "published": None, "language": None, "outlet": None}
    monkeypatch.setattr(store, "connection", _fake_conn({"raw.scraped_articles": [big]}))
    out = at.get_article_text("https://a.org/x")
    assert out["truncated"] is True and out["chars"] == at.MAX_TEXT_CHARS


def test_article_text_route_needs_a_url_and_reports_not_found(client, monkeypatch):
    from validation_backend import article_text as at

    monkeypatch.setattr(at, "get_article_text", lambda url: {"found": False, "tried": 3})
    assert client.get("/api/validation/article-text").status_code == 422
    r = client.get("/api/validation/article-text", params={"url": "https://a.org/x"})
    assert r.status_code == 200 and r.json() == {"found": False, "tried": 3}

    def boom(url):
        raise RuntimeError("db down")
    monkeypatch.setattr(at, "get_article_text", boom)
    assert client.get("/api/validation/article-text", params={"url": "https://a.org/x"}).status_code == 503
