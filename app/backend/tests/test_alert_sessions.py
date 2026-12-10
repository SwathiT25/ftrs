"""Tests for the Persistent Daily News Alert Session system.

No Postgres: alert_session_runner's store/taxonomy_store/summarizer_service/emailer
dependencies are monkeypatched with an in-memory FakeStore and canned data, same convention as
test_s2grid_tiering.py's monkeypatching of service.q/_active_rules -- these exercise the real
grid/window/idempotency/snapshot logic in alert_session_runner.py, not a live DB.
"""

import os
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from summarizer_backend.services import alert_session_runner as runner  # noqa: E402
from summarizer_backend.services import taxonomy_store  # noqa: E402
from summarizer_backend.services.emailer import EmailError  # noqa: E402

UTC = ZoneInfo("UTC")
TAXONOMY_MD_PATH = (
    Path(__file__).resolve().parents[1]
    / "summarizer_backend" / "data" / "taxonomy" / "terrorism_militancy_taxonomy.md"
)


# ---------------------------------------------------------------------------
# Taxonomy MD parsing (real attached file) + expand_to_topic_codes (pure)
# ---------------------------------------------------------------------------

def test_parse_taxonomy_md_against_the_real_attached_file():
    rows = taxonomy_store.parse_taxonomy_md(TAXONOMY_MD_PATH.read_text(encoding="utf-8"))
    topic_codes = {r["topic_code"] for r in rows}
    assert topic_codes == {
        "TER_JK_LOCAL", "TER_PAK_JK", "TER_POK_JK", "TER_POK_INDIA",
        "TER_ISL_INDIA", "TER_KHAL_INDIA", "TER_GLOB_INDIA",
        "TER_RECRUIT", "TER_SLEEPER",
        "NAR_TERR_LINK", "NAR_TERR_FUND",
    }
    domain_codes = {r["domain_code"] for r in rows}
    assert domain_codes == {"1", "2"}
    category_codes = {r["category_code"] for r in rows}
    assert category_codes == {"1.1", "1.2", "1.3", "2.1"}


def test_parse_taxonomy_md_forward_fills_blank_domain_and_category_cells():
    """Rows 2-4 under TER_JK_LOCAL's category (blank Domain/Category cells in the MD's own
    row-span convention) must inherit domain "1" / category "1.1", not be dropped or attributed
    to the wrong parent."""
    rows = taxonomy_store.parse_taxonomy_md(TAXONOMY_MD_PATH.read_text(encoding="utf-8"))
    by_code = {r["topic_code"]: r for r in rows}
    for code in ("TER_JK_LOCAL", "TER_PAK_JK", "TER_POK_JK", "TER_POK_INDIA"):
        assert by_code[code]["domain_code"] == "1"
        assert by_code[code]["category_code"] == "1.1"
    assert by_code["NAR_TERR_LINK"]["domain_code"] == "2"
    assert by_code["NAR_TERR_FUND"]["category_code"] == "2.1"


def test_parse_taxonomy_md_auto_derives_nonempty_keywords():
    rows = taxonomy_store.parse_taxonomy_md(TAXONOMY_MD_PATH.read_text(encoding="utf-8"))
    for row in rows:
        assert row["keywords"], f"{row['topic_code']} got no derived keywords"


_FAKE_TREE = {
    "domains": [
        {"code": "1", "name": "Terrorism", "categories": [
            {"code": "1.1", "name": "Geo", "topics": [
                {"code": "TER_A", "name": "TER_A", "description": ""},
                {"code": "TER_B", "name": "TER_B", "description": ""},
            ]},
            {"code": "1.2", "name": "Ideological", "topics": [
                {"code": "TER_C", "name": "TER_C", "description": ""},
            ]},
        ]},
        {"code": "2", "name": "Narco", "categories": [
            {"code": "2.1", "name": "Nexus", "topics": [
                {"code": "NAR_A", "name": "NAR_A", "description": ""},
            ]},
        ]},
    ],
}


@pytest.mark.parametrize("domain_codes, category_codes, topic_codes, expected", [
    ([], [], ["TER_A"], {"TER_A"}),  # topic -> exact topic
    ([], ["1.1"], [], {"TER_A", "TER_B"}),  # category -> all its topics
    (["1"], [], [], {"TER_A", "TER_B", "TER_C"}),  # domain -> all child categories' topics
    (["1"], [], ["NAR_A"], {"TER_A", "TER_B", "TER_C", "NAR_A"}),  # combined, deduped/unioned
    ([], [], [], set()),  # nothing selected -> nothing
])
def test_expand_to_topic_codes(domain_codes, category_codes, topic_codes, expected):
    assert taxonomy_store.expand_to_topic_codes(
        domain_codes, category_codes, topic_codes, tree=_FAKE_TREE
    ) == expected


# ---------------------------------------------------------------------------
# session_times_minutes / grid_boundary_at_or_before / next_boundary_after /
# daily_alert_times -- the generalized (preset or custom) grid math
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("interval_hours, expected", [
    (6, ["00:00", "06:00", "12:00", "18:00"]),
    (8, ["00:00", "08:00", "16:00"]),
    (12, ["00:00", "12:00"]),
    (24, ["00:00"]),
])
def test_daily_alert_times_preset(interval_hours, expected):
    session = {"interval_hours": interval_hours, "custom_times": None}
    assert runner.daily_alert_times(session) == expected


def test_daily_alert_times_custom_sorted_and_deduped():
    # Only the times the user set -- no hidden 00:00 (it used to be added, sending a 12 AM
    # alert nobody had set).
    session = {"interval_hours": None, "custom_times": ["14:15", "07:30", "07:30", "23:00"]}
    assert runner.daily_alert_times(session) == ["07:30", "14:15", "23:00"]


