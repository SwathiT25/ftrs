"""Offline regression tests for the Report Generator / Daily Digest / Alert Session fixes of
7 Oct 2026 (see ALERT_AND_MAIL_FIXES.md). No OpenSearch, Postgres, LLM or SMTP."""

import os
import smtplib
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from summarizer_backend.schemas.alert_sessions import AlertSessionIn, AlertSessionPatch  # noqa: E402
from summarizer_backend.schemas.digest import DigestSettingsIn  # noqa: E402
from summarizer_backend.schemas.summarizer import SummarizeEventOut, SummarizeSourceOut  # noqa: E402
from summarizer_backend.services import emailer  # noqa: E402
from summarizer_backend.services import summarizer_service as svc  # noqa: E402


# --- day timezone (IST vs UTC) ---------------------------------------------------------------

def test_gdelt_utc_timestamp_maps_to_ist_day():
    # 20:00 UTC on 6 Oct is 01:30 IST on 7 Oct.
    assert svc._day_of("2026-10-06T20:00:00+00:00") == "2026-10-07"
    assert svc._day_of(datetime(2026, 10, 6, 20, 0)) == "2026-10-07"  # naive = UTC
    assert svc._day_of("2026-10-07") == "2026-10-07"  # date-only stays as given


def test_published_at_with_offset_keeps_its_local_day():
    assert svc._day_of("2026-10-07T02:00:00+05:30") == "2026-10-07"


def test_day_bounds_are_ist_midnights_in_utc():
    start, end = svc._day_bounds_utc("2026-10-07", "2026-10-07")
    assert start == datetime(2026, 10, 6, 18, 30, tzinfo=timezone.utc)
    assert end == datetime(2026, 10, 7, 18, 30, tzinfo=timezone.utc)
    assert svc._gdelt_compact(start) == "20261006183000"


def test_mention_dates_use_ist_day(monkeypatch):
    class _Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, *a): pass
        def fetchall(self):
            return [{"mentionidentifier": "u1", "mentiontimedate": "20261006200000"}]

    class _Conn:
        read_only = False
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def cursor(self): return _Cur()

    monkeypatch.setenv("S2_PG_DSN", "x")
    monkeypatch.setattr(svc.psycopg, "connect", lambda *a, **k: _Conn())
    assert svc._resolve_mention_dates(["u1"]) == {"u1": "2026-10-07"}


# --- dateline parsing --------------------------------------------------------------------------

def test_dateline_rejects_impossible_dates_and_prose():
    assert svc._extract_dateline("New Delhi, Feb 30, 2026: something") is None
    assert svc._extract_dateline("they may 5 times refuse") is None
    assert svc._extract_dateline("New Delhi, Oct 3, 2026 (PTI)") == "2026-10-03"
    assert svc._extract_dateline("SRINAGAR, MAY 5, 2026") == "2026-05-05"


def test_yearless_dateline_never_in_the_future(monkeypatch):
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 1, 5, 9, 0, tzinfo=tz)

    monkeypatch.setattr(svc, "datetime", _FixedDatetime)
    assert svc._extract_dateline("Jammu, Dec 28: police said") == "2026-12-28"


# --- keywords, headline de-dup ---------------------------------------------------------------

def test_split_keywords_only_separators_is_empty():
    assert svc._split_keywords(" , ,") == []
    assert svc._split_keywords("India, india ,China") == ["India", "China"]


def test_headline_key_collapses_syndicated_copies():
    a = "“India will be world's No.1 economy by 2047”: CM Naidu at Summit"
    b = '"India will be world\'s No.1 economy by 2047": CM Naidu at Summit - Beijing Bulletin'
    assert svc._headline_key(a) == svc._headline_key(b)
    assert svc._headline_key("Pakistan's ranking improves | The Express Tribune") == \
        svc._headline_key("Pakistan's ranking improves")


# --- API schema --------------------------------------------------------------------------------

def test_published_time_survives_response_models():
    event = SummarizeEventOut(id="1", headline="h", snippet="s", url="u", score=0.5,
                              published_time="2026-10-07T01:00:00+00:00")
    assert event.model_dump()["published_time"] == "2026-10-07T01:00:00+00:00"
    source = SummarizeSourceOut(url="u", headline="h", source_table="t", published_time="x")
    assert source.model_dump()["published_time"] == "x"


# --- email -------------------------------------------------------------------------------------

