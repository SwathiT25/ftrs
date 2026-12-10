"""The News "Source" filter: normalisation, the SATP lane's matching and dating, the prefilter switches, the schemas and the
alert session plumbing. Offline: no database, no OpenSearch."""

import inspect
import os
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from summarizer_backend.services import satp_lane, sources as sf  # noqa: E402
from summarizer_backend.services import summarizer_service as svc  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")


# ---- sources.py -------------------------------------------------------------------------------------------------

def test_normalize_collapses_the_ways_of_saying_all():
    assert sf.normalize_sources(None) == ["all"]
    assert sf.normalize_sources([]) == ["all"]
    assert sf.normalize_sources(["all"]) == ["all"]
    assert sf.normalize_sources(["all", "satp"]) == ["all"]
    assert sf.normalize_sources(["trusted", "satp", "gdelt"]) == ["all"]
    assert sf.normalize_sources(["GDELT ", "gdelt"]) == ["gdelt"]


def test_normalize_keeps_a_subset_in_a_fixed_order():
    assert sf.normalize_sources(["trusted", "satp"]) == ["satp", "trusted"]
    assert sf.normalize_sources(["trusted"]) == ["trusted"]


def test_normalize_rejects_an_unknown_source():
    with pytest.raises(ValueError):
        sf.normalize_sources(["gdelt", "twitter"])


def test_effective_sources_expands_all():
    assert sf.effective_sources(["all"]) == frozenset({"gdelt", "satp", "trusted"})
    assert sf.effective_sources(["satp"]) == frozenset({"satp"})


def test_source_kind_from_the_source_table():
    assert sf.source_kind("scraped_articles") == "gdelt"
    assert sf.source_kind("scraped_articles_trusted") == "trusted"
    assert sf.source_kind("satp_incidents") == "satp"
    assert sf.source_kind(None) == "gdelt"


def test_the_index_is_restricted_only_when_exactly_one_index_family_is_chosen():
    assert sf.os_source_tables(frozenset({"gdelt"})) == ["scraped_articles"]
    assert sf.os_source_tables(frozenset({"trusted", "satp"})) == ["scraped_articles_trusted"]
    assert sf.os_source_tables(frozenset({"gdelt", "trusted"})) == []
    assert sf.os_source_tables(frozenset({"satp"})) == []          # SATP only: the index is not searched at all


def test_satp_countries_map_from_fips_and_ignore_codes_satp_does_not_cover():
    assert sf.satp_country_patterns(None) is None
    assert sf.satp_country_patterns([]) is None
    names, likes = sf.satp_country_patterns(["IN", "pk"])
    assert names == ["India", "Pakistan"] and "India - %" in likes
    assert sf.satp_country_patterns(["FR"]) == ([], [])             # nothing in SATP can match France


# ---- satp_lane.py -----------------------------------------------------------------------------------------------

TABLE = satp_lane.TABLES[0]                                          # satp_incidents


def _row(i, day, text, country="Pakistan", url="https://www.satp.org/terrorist-activity/pakistan-Oct-2026", title=None):
    return {"id": i, "date": day, "text": text, "country": country, "url": url, "title": title}


def _q(label, *terms):
    return {"label": label, "bm25_terms": list(terms) or [label]}


def test_rows_become_hits_only_when_a_query_term_occurs_in_the_text():
    rows = [_row(1, date(2026, 10, 31), "Police killed two terrorists in an operation."),
            _row(2, date(2026, 10, 31), "A bridge was inaugurated.")]
    out = satp_lane.rows_to_hits(TABLE, rows, [_q("terrorists")], tz=IST)
    assert [h.doc_id for h, *_ in out] == ["satp_incidents-1"]
    hit, labels, day, stamp = out[0]
    assert labels == ["terrorists"] and day == "2026-10-31" and stamp.startswith("2026-10-31T00:00:00")
    assert hit.source_table == "satp_incidents" and hit.source_domain == "www.satp.org"


def test_every_record_gets_its_own_url_although_satp_rows_share_a_page():
    rows = [_row(1, date(2026, 10, 31), "attack one"), _row(2, date(2026, 10, 31), "attack two")]
    urls = [h.sourceurl for h, *_ in satp_lane.rows_to_hits(TABLE, rows, [_q("attack")], tz=IST)]
    assert len(set(urls)) == 2 and all(u.startswith("https://www.satp.org/") and "#incident-" in u for u in urls)


def test_a_delivered_record_is_not_returned_again():
    rows = [_row(1, date(2026, 10, 31), "attack one"), _row(2, date(2026, 10, 31), "attack two")]
    first = satp_lane.rows_to_hits(TABLE, rows, [_q("attack")], tz=IST)
    delivered = frozenset({first[0][0].sourceurl})
    again = satp_lane.rows_to_hits(TABLE, rows, [_q("attack")], tz=IST, exclude_urls=delivered)
    assert [h.doc_id for h, *_ in again] == [first[1][0].doc_id]