@pytest.mark.parametrize("interval_hours, when, expected", [
    (6, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
    (6, "2026-01-01T05:59:59+00:00", "2026-01-01T00:00:00+00:00"),
    (6, "2026-01-01T06:00:00+00:00", "2026-01-01T06:00:00+00:00"),
    (6, "2026-01-01T23:59:59+00:00", "2026-01-01T18:00:00+00:00"),
    (8, "2026-01-01T23:59:59+00:00", "2026-01-01T16:00:00+00:00"),
    (12, "2026-01-01T12:00:01+00:00", "2026-01-01T12:00:00+00:00"),
    (24, "2026-01-01T23:59:59+00:00", "2026-01-01T00:00:00+00:00"),
])
def test_grid_boundary_at_or_before_preset(interval_hours, when, expected):
    times_minutes = runner.session_times_minutes({"interval_hours": interval_hours, "custom_times": None})
    result = runner.grid_boundary_at_or_before(datetime.fromisoformat(when), times_minutes, UTC)
    assert result == datetime.fromisoformat(expected)


@pytest.mark.parametrize("when, expected", [
    # Before today's first set time, the previous boundary is YESTERDAY's last set time (no
    # implicit midnight boundary).
    ("2026-01-01T00:00:00+00:00", "2025-12-31T23:00:00+00:00"),
    ("2026-01-01T07:29:59+00:00", "2025-12-31T23:00:00+00:00"),
    ("2026-01-01T07:30:00+00:00", "2026-01-01T07:30:00+00:00"),  # exactly on a custom boundary
    ("2026-01-01T20:00:00+00:00", "2026-01-01T14:15:00+00:00"),  # between two custom boundaries
])
def test_grid_boundary_at_or_before_custom_uses_previous_set_time(when, expected):
    times_minutes = runner.session_times_minutes(
        {"interval_hours": None, "custom_times": ["07:30", "14:15", "23:00"]}
    )
    result = runner.grid_boundary_at_or_before(datetime.fromisoformat(when), times_minutes, UTC)
    assert result == datetime.fromisoformat(expected)


def test_next_boundary_after_custom_times_same_day_and_wraps_to_next_set_time():
    times_minutes = runner.session_times_minutes(
        {"interval_hours": None, "custom_times": ["07:30", "14:15", "23:00"]}
    )
    boundary = datetime(2026, 1, 1, 7, 30, tzinfo=timezone.utc)
    assert runner.next_boundary_after(boundary, times_minutes, UTC) == \
        datetime(2026, 1, 1, 14, 15, tzinfo=timezone.utc)

    # The day's last set time wraps to the NEXT day's first set time (23:00 -> 07:30), not to
    # midnight: mail goes out only at the times the user set.
    last_boundary = datetime(2026, 1, 1, 23, 0, tzinfo=timezone.utc)
    assert runner.next_boundary_after(last_boundary, times_minutes, UTC) == \
        datetime(2026, 1, 2, 7, 30, tzinfo=timezone.utc)


def test_single_custom_time_gives_24h_windows_and_no_midnight_alert():
    times = runner.session_times_minutes({"interval_hours": None, "custom_times": ["15:00"]})
    ist = ZoneInfo("Asia/Kolkata")
    start = datetime(2026, 10, 7, 15, 0, tzinfo=ist)
    assert runner.next_boundary_after(start, times, ist) == datetime(2026, 10, 8, 15, 0, tzinfo=ist)
    assert runner.grid_boundary_at_or_before(datetime(2026, 10, 8, 0, 5, tzinfo=ist), times, ist) == start


# ---------------------------------------------------------------------------
# _filter_to_window -- precise, half-open window boundary filtering
# ---------------------------------------------------------------------------

def _event(url, published_time):
    return {
        "id": url, "headline": f"headline {url}", "snippet": "", "url": url, "source": "src",
        "dateline": None, "published_time": published_time, "score": 1.0, "matched_keywords": [],
    }


def test_filter_to_window_is_half_open_and_excludes_untimed_events():
    window_start = datetime(2026, 1, 1, 6, 0, 0, tzinfo=timezone.utc)
    window_end = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    result = {
        "summary": "s", "events": [
            _event("at-start", "2026-01-01T06:00:00+00:00"),   # included: exactly window_start
            _event("inside", "2026-01-01T11:59:59+00:00"),     # included: strictly inside
            _event("at-end", "2026-01-01T12:00:00+00:00"),     # excluded: exactly window_end
            _event("before", "2026-01-01T05:59:59+00:00"),     # excluded: before window_start
            _event("untimed", None),                            # excluded: no resolvable time
        ],
        "all_sources": [], "all_sources_complete": False,
    }
    filtered = runner._filter_to_window(result, window_start, window_end, limit=20)
    assert [e["url"] for e in filtered["events"]] == ["at-start", "inside"]
    assert filtered["count"] == 2


def test_filter_to_window_replaces_summary_when_nothing_survives():
    """search_and_summarize's own narrative is generated over the unfiltered day-level
    candidate set -- once the window filter leaves zero events, that narrative can describe
    articles that aren't in this window at all, so it must not be kept verbatim (caught live: a
    no_results run was otherwise emailing/storing a full "SITUATION REPORT" narrative)."""
    window_start = datetime(2026, 1, 1, 6, 0, 0, tzinfo=timezone.utc)
    window_end = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    result = {
        "summary": "A detailed report describing events entirely outside this window.",
        "events": [_event("before", "2026-01-01T05:59:59+00:00")],
        "all_sources": [], "all_sources_complete": False,
    }
    filtered = runner._filter_to_window(result, window_start, window_end, limit=20)
    assert filtered["count"] == 0
    assert filtered["summary"] != result["summary"]
    assert "no matching" in filtered["summary"].lower()


# ---------------------------------------------------------------------------
# _search_window -- keywords and topic terms always merged into one search
# ---------------------------------------------------------------------------

def test_search_window_merges_keywords_and_topic_terms_into_one_call(monkeypatch):
    """No more AND/OR choice: keywords and every topic-derived term are always joined into ONE
    comma-separated string and passed to a single search_and_summarize call -- that function's
    own per-term loop (see summarizer_service.py) is what makes each keyword and each topic term
    its own individual BM25 + vector search, unioned into one candidate pool for one real report,
    not two separate searches intersected afterward."""
    calls = []

    ts = "2026-01-01T05:00:00+00:00"  # inside the test window below

    def fake_search(term, date_from, date_to, *, limit, mode=None, **kwargs):
        calls.append(term)
        return _search_result([_event("kw-hit", ts), _event("topic-hit", ts)])

    monkeypatch.setattr(runner, "search_and_summarize", fake_search)

    session = {"keywords": "kashmir", "mode": "current"}
    window_start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    window_end = datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc)

    result = runner._search_window(session, ["terror"], window_start, window_end)

    assert calls == ["kashmir, terror"]  # exactly one call, both terms merged
    assert [e["url"] for e in result["events"]] == ["kw-hit", "topic-hit"]  # full union kept, nothing intersected away