def test_summary_html_escapes_markup_and_flattens_links():
    out = emailer._summary_html(
        'Hi <img src=x onerror=alert(1)> [click](http://evil.example) see #2 & **bold**'
    )
    assert "<img" not in out
    assert "&lt;img" in out
    assert 'href="http://evil.example"' not in out
    assert "click (http://evil.example)" in out
    assert 'href="#source-2"' in out
    assert "<strong>bold</strong>" in out


def test_smtp_error_classification():
    quota = smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded.")
    assert emailer._classify_smtp_error(quota) == "quota"
    assert emailer._classify_smtp_error(smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")) == "auth"
    assert emailer._classify_smtp_error(smtplib.SMTPServerDisconnected("Connection unexpectedly closed")) == "transient"


def test_quota_pause_blocks_sends_without_connecting(monkeypatch):
    monkeypatch.setenv("SMTP_USER", "sender@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "pw")
    connects = []

    class _Boom:
        def __init__(self, *a, **k):
            connects.append(1)
            raise smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded.")

    monkeypatch.setattr(emailer.smtplib, "SMTP_SSL", _Boom)
    monkeypatch.setattr(emailer, "_quota_blocked_until", None)
    with pytest.raises(emailer.EmailError) as first:
        emailer._send(to_emails=["sharanraj3012@gmail.com"], subject="s", plain_text="p", html="h")
    assert first.value.kind == "quota"
    with pytest.raises(emailer.EmailError) as second:
        emailer._send(to_emails=["sharanraj3012@gmail.com"], subject="s", plain_text="p", html="h")
    assert second.value.kind == "quota"
    assert len(connects) == 1  # second attempt never reached the server
    monkeypatch.setattr(emailer, "_quota_blocked_until", None)


def test_alert_email_window_uses_session_timezone():
    assert emailer._to_ist("2026-10-07T00:00:00+00:00") == "07/10/2026 05:30 IST"
    label = emailer._to_ist("2026-10-07T00:00:00+00:00", "Europe/London")
    assert label.startswith("07/10/2026 01:00")


# --- validation --------------------------------------------------------------------------------

@pytest.mark.parametrize("tz", ["IST", "asia/kolkata", "UTC+5:30"])
def test_invalid_timezones_rejected_everywhere(tz):
    with pytest.raises(ValidationError):
        DigestSettingsIn(keyword="k", to_emails=["sharanraj3012@gmail.com"], send_time="07:00", timezone=tz)
    with pytest.raises(ValidationError):
        AlertSessionIn(name="n", interval_hours=6, recipients=["sharanraj3012@gmail.com"], timezone=tz)
    with pytest.raises(ValidationError):
        AlertSessionPatch(timezone=tz)


def test_patch_rejects_explicit_null_for_required_fields():
    with pytest.raises(ValidationError):
        AlertSessionPatch(recipients=None)
    with pytest.raises(ValidationError):
        AlertSessionPatch(name=None)
    # Omitting is fine, and switching schedule type by nulling the other is fine.
    assert AlertSessionPatch(keywords="x").model_dump(exclude_unset=True) == {"keywords": "x"}
    AlertSessionPatch(interval_hours=None, custom_times=["09:00"])
    with pytest.raises(ValidationError):
        AlertSessionPatch(interval_hours=None, custom_times=None)


def test_day_tz_is_ist_by_default():
    assert svc._DAY_TZ.key == os.environ.get("SUMMARIZER_DAY_TZ", "Asia/Kolkata")


# --- reranker robustness -----------------------------------------------------------------------

class _HTTP400(Exception):
    class response:  # noqa: N801 - mimics requests.HTTPError.response
        status_code = 400


class _FakeReranker:
    """Rejects (like the real 512-token server) any batch containing a document over `limit`
    characters; otherwise scores by whether the query word appears."""

    def __init__(self, limit=300):
        self.limit = limit
        self.calls = 0

    def rerank(self, query, documents):
        self.calls += 1
        if any(len(d) > self.limit for d in documents):
            try:
                raise _HTTP400()
            except _HTTP400 as cause:
                raise svc.ExternalServiceError("reranker request failed") from cause
        return [0.9 if query.lower() in d.lower() else 0.01 for d in documents]


def test_rerank_text_caps_cjk_harder():
    assert len(svc._rerank_text("a" * 5000)) == svc._RERANK_DOC_CHAR_CAP
    assert len(svc._rerank_text("莫奈的下午" * 400)) == svc._RERANK_DOC_CHAR_CAP // 3


def test_one_oversized_document_no_longer_sinks_the_batch():
    rr = _FakeReranker(limit=300)
    docs = ["war news"] * 10 + ["war " + "x" * 400] + ["sports"] * 5
    scores = svc._rerank_scores(rr, "war", docs)
    assert len(scores) == 16
    assert scores[:10] == [0.9] * 10 and scores[-5:] == [0.01] * 5
    assert scores[10] == 0.9  # retried at half length, still scored


def test_other_reranker_failures_are_not_retried():
    class _Down:
        calls = 0

        def rerank(self, q, d):
            _Down.calls += 1
            raise svc.ExternalServiceError("connection refused")

    with pytest.raises(svc.ExternalServiceError):
        svc._rerank_scores(_Down(), "war", ["a"] * 50)
    assert _Down.calls == 1


# --- complete data mode ------------------------------------------------------------------------

def _os_hit(aid, title, content, url=None, named=("0",), score=1.0, index="full-articles-000001"):
    url = url or f"https://example.com/{aid}"
    return {
        "_index": index, "_id": f"scraped_articles-{aid}", "_score": score,
        "matched_queries": list(named),
        "_source": {"article_id": aid, "source_table": "scraped_articles", "url": url, "title": title,
                    "content": content, "content_hash": f"h{aid}", "source_domain": "example.com",
                    "published_at": "2026-10-06T10:00:00+05:30"},
    }


@pytest.fixture
def complete_env(monkeypatch):
    sent_bodies = []
    hits = [
        _os_hit(1, "Houthis strike Saudi airport", "war in yemen", named=("0",), score=9),
        _os_hit(1, "Houthis strike Saudi airport", "war in yemen", named=("0",), score=9,
                index="full-articles-000002"),                         # same doc, other index
        _os_hit(2, "Award ceremony", "a software award", named=("0",), score=3),   # matched, irrelevant
        _os_hit(3, "Houthis strike Saudi airport - Other Site", "war in yemen", named=("0",), score=8,
                url="https://other.example/3"),                       # syndicated copy
        _os_hit(4, "Old war story", "war", named=("0",), score=5),
    ]
    hits[4]["_source"]["published_at"] = "2026-09-01T10:00:00+05:30"   # out of date range

    class _Resp:
        def raise_for_status(self): pass
        def json(self): return {"hits": {"hits": hits}}

    monkeypatch.setattr(svc._session, "post", lambda url, json=None, **k: sent_bodies.append(json) or _Resp())
    monkeypatch.setattr(svc, "_resolve_event_dates", lambda ids: {})
    monkeypatch.setattr(svc, "_resolve_mention_dates", lambda urls: {})
    monkeypatch.setattr(svc, "_resolve_event_times", lambda ids: {})
    monkeypatch.setattr(svc, "_resolve_mention_times", lambda urls: {})

    class _Rel:
        def rerank(self, q, docs):
            return [0.95 if "houthis" in d.lower() else 0.02 for d in docs]

    monkeypatch.setattr(svc, "_get_reranker", lambda: _Rel())
    return sent_bodies


def test_complete_mode_keeps_only_relevant_dated_unique_sources(complete_env):
    sources, complete, _hits = svc._complete_relevant_sources(
        [{"label": "war", "bm25": "war", "dense": "war", "bm25_terms": ["war"]}], [1, 2, 3, 4], svc._gdelt_metadata_filters([], ["19"], []),
        date_from="2026-10-06", date_to="2026-10-06",
    )
    assert complete is True
    assert [s["url"] for s in sources] == ["https://example.com/1"]
    assert sources[0]["score"] == 0.95 and sources[0]["matched_keywords"] == ["war"]
    body = complete_env[0]["query"]["bool"]
    # whole-word phrase matching on the server, and the GDELT filters are applied
    assert body["should"][0]["bool"]["should"][0]["multi_match"]["type"] == "phrase"
    assert {"terms": {"gdelt.event_root_code": ["19"]}} in body["filter"]


def test_complete_mode_reranker_down_is_flagged_incomplete(complete_env, monkeypatch):
    class _Down:
        def rerank(self, q, d):
            raise svc.ExternalServiceError("down")

    monkeypatch.setattr(svc, "_get_reranker", lambda: _Down())
    sources, complete, _hits = svc._complete_relevant_sources(
        [{"label": "war", "bm25": "war", "dense": "war", "bm25_terms": ["war"]}], [1, 2, 3, 4], {}, date_from="2026-10-06", date_to="2026-10-06",
    )
    assert complete is False
    assert all(s["score"] is None for s in sources)


# --- daily digest ticker -------------------------------------------------------------------------

from summarizer_backend.services import scheduler as digest_scheduler  # noqa: E402


def _digest(**kw):
    base = {"user_id": 43, "enabled": True, "send_time": "19:45", "timezone": "Asia/Kolkata"}
    base.update(kw)
    return base


def test_digest_due_after_send_time_from_saved_settings(monkeypatch):
    monkeypatch.setattr(digest_scheduler.digest_store, "today_attempts", lambda u, d: (False, 0, None))
    ist = ZoneInfo("Asia/Kolkata")
    assert not digest_scheduler._is_due(_digest(), datetime(2026, 10, 7, 19, 44, tzinfo=ist))
    assert digest_scheduler._is_due(_digest(), datetime(2026, 10, 7, 19, 45, 30, tzinfo=ist))
    assert digest_scheduler._is_due(_digest(), datetime(2026, 10, 7, 23, 0, tzinfo=ist))   # catch-up
    assert not digest_scheduler._is_due(_digest(enabled=False), datetime(2026, 10, 7, 19, 46, tzinfo=ist))


def test_digest_not_resent_and_failed_retries_spaced(monkeypatch):
    ist = ZoneInfo("Asia/Kolkata")
    now = datetime(2026, 10, 7, 20, 0, tzinfo=ist)
    monkeypatch.setattr(digest_scheduler.digest_store, "today_attempts", lambda u, d: (True, 0, None))
    assert not digest_scheduler._is_due(_digest(), now)                       # already sent today
    last = now.astimezone(timezone.utc) - digest_scheduler._RETRY_GAP / 2
    monkeypatch.setattr(digest_scheduler.digest_store, "today_attempts", lambda u, d: (False, 1, last))
    assert not digest_scheduler._is_due(_digest(), now)                       # retry too soon
    monkeypatch.setattr(digest_scheduler.digest_store, "today_attempts", lambda u, d: (False, 3, None))
    assert not digest_scheduler._is_due(_digest(), now)                       # gave up for today


def test_tick_runs_only_due_users(monkeypatch):
    ran = []
    monkeypatch.setattr(digest_scheduler.digest_store, "list_all_settings",
                        lambda: [_digest(user_id=1, send_time="00:00"), _digest(user_id=2, send_time="23:59")])
    monkeypatch.setattr(digest_scheduler, "_is_due", lambda s, now: s["send_time"] == "00:00")
    monkeypatch.setattr(digest_scheduler, "_run_digest_job", lambda uid, **k: ran.append(uid))

    class _Inline:  # run submitted work immediately
        def submit(self, fn, *a):
            fn(*a)

    monkeypatch.setattr(digest_scheduler, "_pool", _Inline())
    digest_scheduler._tick()
    assert ran == [1]
    assert digest_scheduler._in_flight == set()  # released after the run


def test_alert_ticker_submits_only_due_sessions_once(monkeypatch):
    from summarizer_backend.services import alert_session_scheduler as ast_sched
    ist = ZoneInfo("Asia/Kolkata")
    now = datetime.now(timezone.utc)
    due = {"id": 1, "timezone": "Asia/Kolkata", "custom_times": ["00:00"], "interval_hours": None,
           "last_window_end": now - timedelta(days=2)}
    not_due = {"id": 2, "timezone": "Asia/Kolkata", "custom_times": ["00:00"], "interval_hours": None,
               "last_window_end": now.astimezone(ist)}
    monkeypatch.setattr(ast_sched.store, "list_active_sessions", lambda: [due, not_due])
    monkeypatch.setattr(ast_sched, "_ensure_schema", lambda: True)    # the tick ensures the schema first; not in a unit test
    submitted = []

    class _Hold:  # keep work "in flight"
        def submit(self, fn, session):
            submitted.append(session["id"])

    monkeypatch.setattr(ast_sched, "_pool", _Hold())
    monkeypatch.setattr(ast_sched, "_tick_count", 0)
    monkeypatch.setattr(ast_sched, "_in_flight", set())
    ast_sched._tick()
    ast_sched._tick()  # session 1 still in flight -> not submitted twice
    assert submitted == [1]


def test_send_test_now_ignores_time_enabled_and_already_sent(monkeypatch):
    from contextlib import contextmanager
    calls = []

    @contextmanager
    def free_lock(uid):
        yield True

    monkeypatch.setattr(digest_scheduler.digest_store, "digest_lock", free_lock)
    monkeypatch.setattr(digest_scheduler, "_run_digest_job_locked", lambda uid, force: calls.append(force) or {"status": "sent"})
    assert digest_scheduler.run_now(43) == {"status": "sent"}
    assert calls == [True]


def test_send_test_now_reports_busy(monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def held(uid):
        yield False

    monkeypatch.setattr(digest_scheduler.digest_store, "digest_lock", held)
    with pytest.raises(digest_scheduler.DigestBusyError):
        digest_scheduler.run_now(43)



# --- summary covers every relevant article ------------------------------------------------------

def _hit(i, heading=None, text="body text"):
    return svc.SearchHit(doc_id=f"d{i}", article_id=i, sourceurl=f"https://ex.com/{i}", content_hash="h",
                         source_domain="ex.com", heading=heading or f"Distinct headline number {i} here",
                         chunk_text=text, score=1.0, source={})


def test_prompt_includes_every_article_and_fits_budget(monkeypatch):
    monkeypatch.setattr(svc, "_SUMMARY_PROMPT_CHAR_BUDGET", 20000)
    hits = [_hit(i, text="x" * 2000) for i in range(150)]
    prompt = svc._build_summary_prompt("kw", "2026-10-06", "2026-10-06", hits, {})
    assert "150. [kw]" in prompt and "151." not in prompt
    assert len(prompt) < 20000 + 150 * 60  # snippets shrunk to fit


def test_search_summarizes_beyond_limit_and_numbers_consistently(monkeypatch):
    hits = [_hit(i) for i in range(30)]
    scores = {h.doc_id: 0.9 - i * 0.02 for i, h in enumerate(hits)}   # 0.9 .. 0.32 (all >= 0.3)
    hits.append(_hit(99, heading="Barely relevant item with low score"))
    scores["d99"] = 0.1

    class _Backend:
        def bm25_search(self, term, filters, size, prefilter_article_ids=None):
            return hits

    prompts = []

    class _LLM:
        def generate(self, messages):
            prompts.append(messages[1]["content"])
            return type("R", (), {"content": "summary (see #25)"})()

    monkeypatch.setattr(svc, "_get_backend", lambda: _Backend())
    monkeypatch.setattr(svc, "_vector_search_enabled", lambda: False)
    monkeypatch.setattr(svc, "_date_scoped_article_ids", lambda a, b, window=None: None)
    monkeypatch.setattr(svc, "_resolve_event_dates", lambda ids: {})
    monkeypatch.setattr(svc, "_resolve_mention_dates", lambda urls: {})
    monkeypatch.setattr(svc, "_resolve_event_times", lambda ids: {})
    monkeypatch.setattr(svc, "_resolve_mention_times", lambda urls: {})
    monkeypatch.setattr(svc, "_resolve_hit_date", lambda h, e, m: "2026-10-06")
    monkeypatch.setattr(svc, "_get_reranker", lambda: object())
    monkeypatch.setattr(svc, "_rerank_all", lambda rr, mt, hs, rq=None, cancel=None: dict(scores))
    monkeypatch.setattr(svc, "make_llm_client", lambda **k: _LLM())

    res = svc.search_and_summarize("kw", "2026-10-06", "2026-10-06", limit=20)
    assert len(res["events"]) == 20
    assert len(res["summary_sources"]) == 30          # all >= 0.3, the 0.1 one excluded
    assert res["summary_sources"][:20] == res["events"]  # #1..#20 are the cards
    assert "30. [kw]" in prompts[0] and "31." not in prompts[0]


def test_digest_done_check_is_relative_to_todays_send_time(monkeypatch):
    """Sent at 11:16, time then changed to 12:02: the 12:02 digest must still go out -- the
    'already sent' check looks only at runs since today's send time."""
    seen = {}

    def attempts(user_id, since):
        seen["since"] = since
        sent_at_1116 = datetime(2026, 10, 8, 11, 16, tzinfo=ZoneInfo("Asia/Kolkata"))
        return (sent_at_1116 >= since, 0, None)

    monkeypatch.setattr(digest_scheduler.digest_store, "today_attempts", attempts)
    ist = ZoneInfo("Asia/Kolkata")
    assert digest_scheduler._is_due(_digest(send_time="12:02"), datetime(2026, 10, 8, 12, 3, tzinfo=ist))
    assert seen["since"] == datetime(2026, 10, 8, 12, 2, tzinfo=ist)
    # An 11:00 send time was already covered by the 11:16 run -> not due again.
    assert not digest_scheduler._is_due(_digest(send_time="11:00"), datetime(2026, 10, 8, 12, 3, tzinfo=ist))
