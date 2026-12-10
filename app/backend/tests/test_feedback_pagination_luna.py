"""Offline tests for bounded feedback admin filtering/pagination."""

from feedback_backend import store
from feedback_backend.schemas import FeedbackIn
from pydantic import ValidationError
from pathlib import Path


class Cursor:
    def __init__(self):
        self.query = ""
        self.params = ()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params):
        self.query, self.params = query, params

    def fetchall(self):
        return []


class Connection:
    def __init__(self):
        self.last_cursor = Cursor()

    def cursor(self, **_kwargs):
        return self.last_cursor


class Pool:
    def __init__(self):
        self.connection = Connection()

    def getconn(self):
        return self.connection

    def putconn(self, _connection):
        pass


def test_feedback_search_is_parameterized_and_limit_offset_are_bounded(monkeypatch):
    pool = Pool()
    monkeypatch.setattr(store, "ensure_feedback_schema", lambda: None)
    monkeypatch.setattr(store, "ensure_customer_schema", lambda: None)
    monkeypatch.setattr(store, "_get_pool", lambda: pool)

    assert store.list_recent(limit=25, offset=50, search="analyst") == []
    query = pool.connection.last_cursor.query
    params = pool.connection.last_cursor.params
    assert "ILIKE" in query
    assert params == ("analyst", "%analyst%", "%analyst%", "%analyst%", "%analyst%", "%analyst%", 25, 50)

    store.list_recent(limit=9999, offset=-20, search="")
    assert pool.connection.last_cursor.params[-2:] == (store.MAX_LIST_LIMIT, 0)


def test_page_options_match_the_offline_authored_constraint_migration():
    pages = [
        "Instability Analysis", "News Media", "Social Media", "Social Monitoring",
        "ADS-B Data", "Satellite Imagery", "Report Generator", "Chat",
    ]
    migration = (Path(__file__).resolve().parents[1] / "feedback_backend" / "migrations" / "002_feedback_page_options.sql").read_text()
    for page in pages:
        assert FeedbackIn(page=page).page == page
        assert f"'{page}'" in migration
    assert "not called from startup" in migration
    assert "has not been applied" in migration


def test_screenshot_accepts_matching_png_and_rejects_active_or_mismatched_content():
    png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aW1sAAAAASUVORK5CYII="
    assert FeedbackIn(screenshot=png).screenshot == png
    for unsafe in (
        "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=",
        "javascript:alert(1)",
        "data:image/png;base64,PHN2Zz48L3N2Zz4=",
        "data:image/jpeg;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB",
        "data:image/png;base64,not_base64!",
    ):
        try:
            FeedbackIn(screenshot=unsafe)
        except ValidationError:
            pass
        else:
            raise AssertionError("unsafe screenshot was accepted")