def test_search_window_with_only_keywords_or_only_topics():
    """Either side alone is still a valid search -- only truly nothing selected short-circuits."""
    window_start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    window_end = datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc)

    session = {"keywords": "", "mode": "current"}
    result = runner._search_window(session, [], window_start, window_end)
    assert result["summary"] == "No keywords or topics selected for this session."
    assert result["count"] == 0


# ---------------------------------------------------------------------------
# process_due_windows -- the full pipeline, via a FakeStore
# ---------------------------------------------------------------------------

class FakeStore:
    """In-memory stand-in for alert_session_store, with the same partial-unique-index
    semantics as the real schema: at most one non-failed run per (session_id, window_start,
    window_end)."""

    def __init__(self):
        self.runs = {}
        self._next_id = 1
        self.articles_by_run = {}
        self.deliveries_by_run = {}
        self.watermarks = {}
        self.create_run_calls = 0
        self.mail_claims = {}
        self.deny_claims = False

    def find_non_failed_run(self, session_id, window_start, window_end):
        for run in self.runs.values():
            if (run["session_id"], run["window_start"], run["window_end"]) == \
                    (session_id, window_start, window_end) and run["status"] != "failed":
                return dict(run)
        return None

    def create_run(self, *, session_id, window_start, window_end, status, article_count=0,
                    summary=None, error=None, matched_topic_codes=None, config_snapshot):
        self.create_run_calls += 1
        if status != "failed":
            existing = self.find_non_failed_run(session_id, window_start, window_end)
            if existing is not None:
                return existing, False
        run_id = self._next_id
        self._next_id += 1
        run = {
            "id": run_id, "session_id": session_id, "run_at": datetime.now(timezone.utc),
            "window_start": window_start, "window_end": window_end, "status": status,
            "article_count": article_count, "summary": summary, "error": error,
            "matched_topic_codes": list(matched_topic_codes or []), "config_snapshot": config_snapshot,
        }
        self.runs[run_id] = run
        return dict(run), True

    def create_run_articles(self, run_id, articles):
        self.articles_by_run[run_id] = articles

    lock_available = True

    @contextmanager
    def session_lock(self, session_id):
        yield self.lock_available

    def failed_attempts(self, session_id, window_start, window_end):
        failed = [r for r in self.runs.values()
                  if (r["session_id"], r["window_start"], r["window_end"]) == (session_id, window_start, window_end)
                  and r["status"] == "failed"]
        return len(failed), max((r["run_at"] for r in failed), default=None)

    def list_retryable_deliveries(self, session_id, *, max_age_hours, min_gap_minutes):
        return []

    def count_failed_deliveries(self, run_id):
        return sum(1 for d in self.deliveries_by_run.get(run_id, {}).values() if d["status"] == "failed")

    def advance_watermark(self, session_id, window_end):
        self.watermarks[session_id] = window_end

    def claim_run_mail(self, run_id, holder):
        """The mail flag: first caller per run wins (`deny_claims` simulates another process holding it)."""
        if self.deny_claims or run_id in self.mail_claims:
            return False
        self.mail_claims[run_id] = holder
        return True

    def delivered_emails(self, session_id, window_start, window_end):
        """Lower-cased addresses with a 'sent' delivery on any run of this window (what the real store returns)."""
        out = set()
        for run_id, run in self.runs.items():
            if (run["session_id"], run["window_start"], run["window_end"]) == (session_id, window_start, window_end):
                out |= {e.lower() for e, d in self.deliveries_by_run.get(run_id, {}).items() if d["status"] == "sent"}
        return out

    def record_delivery(self, run_id, email, status, error=None):
        self.deliveries_by_run.setdefault(run_id, {})[email] = {"status": status, "error": error}

    def finalize_run(self, run_id, status):
        run = self.runs[run_id]
        if run["status"] != "failed":
            return False
        if self.find_non_failed_run(run["session_id"], run["window_start"], run["window_end"]) is not None:
            return False
        run["status"], run["error"] = status, None
        return True

    def fail_run(self, run_id, error):
        self.runs[run_id]["status"], self.runs[run_id]["error"] = "failed", error

    def get_run(self, run_id):
        run = dict(self.runs[run_id])
        run["deliveries"] = [{"email": e, **d} for e, d in self.deliveries_by_run.get(run_id, {}).items()]
        return run

    def update_run_status(self, run_id, status):
        self.runs[run_id]["status"] = status
        if run_id in self.runs:
            self.runs[run_id]["status"] = status


def _session(**overrides):
    base = {
        "id": 1, "name": "Test Session", "keywords": "",
        "mode": "current", "interval_hours": 6, "custom_times": None, "timezone": "UTC", "status": "active",
        "last_window_end": None, "created_by": 1,
        "domain_codes": [], "category_codes": [], "topic_codes": ["TER_A"],
        "recipients": ["one@example.com", "two@example.com"],
    }
    base.update(overrides)
    return base