def test_rows_without_a_date_are_never_used():
    rows = [_row(1, None, "attack"), _row(2, date(2026, 10, 31), "attack")]
    assert [h.doc_id for h, *_ in satp_lane.rows_to_hits(TABLE, rows, [_q("attack")], tz=IST)] == ["satp_incidents-2"]


def test_an_incident_heading_is_its_first_sentence_and_an_update_keeps_its_headline():
    inc = satp_lane.rows_to_hits(TABLE, [_row(1, date(2026, 10, 31), "Two killed in Quetta. More details followed.")],
                                 [_q("quetta")], tz=IST)[0][0]
    assert inc.heading == "Two killed in Quetta."
    upd_table = satp_lane.TABLES[1]
    upd = satp_lane.rows_to_hits(upd_table, [_row(9, date(2026, 11, 2), "summary text about quetta", title="PICSS report")],
                                 [_q("quetta")], tz=IST)[0][0]
    assert upd.heading == "PICSS report" and "#update-9" in upd.sourceurl


def test_published_time_without_a_window_is_the_day_start_in_the_day_zone():
    assert satp_lane.published_time(date(2026, 10, 31), IST, None).startswith("2026-10-31T00:00:00+05:30")


def test_published_time_inside_an_alert_window_is_clamped_into_it_and_dropped_when_the_day_is_outside():
    w0 = datetime(2026, 10, 31, 6, 0, tzinfo=IST)
    w1 = w0 + timedelta(hours=6)
    stamp = satp_lane.published_time(date(2026, 10, 31), IST, (w0, w1))
    assert w0 <= datetime.fromisoformat(stamp) < w1                  # the exact [start, end) cut still admits it
    assert satp_lane.published_time(date(2026, 10, 30), IST, (w0, w1)) is None
    assert satp_lane.published_time(date(2026, 11, 1), IST, (w0, w1)) is None


def test_the_alert_runners_window_filter_keeps_a_satp_event():
    from summarizer_backend.services import alert_session_runner as runner
    w0 = datetime(2026, 10, 31, 6, 0, tzinfo=IST)
    w1 = w0 + timedelta(hours=6)
    stamp = satp_lane.published_time(date(2026, 10, 31), IST, (w0, w1))
    result = {"events": [{"url": "u", "published_time": stamp}], "summary_sources": [{"url": "u", "published_time": stamp}],
              "summary": "s"}
    kept = runner._filter_to_window(result, w0.astimezone(timezone.utc), w1.astimezone(timezone.utc), limit=10)
    assert kept["count"] == 1


def test_no_database_is_read_for_a_country_satp_does_not_cover(monkeypatch):
    called = []
    monkeypatch.setattr(satp_lane, "_fetch_rows", lambda *a, **k: called.append(a) or [])
    assert satp_lane.search([_q("attack")], "2026-10-31", "2026-10-31", tz=IST, country_codes=["FR"]) == []


def test_one_failing_satp_table_does_not_fail_the_search(monkeypatch):
    def fetch(table, *a, **k):
        if table.name == "satp_incidents":
            raise RuntimeError("db down")
        return [_row(5, date(2026, 11, 1), "attack here")] if table.name == "satp_terrorism_updates" else []
    monkeypatch.setattr(satp_lane, "_fetch_rows", fetch)
    out = satp_lane.search([_q("attack")], "2026-11-01", "2026-11-01", tz=IST)
    assert [h.doc_id for h, *_ in out] == ["satp_terrorism_updates-5"]


def test_only_dated_satp_tables_are_read():
    assert {t.name for t in satp_lane.TABLES} == {"satp_incidents", "satp_terrorism_updates", "satp_second_sight_articles"}
    assert not any("document" in t.name or "assessment" in t.name or "militant" in t.name for t in satp_lane.TABLES)


# ---- search_and_summarize wiring ---------------------------------------------------------------------------------

def test_search_and_summarize_takes_sources_and_exclude_urls_keyword_only_defaulting_to_the_legacy_behaviour():
    params = inspect.signature(svc.search_and_summarize).parameters
    assert params["sources"].kind is inspect.Parameter.KEYWORD_ONLY and params["sources"].default is None
    assert params["exclude_urls"].default == frozenset()
    src = inspect.getsource(svc.search_and_summarize)
    assert 'frozenset({"gdelt", "trusted"}) if sources is None' in src        # callers that send nothing never get SATP