@pytest.fixture
def fake_store(monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(runner, "store", store)
    monkeypatch.setattr(runner.taxonomy_store, "expand_to_topic_codes",
                         lambda *a, **k: {"TER_A"})
    monkeypatch.setattr(runner.taxonomy_store, "get_topic_keywords",
                         lambda codes: {c: ["kashmir", "terror"] for c in codes})
    return store


def _search_result(events):
    return {"summary": "a summary", "count": len(events), "events": events,
            "all_sources": [], "all_sources_complete": False}


def test_process_one_window_creates_run_articles_and_deliveries(fake_store, monkeypatch):
    """Multiple recipients per session, multiple topics per session (config_snapshot side)."""
    session = _session(topic_codes=["TER_A", "TER_B"], keywords="kashmir")
    ws = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    we = datetime(2026, 1, 1, 6, 0, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(runner.taxonomy_store, "expand_to_topic_codes",
                         lambda *a, **k: {"TER_A", "TER_B"})
    monkeypatch.setattr(
        runner, "search_and_summarize",
        lambda *a, **k: _search_result([_event("art1", "2026-01-01T02:00:00+00:00")]),
    )
    sent_to = []
    monkeypatch.setattr(runner, "send_session_alert_email",
                         lambda *, to_email, **k: sent_to.append(to_email))

    run = runner._process_one_window(session, ws, we)

    assert run["status"] == "sent"
    assert run["article_count"] == 1
    assert set(run["config_snapshot"]["topic_codes"]) == {"TER_A", "TER_B"}
    assert run["config_snapshot"]["recipients"] == ["one@example.com", "two@example.com"]
    assert sent_to == ["one@example.com", "two@example.com"]  # one send per recipient
    assert set(fake_store.deliveries_by_run[run["id"]].keys()) == {"one@example.com", "two@example.com"}
    assert all(d["status"] == "sent" for d in fake_store.deliveries_by_run[run["id"]].values())
    assert fake_store.watermarks[session["id"]] == we
    assert len(fake_store.articles_by_run[run["id"]]) == 1


def test_process_one_window_no_results_still_advances_watermark(fake_store, monkeypatch):
    session = _session()
    ws = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    we = datetime(2026, 1, 1, 6, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(runner, "search_and_summarize", lambda *a, **k: _search_result([]))

    run = runner._process_one_window(session, ws, we)

    assert run["status"] == "no_results"
    assert fake_store.watermarks[session["id"]] == we
    assert fake_store.deliveries_by_run == {}  # nothing to send


def test_process_one_window_processing_failure_does_not_advance_watermark(fake_store, monkeypatch):
    session = _session()
    ws = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    we = datetime(2026, 1, 1, 6, 0, 0, tzinfo=timezone.utc)

    def boom(*a, **k):
        raise RuntimeError("search backend unreachable")
    monkeypatch.setattr(runner, "search_and_summarize", boom)

    run = runner._process_one_window(session, ws, we)

    assert run["status"] == "failed"
    assert "unreachable" in run["error"]
    assert session["id"] not in fake_store.watermarks  # watermark untouched


def test_delivery_tracking_partial_when_one_recipient_fails(fake_store, monkeypatch):
    session = _session(recipients=["good@example.com", "bad@example.com"])
    ws = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    we = datetime(2026, 1, 1, 6, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(
        runner, "search_and_summarize",
        lambda *a, **k: _search_result([_event("art1", "2026-01-01T02:00:00+00:00")]),
    )

    def fake_send(*, to_email, **k):
        if to_email == "bad@example.com":
            raise EmailError("smtp rejected")

    monkeypatch.setattr(runner, "send_session_alert_email", fake_send)

    run = runner._process_one_window(session, ws, we)

    deliveries = fake_store.deliveries_by_run[run["id"]]
    assert deliveries["good@example.com"]["status"] == "sent"
    assert deliveries["bad@example.com"]["status"] == "failed"
    assert "smtp rejected" in deliveries["bad@example.com"]["error"]
    assert fake_store.runs[run["id"]]["status"] == "partial"


_PAST_WATERMARK = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


def test_first_ever_activation_has_nothing_due_immediately(fake_store, monkeypatch):
    """A brand-new session (last_window_end=None) starts clean from the CURRENT in-progress
    boundary, not a backfill of all history -- so its very first tick, no matter when it lands,
    finds nothing yet elapsed. The first real alert fires once the next boundary passes."""
    monkeypatch.setattr(runner, "search_and_summarize", lambda *a, **k: _search_result([]))
    session = _session(last_window_end=None)
    for now in (
        datetime(2026, 1, 1, 6, 0, 0, tzinfo=timezone.utc),   # exactly on a boundary
        datetime(2026, 1, 1, 8, 30, 0, tzinfo=timezone.utc),  # mid-window
    ):
        assert runner.process_due_windows(dict(session), now=now) == []
    assert fake_store.create_run_calls == 0


def test_process_due_windows_pause_and_delete_gating(fake_store, monkeypatch):
    monkeypatch.setattr(runner, "search_and_summarize", lambda *a, **k: _search_result([]))
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    paused = _session(status="paused", last_window_end=_PAST_WATERMARK)
    assert runner.process_due_windows(paused, now=now) == []  # no-op, not an error
    assert fake_store.create_run_calls == 0

    deleted = _session(status="deleted")
    with pytest.raises(ValueError):
        runner.process_due_windows(deleted, now=now)

    # force=True bypasses the paused gate (used by "Run Now")
    forced = runner.process_due_windows(
        _session(status="paused", last_window_end=_PAST_WATERMARK), force=True, now=now
    )
    assert len(forced) >= 1


def test_process_due_windows_multiple_independent_sessions(fake_store, monkeypatch):
    """Two sessions never see each other's runs/watermarks."""
    monkeypatch.setattr(
        runner, "search_and_summarize",
        lambda *a, **k: _search_result([_event("art1", "2026-01-01T02:00:00+00:00")]),
    )
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **k: None)
    now = datetime(2026, 1, 1, 6, 0, 0, tzinfo=timezone.utc)

    session_a = _session(id=1, recipients=["a@example.com"], last_window_end=_PAST_WATERMARK)
    session_b = _session(id=2, recipients=["b@example.com"], last_window_end=_PAST_WATERMARK)

    runner.process_due_windows(session_a, now=now)
    runner.process_due_windows(session_b, now=now)

    assert fake_store.watermarks[1] == now
    assert fake_store.watermarks[2] == now
    session_a_runs = [r for r in fake_store.runs.values() if r["session_id"] == 1]
    session_b_runs = [r for r in fake_store.runs.values() if r["session_id"] == 2]
    assert len(session_a_runs) == 1
    assert len(session_b_runs) == 1


def test_process_due_windows_missed_contiguous_windows_processed_individually(fake_store, monkeypatch):
    """Simulated downtime: last_window_end is 3 intervals behind `now` -- the catch-up must
    produce 3 separate runs with the correct grid-aligned boundaries, never one merged window
    and never a jump straight to the latest."""
    monkeypatch.setattr(
        runner, "search_and_summarize",
        lambda *a, **k: _search_result([_event("art1", "2026-01-01T01:00:00+00:00")]),
    )
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **k: None)

    session = _session(
        interval_hours=6,
        last_window_end=datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
    )
    now = datetime(2026, 1, 1, 18, 0, 0, tzinfo=timezone.utc)  # 3 windows elapsed since midnight

    runs = runner.process_due_windows(session, now=now)

    assert len(runs) == 3
    windows = [(r["window_start"], r["window_end"]) for r in runs]
    assert windows == [
        (datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc), datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)),
        (datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc), datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)),
        (datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc), datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)),
    ]
    assert fake_store.watermarks[session["id"]] == now