def test_the_prefilter_skips_the_gdelt_scan_and_the_trusted_lookup_when_not_selected(monkeypatch):
    calls = {"pg": 0, "trusted": 0}

    class Boom:
        def __init__(self, *a, **k):
            calls["pg"] += 1
            raise AssertionError("raw.gdelt_events must not be scanned")

    monkeypatch.setenv("S2_PG_DSN", "postgresql://x")
    monkeypatch.setattr(svc.psycopg, "connect", Boom)
    monkeypatch.setattr(svc, "_trusted_article_ids_in_range", lambda *a, **k: calls.__setitem__("trusted", calls["trusted"] + 1) or {7, 8})
    ids = svc._date_scoped_article_ids("2026-11-01", "2026-11-01", include_gdelt=False, include_trusted=True)
    assert sorted(ids) == [7, 8] and calls == {"pg": 0, "trusted": 1}
    assert svc._date_scoped_article_ids("2026-11-01", "2026-11-01", include_gdelt=False, include_trusted=False) == []


def test_trusted_dates_from_postgres_override_the_index_value(monkeypatch):
    from summarizer_backend._vendor.retrieval import SearchHit
    def mk(aid, table, published):
        return SearchHit(doc_id=f"{table}-{aid}", article_id=aid, sourceurl=f"u{aid}", content_hash="h", source_domain="d",
                         heading="t", chunk_text="x", score=0.0, source={"published_at": published}, source_table=table)
    trusted, gdelt = mk(1, "scraped_articles_trusted", "2026-09-01T15:08:25+05:30"), mk(2, "scraped_articles", None)
    monkeypatch.setattr(svc, "_trusted_published_dates",
                        lambda ids: {1: datetime(2026, 11, 2, 7, 30, tzinfo=timezone.utc)} if ids == {1} else {})
    svc._apply_trusted_dates([trusted, gdelt])
    assert trusted.source["published_at"].startswith("2026-11-02T07:30")
    assert gdelt.source["published_at"] is None                                # only trusted hits are touched


def test_a_failing_trusted_date_lookup_keeps_the_index_value(monkeypatch):
    from summarizer_backend._vendor.retrieval import SearchHit
    hit = SearchHit(doc_id="t-1", article_id=1, sourceurl="u", content_hash="h", source_domain="d", heading="t",
                    chunk_text="x", score=0.0, source={"published_at": "2026-10-01T00:00:00+05:30"},
                    source_table="scraped_articles_trusted")
    def boom(ids):
        raise RuntimeError("down")
    monkeypatch.setattr(svc, "_trusted_published_dates", boom)
    svc._apply_trusted_dates([hit])
    assert hit.source["published_at"] == "2026-10-01T00:00:00+05:30"


# ---- schemas and the alert session plumbing ----------------------------------------------------------------------

def test_summarize_request_defaults_to_all_and_normalises():
    from summarizer_backend.schemas.summarizer import SummarizeRequest
    base = dict(keyword="x", date_from="2026-11-01", date_to="2026-11-01")
    assert SummarizeRequest(**base).sources == ["all"]
    assert SummarizeRequest(**base, sources=[]).sources == ["all"]
    assert SummarizeRequest(**base, sources=["trusted", "satp"]).sources == ["satp", "trusted"]
    with pytest.raises(ValueError):
        SummarizeRequest(**base, sources=["nope"])


def test_alert_session_models_carry_sources():
    from summarizer_backend.schemas.alert_sessions import AlertSessionIn, AlertSessionPatch
    body = dict(name="n", keywords="k", interval_hours=12, recipients=["a@b.co"])
    assert AlertSessionIn(**body).sources == ["all"]
    assert AlertSessionIn(**body, sources=["gdelt", "satp", "trusted"]).sources == ["all"]
    assert AlertSessionIn(**body, sources=["satp"]).sources == ["satp"]
    assert AlertSessionPatch().sources is None and AlertSessionPatch(sources=["trusted"]).sources == ["trusted"]


def test_the_run_snapshot_records_the_sources():
    from summarizer_backend.services import alert_session_runner as runner
    session = {"name": "n", "interval_hours": 12, "timezone": "Asia/Kolkata", "sources": ["satp", "trusted"]}
    assert runner._build_config_snapshot(session, set(), {})["sources"] == ["satp", "trusted"]
    assert runner._build_config_snapshot({**session, "sources": None}, set(), {})["sources"] == ["all"]


def test_a_session_without_source_rows_reads_as_all():
    from summarizer_backend.services import alert_session_store as store
    assert store._with_default_sources({"sources": []})["sources"] == ["all"]
    assert store._with_default_sources({"sources": ["satp"]})["sources"] == ["satp"]
    assert ("sources", "alert_session_sources", "source") in store._JOIN_LISTS


def test_the_runner_passes_the_sessions_sources_and_the_delivered_satp_urls():
    from summarizer_backend.services import alert_session_runner as runner
    src = inspect.getsource(runner._search_window)
    assert "sources=sources" in src and "exclude_urls=delivered_satp" in src


def test_the_second_sight_table_has_no_country_column_so_it_is_not_read_when_countries_are_chosen():
    second = satp_lane.TABLES[2]
    assert second.country_col is None
    assert satp_lane._fetch_rows(second, "2026-10-01", "2026-10-31", ["IN"]) == []      # returns before any database access