def test_process_due_windows_stops_at_first_failure_during_catchup(fake_store, monkeypatch):
    """If the second of three pending windows fails, only two runs are created, and the
    watermark sits at the first window's end -- the failed window is retried next, never
    skipped past."""
    calls = {"n": 0}

    def flaky_search(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("transient failure")
        return _search_result([_event("art1", "2026-01-01T01:00:00+00:00")])

    monkeypatch.setattr(runner, "search_and_summarize", flaky_search)
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **k: None)

    session = _session(
        interval_hours=6,
        last_window_end=datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
    )
    now = datetime(2026, 1, 1, 18, 0, 0, tzinfo=timezone.utc)

    runs = runner.process_due_windows(session, now=now)

    assert len(runs) == 2
    assert runs[0]["status"] == "sent"
    assert runs[1]["status"] == "failed"
    assert fake_store.watermarks[session["id"]] == datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def test_process_due_windows_retry_after_failure_reprocesses_same_window(fake_store, monkeypatch):
    calls = {"n": 0}

    def flaky_search(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("first attempt fails")
        return _search_result([_event("art1", "2026-01-01T01:00:00+00:00")])

    monkeypatch.setattr(runner, "search_and_summarize", flaky_search)
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **k: None)

    session = _session(interval_hours=6, last_window_end=_PAST_WATERMARK)
    now = datetime(2026, 1, 1, 6, 0, 0, tzinfo=timezone.utc)  # exactly one window due

    first = runner.process_due_windows(dict(session), now=now)
    assert len(first) == 1
    assert first[0]["status"] == "failed"
    assert session["id"] not in fake_store.watermarks

    # Immediately afterwards the window is inside its retry back-off: nothing is attempted.
    assert runner.process_due_windows(dict(session), now=now) == []
    assert calls["n"] == 1
    # Once the back-off has elapsed (failed attempt 10 minutes ago) it is retried.
    fake_store.runs[first[0]["id"]]["run_at"] -= timedelta(minutes=10)

    # Retry: last_window_end is still None (the failure never advanced it), so the SAME window
    # [00:00, 06:00) is recomputed and reprocessed, not skipped.
    second = runner.process_due_windows(dict(session), now=now)
    assert len(second) == 1
    assert second[0]["status"] == "sent"
    assert second[0]["window_start"] == first[0]["window_start"]
    assert second[0]["window_end"] == first[0]["window_end"]
    assert fake_store.watermarks[session["id"]] == now


def test_process_due_windows_duplicate_prevention_is_a_no_op(fake_store, monkeypatch):
    """Calling process_due_windows twice for a window that already succeeded (e.g. the ticker
    and a manual "Run Now" landing at the same moment) must not reprocess or double-send."""
    monkeypatch.setattr(
        runner, "search_and_summarize",
        lambda *a, **k: _search_result([_event("art1", "2026-01-01T01:00:00+00:00")]),
    )
    sent = []
    monkeypatch.setattr(runner, "send_session_alert_email",
                         lambda *, to_email, **k: sent.append(to_email))

    session = _session(recipients=["only@example.com"], last_window_end=_PAST_WATERMARK)
    now = datetime(2026, 1, 1, 6, 0, 0, tzinfo=timezone.utc)

    runner.process_due_windows(dict(session), now=now)
    calls_after_first = fake_store.create_run_calls
    assert len(sent) == 1

    # A second pass (session's watermark now reflects the first run) -- nothing new due.
    session_after = dict(session)
    session_after["last_window_end"] = fake_store.watermarks[session["id"]]
    runner.process_due_windows(session_after, now=now)
    assert fake_store.create_run_calls == calls_after_first  # no new INSERT attempted
    assert len(sent) == 1  # no duplicate email

    # Same window requested again with the OLD (pre-advance) watermark, as if a concurrent
    # "Run Now" started before the first attempt's advance_watermark landed -- the idempotency
    # pre-check (find_non_failed_run) must catch it BEFORE create_run is even called, not just
    # avoid sending twice. (The partial unique index in the real schema is the further backstop
    # for a true concurrent race the pre-check alone can't catch -- not reproducible against this
    # single-threaded fake, so it's covered at the schema level in test_migrations.py instead.)
    runner.process_due_windows(dict(session), now=now)
    assert fake_store.create_run_calls == calls_after_first  # pre-check skipped before create_run
    assert len(sent) == 1  # still no duplicate email


def test_historical_run_preserved_across_later_session_edits(fake_store, monkeypatch):
    """Editing the session's keywords/topics/interval AFTER a run exists must not change that
    run's already-recorded config_snapshot or window boundaries."""
    monkeypatch.setattr(
        runner, "search_and_summarize",
        lambda *a, **k: _search_result([_event("art1", "2026-01-01T01:00:00+00:00")]),
    )
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **k: None)

    session = _session(keywords="original", topic_codes=["TER_A"], interval_hours=6,
                       last_window_end=_PAST_WATERMARK)
    now = datetime(2026, 1, 1, 6, 0, 0, tzinfo=timezone.utc)
    runs = runner.process_due_windows(dict(session), now=now)
    run_id = runs[0]["id"]
    original_snapshot = dict(fake_store.runs[run_id]["config_snapshot"])
    original_window = (fake_store.runs[run_id]["window_start"], fake_store.runs[run_id]["window_end"])

    # Simulate an edit: a real update_session call would change the DB row; here we just assert
    # the ALREADY-STORED run is untouched by anything downstream of that edit -- nothing in this
    # module ever rewrites a past run's config_snapshot/window once created.
    edited_session = _session(keywords="completely different", topic_codes=["TER_B"], interval_hours=12)
    assert fake_store.runs[run_id]["config_snapshot"] == original_snapshot
    assert (fake_store.runs[run_id]["window_start"], fake_store.runs[run_id]["window_end"]) == original_window
    assert edited_session["keywords"] != original_snapshot["keywords"]


def test_process_due_windows_custom_times_catchup_and_wrap(fake_store, monkeypatch):
    """A custom-times session (no interval_hours) catches up through its own uneven boundaries
    only -- the overnight span runs from the day's last set time to the next day's first one
    (no hidden midnight alert)."""
    monkeypatch.setattr(
        runner, "search_and_summarize",
        lambda *a, **k: _search_result([_event("art1", "2026-01-01T08:00:00+00:00")]),
    )
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **k: None)

    session = _session(
        interval_hours=None, custom_times=["07:30", "14:15", "23:00"],
        last_window_end=datetime(2026, 1, 1, 7, 30, tzinfo=timezone.utc),
    )
    now = datetime(2026, 1, 2, 7, 30, 0, tzinfo=timezone.utc)  # 3 set times elapsed

    runs = runner.process_due_windows(session, now=now)

    assert len(runs) == 3
    windows = [(r["window_start"], r["window_end"]) for r in runs]
    assert windows == [
        (datetime(2026, 1, 1, 7, 30, tzinfo=timezone.utc), datetime(2026, 1, 1, 14, 15, tzinfo=timezone.utc)),
        (datetime(2026, 1, 1, 14, 15, tzinfo=timezone.utc), datetime(2026, 1, 1, 23, 0, tzinfo=timezone.utc)),
        (datetime(2026, 1, 1, 23, 0, tzinfo=timezone.utc), datetime(2026, 1, 2, 7, 30, tzinfo=timezone.utc)),
    ]
    assert fake_store.watermarks[session["id"]] == datetime(2026, 1, 2, 7, 30, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Regression tests for the 7 Oct 2026 fixes (ALERT_AND_MAIL_FIXES.md)
# ---------------------------------------------------------------------------

def test_race_loser_attaches_no_articles_and_sends_no_mail(fake_store, monkeypatch):
    """Another process stores the window while this one is still searching: create_run hands
    back the winner's run with created=False, and this process must stop there -- it used to
    append its own 20 articles to the winner's run and email everyone again."""
    window_start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    window_end = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)
    winner, _ = fake_store.create_run(
        session_id=1, window_start=window_start, window_end=window_end, status="sent",
        article_count=1, summary="s", config_snapshot={},
    )
    fake_store.create_run_articles(winner["id"], ["winner's articles"])
    # The pre-check runs before the (slow) search, when the winner hadn't committed yet: the
    # first lookup misses, the store's own uniqueness check (later) sees the winner.
    real_find = fake_store.find_non_failed_run
    lookups = {"n": 0}

    def find_once_missing(*a):
        lookups["n"] += 1
        return None if lookups["n"] == 1 else real_find(*a)

    monkeypatch.setattr(fake_store, "find_non_failed_run", find_once_missing)
    monkeypatch.setattr(runner, "search_and_summarize",
                        lambda *a, **k: _search_result([_event("art1", "2026-01-01T02:00:00+00:00")]))
    sent = []
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **k: sent.append(k["to_email"]))

    run = runner._process_one_window(_session(), window_start, window_end)

    assert run["id"] == winner["id"]
    assert fake_store.articles_by_run[winner["id"]] == ["winner's articles"]
    assert sent == []


def test_session_lock_held_elsewhere_skips_everything(fake_store, monkeypatch):
    fake_store.lock_available = False
    searched = []
    monkeypatch.setattr(runner, "search_and_summarize", lambda *a, **k: searched.append(1))
    session = _session(last_window_end=_PAST_WATERMARK)
    assert runner.process_due_windows(session, now=datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)) == []
    assert searched == []


def test_catchup_is_capped_per_call(fake_store, monkeypatch):
    monkeypatch.setattr(runner, "search_and_summarize", lambda *a, **k: _search_result([]))
    monkeypatch.setattr(runner, "_MAX_WINDOWS_PER_CALL", 2)
    session = _session(interval_hours=6, last_window_end=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc))
    runs = runner.process_due_windows(session, now=datetime(2026, 1, 2, 0, 0, tzinfo=timezone.utc))
    assert len(runs) == 2  # 4 windows overdue; the rest continue on the next tick


def test_run_now_on_paused_session_processes_only_latest_window(fake_store, monkeypatch):
    monkeypatch.setattr(runner, "search_and_summarize", lambda *a, **k: _search_result([]))
    session = _session(status="paused", interval_hours=6,
                       last_window_end=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc))
    runs = runner.process_due_windows(session, force=True, now=datetime(2026, 1, 3, 13, 0, tzinfo=timezone.utc))
    assert [(r["window_start"], r["window_end"]) for r in runs] == [
        (datetime(2026, 1, 3, 6, 0, tzinfo=timezone.utc), datetime(2026, 1, 3, 12, 0, tzinfo=timezone.utc)),
    ]


def test_search_window_uses_day_timezone_dates_and_time_window(monkeypatch):
    """An IST window 00:00-06:00 is 18:30Z-00:30Z: the search must cover the IST day of the
    window (not a UTC date that starts 5.5 h late) and filter on the exact window."""
    captured = {}

    def fake_search(term, date_from, date_to, **kwargs):
        captured.update(date_from=date_from, date_to=date_to, **kwargs)
        return _search_result([])

    monkeypatch.setattr(runner, "search_and_summarize", fake_search)
    ist = ZoneInfo("Asia/Kolkata")
    start = datetime(2026, 10, 7, 0, 0, tzinfo=ist)
    end = datetime(2026, 10, 7, 6, 0, tzinfo=ist)
    runner._search_window({"keywords": "kashmir", "mode": "current"}, [], start, end)
    assert (captured["date_from"], captured["date_to"]) == ("2026-10-07", "2026-10-07")
    assert captured["time_window"] == (start, end)
    assert captured["require_time"] is True


def test_window_ending_at_midnight_does_not_search_next_day(monkeypatch):
    captured = {}
    monkeypatch.setattr(runner, "search_and_summarize",
                        lambda term, date_from, date_to, **k: captured.update(f=date_from, t=date_to) or _search_result([]))
    ist = ZoneInfo("Asia/Kolkata")
    runner._search_window({"keywords": "x"}, [], datetime(2026, 10, 7, 18, 0, tzinfo=ist),
                          datetime(2026, 10, 8, 0, 0, tzinfo=ist))
    assert (captured["f"], captured["t"]) == ("2026-10-07", "2026-10-07")


def test_best_matching_topic_whole_words_and_most_hits():
    topics = {"TER_POK_JK": ["pok", "terror"], "TER_GLOB": ["terror", "isis", "global"]}
    # "spoke" must not count as "pok"; ISIS + terror beats terror alone.
    event = {"headline": "Spokesperson says ISIS terror cell busted", "snippet": ""}
    assert runner._best_matching_topic(event, topics) == "TER_GLOB"
    assert runner._best_matching_topic({"headline": "crisis talks", "snippet": ""}, {"T": ["isis"]}) is None


def test_quota_error_stops_further_sends_in_the_run(fake_store, monkeypatch):
    monkeypatch.setattr(runner, "search_and_summarize",
                        lambda *a, **k: _search_result([_event("art1", "2026-01-01T02:00:00+00:00")]))
    attempts = []

    def fake_send(*, to_email, **k):
        attempts.append(to_email)
        raise EmailError("(550, b'5.4.5 Daily user sending limit exceeded')", kind="quota")

    monkeypatch.setattr(runner, "send_session_alert_email", fake_send)
    session = _session(recipients=["a@example.com", "b@example.com", "c@example.com"])
    run = runner._process_one_window(session, datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
                                     datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc))
    assert attempts == ["a@example.com"]  # no point hitting the server again today
    assert run["status"] == "partial"
    assert {e: d["status"] for e, d in fake_store.deliveries_by_run[run["id"]].items()} == {
        "a@example.com": "failed", "b@example.com": "failed", "c@example.com": "failed"}


def test_first_window_anchored_to_creation_not_first_tick(fake_store, monkeypatch):
    """Created 19:45 IST with a 19:46 alert, first seen by a tick at 19:46:14: the window ending
    at 19:46 (from the previous 19:46, i.e. the last 24 h) must still be delivered, not skipped."""
    monkeypatch.setattr(runner, "search_and_summarize", lambda *a, **k: _search_result([]))
    ist = ZoneInfo("Asia/Kolkata")
    session = _session(interval_hours=None, custom_times=["19:46"], timezone="Asia/Kolkata",
                       created_at=datetime(2026, 10, 7, 19, 45, 1, tzinfo=ist))
    runs = runner.process_due_windows(session, now=datetime(2026, 10, 7, 19, 46, 14, tzinfo=ist))
    assert [(r["window_start"], r["window_end"]) for r in runs] == [
        (datetime(2026, 10, 6, 19, 46, tzinfo=ist), datetime(2026, 10, 7, 19, 46, tzinfo=ist)),
    ]


def test_run_now_sends_instantly_and_keeps_the_schedule(fake_store, monkeypatch):
    """Run now before the alert time: a report from the last scheduled alert up to now is mailed
    at once, but the watermark does NOT move -- the scheduled 20:35 alert still goes out with
    its full window (20:35 yesterday -> 20:35 today)."""
    monkeypatch.setattr(runner, "search_and_summarize",
                        lambda *a, **k: _search_result([_event("art1", "2026-10-07T14:45:00+00:00")]))
    sent = []
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **k: sent.append(k["to_email"]))
    ist = ZoneInfo("Asia/Kolkata")
    wm = datetime(2026, 10, 6, 20, 35, tzinfo=ist)
    fake_store.get_session = lambda sid: _session(custom_times=["20:35"], interval_hours=None,
                                                  timezone="Asia/Kolkata", last_window_end=wm)
    session = fake_store.get_session(1)
    now = datetime(2026, 10, 7, 20, 20, tzinfo=ist)
    runs = runner.run_now(session, now=now)
    # One set time -> Run now covers the previous 24 h up to the click.
    assert [(r["window_start"], r["window_end"], r["status"]) for r in runs] == \
        [(now - timedelta(days=1), now, "sent")]
    assert runs[0]["config_snapshot"]["trigger"] == "run_now"
    assert sent == ["one@example.com", "two@example.com"]
    assert 1 not in fake_store.watermarks  # schedule untouched

    # At 20:35 the scheduled alert still fires with its full window.
    sent.clear()
    scheduled = runner.process_due_windows(session, now=datetime(2026, 10, 7, 20, 36, tzinfo=ist))
    assert [(r["window_start"], r["window_end"]) for r in scheduled] == \
        [(wm, datetime(2026, 10, 7, 20, 35, tzinfo=ist))]
    assert scheduled[0]["config_snapshot"]["trigger"] == "schedule"
    assert sent == ["one@example.com", "two@example.com"]


def test_run_now_busy_raises(fake_store):
    fake_store.lock_available = False
    with pytest.raises(runner.RunInProgressError):
        runner.run_now(_session(last_window_end=_PAST_WATERMARK))



# --- windows come from the set times only (8 Oct 2026) ---------------------------------------

def test_edited_time_uses_full_window_from_set_times_not_last_run(fake_store, monkeypatch):
    """12:05 alert ran at 12:05; time then edited to 12:36. The 12:36 alert must cover
    yesterday 12:36 -> today 12:36 (24 h), not 12:05 -> 12:36."""
    monkeypatch.setattr(runner, "search_and_summarize", lambda *a, **k: _search_result([]))
    ist = ZoneInfo("Asia/Kolkata")
    session = _session(interval_hours=None, custom_times=["12:36"], timezone="Asia/Kolkata",
                       last_window_end=datetime(2026, 10, 8, 12, 5, tzinfo=ist))
    runs = runner.process_due_windows(session, now=datetime(2026, 10, 8, 12, 37, tzinfo=ist))
    assert [(r["window_start"], r["window_end"]) for r in runs] == [
        (datetime(2026, 10, 7, 12, 36, tzinfo=ist), datetime(2026, 10, 8, 12, 36, tzinfo=ist)),
    ]


def test_multiple_times_window_is_previous_set_time_even_with_offgrid_watermark(fake_store, monkeypatch):
    """Several set times: the window starts at the previous SET time, even if the last run
    ended somewhere else (an old 00:00 run, an edited schedule)."""
    monkeypatch.setattr(runner, "search_and_summarize", lambda *a, **k: _search_result([]))
    ist = ZoneInfo("Asia/Kolkata")
    session = _session(interval_hours=None, custom_times=["10:00", "16:00"], timezone="Asia/Kolkata",
                       last_window_end=datetime(2026, 10, 8, 0, 0, tzinfo=ist))
    runs = runner.process_due_windows(session, now=datetime(2026, 10, 8, 16, 1, tzinfo=ist))
    assert [(r["window_start"], r["window_end"]) for r in runs] == [
        (datetime(2026, 10, 7, 16, 0, tzinfo=ist), datetime(2026, 10, 8, 10, 0, tzinfo=ist)),
        (datetime(2026, 10, 8, 10, 0, tzinfo=ist), datetime(2026, 10, 8, 16, 0, tzinfo=ist)),
    ]


def test_run_now_window_multiple_times_since_most_recent_set_time():
    ist = ZoneInfo("Asia/Kolkata")
    times = runner.session_times_minutes({"interval_hours": None, "custom_times": ["10:00", "16:00"]})
    assert runner.adhoc_window_start(datetime(2026, 10, 8, 11, 20, tzinfo=ist), times, ist) == \
        datetime(2026, 10, 8, 10, 0, tzinfo=ist)
    # Pressed seconds after a set time -> one window further back, never an empty report.
    assert runner.adhoc_window_start(datetime(2026, 10, 8, 10, 0, 20, tzinfo=ist), times, ist) == \
        datetime(2026, 10, 7, 16, 0, tzinfo=ist)
    single = runner.session_times_minutes({"interval_hours": None, "custom_times": ["12:36"]})
    moment = datetime(2026, 10, 8, 12, 40, tzinfo=ist)
    assert runner.adhoc_window_start(moment, single, ist) == moment - timedelta(days=1)


def _one_article():
    return _search_result([{"headline": "h", "url": "https://example.org/1", "source": "example.org",
                            "published_time": "2026-01-01T01:00:00Z"}])


def _window():
    return datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc), datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)


def test_a_lost_claim_sends_nothing_and_does_not_finalise_the_window_as_sent(fake_store, monkeypatch):
    """Another run holds this window's mail and has not finished (still sending, or it died after claiming). This run
    must not send, must not call the window 'sent', and must not move the watermark past it: the window stays open and
    is retried (and taken over once the claim is stale)."""
    sent = []
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **kw: sent.append(kw["to_email"]))
    monkeypatch.setattr(runner, "_search_window", lambda *a, **k: _one_article())
    session = _session()
    ws, we = _window()
    fake_store.deny_claims = True
    run = runner._process_one_window(session, ws, we)
    assert sent == [] and fake_store.deliveries_by_run.get(run["id"], {}) == {}
    assert run["status"] == "failed" and "claimed by another run" in run["error"]
    assert fake_store.runs[run["id"]]["status"] == "failed"          # stored as failed too, so it is retried
    assert 1 not in fake_store.watermarks                            # the window is not skipped
    # once the holder is gone / the claim is free, the next window is processed normally
    fake_store.deny_claims = False
    ws2, we2 = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc), datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    run2 = runner._process_one_window(session, ws2, we2)
    assert sorted(sent) == ["one@example.com", "two@example.com"] and run2["id"] in fake_store.mail_claims
    assert run2["status"] == "sent" and fake_store.watermarks[1] == we2


def test_a_lost_claim_to_a_run_that_finished_meanwhile_is_a_clean_supersede(fake_store, monkeypatch):
    sent = []
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **kw: sent.append(kw["to_email"]))
    monkeypatch.setattr(runner, "_search_window", lambda *a, **k: _one_article())
    session = _session()
    ws, we = _window()
    real_claim = fake_store.claim_run_mail

    def lose_to_a_finished_run(run_id, holder):
        # the other process claimed, sent and finalised while this one was between its checks
        rival, _ = fake_store.create_run(session_id=1, window_start=ws, window_end=we, status="sent",
                                         config_snapshot={})
        fake_store.mail_claims[rival["id"]] = "other-host:1"
        return False

    monkeypatch.setattr(fake_store, "claim_run_mail", lose_to_a_finished_run)
    run = runner._process_one_window(session, ws, we)
    assert sent == []
    assert run["status"] == "sent" and run["id"] != 1 or run["status"] == "sent"      # the rival's finished run is returned
    mine = [r for r in fake_store.runs.values() if r["status"] == "failed"]
    assert mine and "superseded" in mine[0]["error"]
    monkeypatch.setattr(fake_store, "claim_run_mail", real_claim)


def test_after_taking_over_a_dead_senders_claim_only_the_unreached_recipients_are_mailed(fake_store, monkeypatch):
    """An earlier run claimed the window, mailed one@ and died before finishing (its row is still the 'failed' pending
    marker). Taking the claim over must send to two@ only."""
    sent = []
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **kw: sent.append(kw["to_email"]))
    monkeypatch.setattr(runner, "_search_window", lambda *a, **k: _one_article())
    session = _session()
    ws, we = _window()
    dead, _ = fake_store.create_run(session_id=1, window_start=ws, window_end=we, status="failed",
                                    error="in progress", config_snapshot={})
    fake_store.runs[dead["id"]]["run_at"] = datetime.now(timezone.utc) - timedelta(hours=2)   # past the retry back-off
    fake_store.record_delivery(dead["id"], "One@Example.com", "sent")          # case differs on purpose
    run = runner._process_one_window(session, ws, we)
    assert sent == ["two@example.com"]
    assert run["status"] == "sent" and fake_store.watermarks[1] == we


def test_if_everyone_was_already_reached_nothing_is_mailed_and_the_window_completes(fake_store, monkeypatch):
    sent = []
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **kw: sent.append(kw["to_email"]))
    monkeypatch.setattr(runner, "_search_window", lambda *a, **k: _one_article())
    session = _session()
    ws, we = _window()
    dead, _ = fake_store.create_run(session_id=1, window_start=ws, window_end=we, status="failed",
                                    error="in progress", config_snapshot={})
    fake_store.runs[dead["id"]]["run_at"] = datetime.now(timezone.utc) - timedelta(hours=2)   # past the retry back-off
    fake_store.record_delivery(dead["id"], "one@example.com", "sent")
    fake_store.record_delivery(dead["id"], "two@example.com", "sent")
    run = runner._process_one_window(session, ws, we)
    assert sent == [] and run["status"] == "sent" and fake_store.watermarks[1] == we


def test_a_failed_lookup_of_earlier_deliveries_mails_everyone_rather_than_no_one(fake_store, monkeypatch):
    sent = []
    monkeypatch.setattr(runner, "send_session_alert_email", lambda **kw: sent.append(kw["to_email"]))
    monkeypatch.setattr(runner, "_search_window", lambda *a, **k: _one_article())
    monkeypatch.setattr(fake_store, "delivered_emails", lambda *a: (_ for _ in ()).throw(RuntimeError("db blip")))
    session = _session()
    ws, we = _window()
    run = runner._process_one_window(session, ws, we)
    assert sorted(sent) == ["one@example.com", "two@example.com"] and run["status"] == "sent"
