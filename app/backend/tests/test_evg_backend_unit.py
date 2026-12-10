"""EVG read API: offline tests (no database). service.q / horizon are monkeypatched with canned rows, so the real SQL-building and
folding code runs. Also asserts the module is read-only and importable without any configuration."""
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from evg_backend import config, service


@pytest.fixture(autouse=True)
def _clear_cache(monkeypatch):
    service._cache.clear()
    service._run_id_cache.update(t=0.0, v=None)
    monkeypatch.setattr(service, "last_run_id", lambda: 7)
    yield
    service._cache.clear()


H = datetime(2026, 11, 24, 18, 0, tzinfo=timezone.utc)


def test_module_is_importable_without_config_and_dsn_fails_late(monkeypatch):
    for k in ("NEWS_PG_HOST", "NEWS_PG_PORT", "NEWS_PG_USER", "NEWS_PG_PASSWORD", "NEWS_PG_DBNAME"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(config.ConfigError):
        config.dsn()


def test_service_never_writes():
    src = Path(service.__file__).read_text()
    sql_strings = re.findall(r'"([^"\n]*(?:select|from)[^"\n]*)"', src, flags=re.I)
    assert sql_strings
    for s in sql_strings:
        assert not re.search(r"\b(insert|update|delete|drop|alter|truncate|create)\b", s, flags=re.I), s
    assert "default_transaction_read_only=on" in src


def test_dev_noauth_is_off_by_default(monkeypatch):
    monkeypatch.delenv("EVG_DEV_NOAUTH", raising=False)
    assert config.dev_noauth() is False
    monkeypatch.setenv("EVG_DEV_NOAUTH", "1")
    assert config.dev_noauth() is True


def test_event_where_applies_every_filter(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    where, args = service._event_where({"hours": ["24"], "domain": ["D01,D02"], "lane": ["satp"], "min_level": ["3"], "country": ["IN"],
                                         "hide_low_time": ["1"], "approx": ["0"], "south": ["5"], "west": ["60"], "north": ["35"], "east": ["95"], "q": ["attack"]})
    assert "e.status='open'" in where
    assert "last_seen >=" in where and "primary_domain = any" in where and "lane_mix ?" in where
    assert "sev_level" in where and "country = any" in where and "time_conf <> 'low'" in where and "loc_level = 'point'" in where
    assert "e.lat between" in where and "ilike" in where
    assert args[:2] == [H, 24]
    assert ["D01", "D02"] in args and "satp" in args and ["IN"] in args
    assert "%attack%" in args


def test_all_lanes_means_no_lane_filter(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    where, _ = service._event_where({"lane": ["gdelt,trusted,satp"]})
    assert "lane_mix" not in where


def test_tier_of_levels():
    assert [service.tier_of(x) for x in ("1", "2", "3", "4", "5", None, "x")] == ["green", "green", "yellow", "red", "red", "none", "none"]


def _rows():
    mk = lambda eid, lvl, lat, lon, loc_level, n=2: {  # noqa: E731
        "event_id": eid, "headline": eid, "lat": lat, "lon": lon, "loc_level": loc_level, "loc_name": "X", "country": "IN", "primary_domain": "D01",
        "n_items": n, "n_articles": n, "n_sources": 1, "sev_s": 50.0 + int(lvl), "sev_level": lvl, "last_seen": H, "updated_at": H, "time_conf": "good",
        "lane_mix": {"gdelt": n}, "loc_source": "gazetteer"}
    return [mk("e1", "5", 10.0, 20.0, "point"), mk("e2", "1", 10.0, 20.0, "country"), mk("e3", "3", 50.0, 100.0, "admin1")]


def test_map_cells_are_non_compensatory_and_count_events(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    monkeypatch.setattr(service, "q", lambda sql, args=None: _rows())
    monkeypatch.setattr(service, "one", lambda sql, args=None: {"n": 3, "unlocated": 1, "approx": 2})
    out = service.api_map({"zoom": ["5"]})
    assert out["level"] == 5 and out["cell_km"] > 300
    cells = sorted(out["cells"], key=lambda c: c["n"], reverse=True)
    big, small = cells[0], cells[1]
    assert big["n"] == 2 and big["critical_count"] == 1 and big["tier"] == "red"      # one critical event is not averaged away by the green one
    assert big["n_exact"] == 1 and big["n_approx"] == 1 and len(big["poly"]) == 4
    assert small["n"] == 1 and small["tier"] == "yellow"
    by_place = {(p["lat"], p["lon"]): p for p in out["points"]}
    assert by_place[(10.0, 20.0)]["approx"] is False and by_place[(10.0, 20.0)]["n"] == 2   # an exact event makes the place exact
    assert by_place[(50.0, 100.0)]["approx"] is True
    assert out["n_unlocated"] == 1 and out["n_approx"] == 2


def test_map_zoom_uses_the_s2_level_table(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    monkeypatch.setattr(service, "q", lambda sql, args=None: [])
    monkeypatch.setattr(service, "one", lambda sql, args=None: {"n": 0, "unlocated": 0, "approx": 0})
    assert [service.api_map({"zoom": [str(z)]})["level"] for z in (0, 2, 4, 9, 12, 15, 40)] == [2, 3, 4, 9, 12, 15, 15]


def test_map_viewport_box_is_sent_to_sql(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    seen = {}
    monkeypatch.setattr(service, "q", lambda sql, args=None: seen.update(sql=sql, args=args) or [])
    monkeypatch.setattr(service, "one", lambda sql, args=None: {"n": 0, "unlocated": 0, "approx": 0})
    service.api_map({"zoom": ["6"], "n": ["30"], "s": ["10"], "e": ["90"], "w": ["60"]})
    assert "e.lat between" in seen["sql"] and 8.0 in seen["args"] and 32.0 in seen["args"]     # padded by 2 degrees
    service._cache.clear()
    service.api_map({"zoom": ["6"], "n": ["30"], "s": ["10"], "e": ["-170"], "w": ["170"]})     # crosses the antimeridian
    assert "e.lon >= %s or e.lon <= %s" in seen["sql"]


def test_scope_kinds_and_params():
    assert service.scope_kind({}) == "world"
    assert service.scope_kind({"lat": ["1"], "lon": ["2"]}) == "location"
    full = {"ctoken": ["3754"], "clevel": ["6"], "cn": ["1"], "cs": ["0"], "ce": ["1"], "cw": ["0"]}
    assert service.scope_kind(full) == "cell"
    assert service.scope_kind({k: v for k, v in full.items() if k != "cw"}) == "world"     # the S2 grid's own pitfall: a half-sent scope must not scope silently
    assert service.scope_kind({"cell": ["3754"], "level": ["6"]}) == "world"                # S2's map/grid names mean nothing here


def test_cell_scope_keeps_only_places_inside_the_exact_cell(monkeypatch):
    from s2grid_backend import s2
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    tok = s2.cell_of(10.0, 20.0, 6).token
    inside, outside = (10.0, 20.0), (10.0, 24.0)            # same bbox query returns both; only one is in the S2 cell
    assert s2.cell_of(*outside, 6).token != tok
    monkeypatch.setattr(service, "q", lambda sql, args=None: [{"lat": inside[0], "lon": inside[1]}, {"lat": outside[0], "lon": outside[1]}])
    sql, args = service._scope_sql({"ctoken": [tok], "clevel": ["6"], "cn": ["12"], "cs": ["8"], "ce": ["26"], "cw": ["18"]})
    assert args == [[10.0], [20.0]] and "unnest" in sql
    monkeypatch.setattr(service, "q", lambda sql, args=None: [{"lat": outside[0], "lon": outside[1]}])
    assert service._scope_sql({"ctoken": [tok], "clevel": ["6"], "cn": ["12"], "cs": ["8"], "ce": ["26"], "cw": ["18"]}) == ("false", [])
    sql, args = service._scope_sql({"lat": ["10"], "lon": ["20"]})
    assert args == [10.0, 20.0]


def test_event_where_adds_scope_but_map_does_not(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    w_scoped, _ = service._event_where({"lat": ["10"], "lon": ["20"]})
    w_map, _ = service._event_where({"lat": ["10"], "lon": ["20"]}, scope=False)
    assert "e.lat = %s" in w_scoped and "e.lat = %s" not in w_map


def test_cache_is_keyed_by_run_id(monkeypatch):
    n = {"c": 0}

    def fn():
        n["c"] += 1
        return {"v": n["c"]}

    assert service.cached("x", {"a": ["1"]}, fn) == service.cached("x", {"a": ["1"]}, fn) == {"v": 1}
    monkeypatch.setattr(service, "last_run_id", lambda: 8)       # a new tick invalidates everything
    assert service.cached("x", {"a": ["1"]}, fn) == {"v": 2}


def test_events_clamps_limit(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    seen = {}

    def fake_q(sql, args=None):
        seen["sql"] = sql
        return []

    monkeypatch.setattr(service, "q", fake_q)
    monkeypatch.setattr(service, "one", lambda sql, args=None: {"n": 0})
    out = service.api_events({"limit": ["99999"], "sort": ["bogus"]})
    assert out["limit"] == service.MAX_EVENTS
    assert "order by e.last_seen desc" in seen["sql"]          # unknown sort falls back, never reaches SQL


def test_filters_carry_domain_names(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    monkeypatch.setattr(service, "q", lambda sql, args=None: [{"code": "D09", "n": 3}] if "primary_domain" in sql else [{"code": "IN", "n": 1}])
    out = service.api_filters({})
    assert out["domains"][0]["name"] == "Terrorism, Insurgency & Internal Security"
    assert len(service.DOMAIN_NAMES) == 10


def test_naive_datetimes_are_sent_as_utc():
    """`timestamp without time zone` columns hold UTC; without an offset a browser would read them in its own zone."""
    from fastapi.encoders import jsonable_encoder
    from evg_backend import main

    out = jsonable_encoder({"naive": datetime(2026, 11, 24, 18, 12, 57), "aware": datetime(2026, 11, 24, 18, 12, 57, tzinfo=timezone.utc)}, custom_encoder=main.JSON_ENCODERS)
    assert out["naive"] == "2026-11-24T18:12:57+00:00"
    assert out["aware"] == "2026-11-24T18:12:57+00:00"
    from datetime import timedelta
    ist = datetime(2026, 11, 24, 23, 42, 57, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert jsonable_encoder({"t": ist}, custom_encoder=main.JSON_ENCODERS)["t"] == "2026-11-24T23:42:57+05:30"


def test_host_of_names_the_outlet():
    assert service.host_of("https://www.dawn.com/news/1") == "dawn.com"
    assert service.host_of("http://asiabulletin.com:80/x?y=1") == "asiabulletin.com"
    assert service.host_of("https://news.cgtn.com/a") == "news.cgtn.com"
    assert service.host_of(None) == "unknown" and service.host_of("") == "unknown"


def test_outlets_by_run_reconstructs_each_runs_view():
    items = [dict(url="http://www.a.com/x/1", title="t1", run_id=1, event_time="2026-01-01"), dict(url="https://b.org/y", title="t2", run_id=1, event_time="2026-01-02"),
             dict(url="https://www.a.com/x/2", title="t3", run_id=2, event_time="2026-01-03"), dict(url="https://c.net/z", title=None, headline="h4", run_id=3, event_time="2026-01-04")]
    outlets, per_run = service.outlets_by_run(items, [1, 2, 3, 4])
    assert [(o["host"], o["n"], o["first_run"]) for o in outlets] == [("a.com", 2, 1), ("b.org", 1, 1), ("c.net", 1, 3)]
    assert {r: (v["n"], v["n_added"]) for r, v in per_run.items()} == {1: (2, 2), 2: (2, 1), 3: (3, 1), 4: (3, 0)}     # outlets known after the run / articles it added
    assert {r: v["articles"] for r, v in per_run.items()} == {1: 2, 2: 3, 3: 4, 4: 4}                                    # articles known after the run
    assert [a["url"] for a in per_run[2]["added"]] == ["https://www.a.com/x/2"] and per_run[3]["added"][0]["title"] == "h4"
    assert all(len(o["urls"]) <= 6 for o in outlets)


def test_first_listed_run_takes_the_articles_that_came_in_before_it_through_a_merge():
    items = [dict(article_id="A", url="https://a.com/1", run_id=1, event_time="1"), dict(article_id="B", url="https://b.org/1", run_id=3, event_time="2"),
             dict(article_id="C", url="https://c.net/1", run_id=4, event_time="3"), dict(article_id="D", url="https://d.io/1", run_id=5, event_time="4")]
    _, per_run = service.outlets_by_run(items, [3, 5])               # the event has rows for runs 3 and 5 only
    assert {r: (v["articles"], v["n_added"]) for r, v in per_run.items()} == {3: (2, 2), 5: (4, 2)}
    assert sum(v["n_added"] for v in per_run.values()) == 4          # every article appears in exactly one row


def test_the_same_page_counts_once_whatever_its_spelling():
    items = [dict(article_id="A", url="https://www.a.com/x/", title="t", run_id=1, event_time="1"), dict(article_id="B", url="http://a.com/x#top", title="t", run_id=2, event_time="2"),
             dict(article_id="C", url="https://a.com/y", title="u", run_id=2, event_time="3")]
    _, per_run = service.outlets_by_run(items, [1, 2])
    assert {r: (v["articles"], v["n_added"]) for r, v in per_run.items()} == {1: (1, 1), 2: (2, 1)}
    sat = [dict(article_id="S1", lane="satp", url="https://www.satp.org/p#incident-1", run_id=1, event_time="1"), dict(article_id="S2", lane="satp", url="https://www.satp.org/p#incident-2", run_id=1, event_time="2")]
    assert service.outlets_by_run(sat, [1])[1][1]["articles"] == 2            # SATP incidents on one page are different records


def test_one_article_with_several_items_counts_once():
    items = [dict(article_id="A", item_uid="i1", url="https://a.com/x", title="t", run_id=1, event_time="2026-01-01"),
             dict(article_id="A", item_uid="i2", url="https://a.com/x", title="t", run_id=1, event_time="2026-01-01T01"),
             dict(article_id="B", item_uid="i3", url="https://b.org/y", title="u", run_id=2, event_time="2026-01-02")]
    outlets, per_run = service.outlets_by_run(items, [1, 2])
    assert [(o["host"], o["n"]) for o in outlets] == [("a.com", 1), ("b.org", 1)]
    assert {r: (v["articles"], v["n_added"], len(v["added"])) for r, v in per_run.items()} == {1: (1, 1, 1), 2: (2, 1, 1)}


def test_stray_events_are_left_out_of_every_event_query(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (None, None))
    where, _ = service._event_where({})
    assert "not e.stray" in where
    assert "not x.stray" in service._event_where({}, alias="x")[0]
    assert "not stray" in service.OPEN and "status='open'" in service.OPEN


def test_past_events_join_only_the_event_list_and_only_when_asked_for(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (None, None))
    assert "not e.past" in service._event_where({})[0]                                   # map, series, counts: never
    assert "not e.past" in service._event_where({"past": ["1"]})[0]                      # the flag alone does not let them in anywhere else
    assert "not e.past" in service._event_where({}, past=True)[0]                        # the list without the flag: still out
    assert "not e.past" not in service._event_where({"past": ["1"]}, past=True)[0]       # the list WITH the flag: in
    only = service._event_where({"past": ["only"]}, past=True)[0]
    assert "e.past" in only and "not e.past" not in only                                 # only past events
    assert "not e.past" in service._event_where({"past": ["only"]})[0]                   # but never outside the list
    assert "not past" in service.OPEN


def test_article_references_map_to_their_source_tables():
    assert service.article_ref("raw.scraped_articles_trusted:2712076") == ("scraped_articles_trusted", 2712076)
    assert service.article_ref("raw.satp_incidents:333639") == ("satp_incidents", 333639)
    assert service.article_ref("raw.users:1") == (None, None)                       # only the article tables, never anything else
    assert service.article_ref("raw.scraped_articles:1; drop table x") == (None, None)


def test_article_popup_reads_source_text_and_joins_the_translation(monkeypatch):
    calls = []

    def fake_q(sql, args=None):
        calls.append(sql)
        return [dict(item_uid="u1", headline="h", event_time=None, event_date=None, event_date_basis="text", event_id="EV-1", text="passage")] if "from items" in sql else \
               [dict(event_id="EV-1", headline="h", event_date=None, event_date_basis="text")]

    def fake_one(sql, args=None):
        if "from articles" in sql:
            return dict(article_id="raw.scraped_articles:5", lane="gdelt", source_table="scraped_articles", url="https://x.com/a", source="x.com", title="Titolo", language=None)
        if "from raw.scraped_articles " in sql or "from raw.scraped_articles where" in sql:
            return dict(body="Il testo completo dell'articolo in italiano. " * 5)
        if "from translations" in sql and "lang" in sql:
            return dict(lang="it", en="The full text of the article in Italian.")
        return None

    monkeypatch.setattr(service, "q", fake_q)
    monkeypatch.setattr(service, "one", fake_one)
    r = service.api_article({"id": ["raw.scraped_articles:5"]})
    assert r["text_source"] == "source table" and r["text"].startswith("Il testo completo")
    assert r["translation"] == "The full text of the article in Italian." and r["non_english"] and not r["translation_pending"]
    assert r["article"]["url"] == "https://x.com/a" and r["article"]["lang"] == "it" and r["events"][0]["event_id"] == "EV-1"


def test_article_popup_says_the_translation_is_pending_for_a_non_latin_text(monkeypatch):
    monkeypatch.setattr(service, "q", lambda sql, args=None: [])
    monkeypatch.setattr(service, "one", lambda sql, args=None: dict(article_id="raw.scraped_articles:6", lane="gdelt", source_table="scraped_articles", url="u", source="s", title=None, language=None)
                        if "from articles" in sql else (dict(body="গাজীপুরে শ্রমিক মৃত্যুর গুজবে মহাসড়ক অবরোধ " * 4) if "raw." in sql else None))
    r = service.api_article({"id": ["raw.scraped_articles:6"]})
    assert r["non_english"] and r["translation_pending"] and r["translation"] is None


def test_a_storyline_scope_is_exactly_its_tracked_events_and_pauses_the_rail_filters(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    where, args = service._event_where({"story": ["ST-1"], "hours": ["24"], "domain": ["D01"], "lane": ["satp"], "min_level": ["3"], "q": ["x"]})
    assert "story_events" in where and "e.event_id in" in where and args == ["ST-1"]
    assert "last_seen" not in where and "primary_domain" not in where and "past" not in where and "min_level" not in where     # the story's older members must not be cut away
    assert "status='open'" in where and "not e.stray" in where
    assert service.scope_info({"story": ["ST-1"]}) == {"kind": "story", "id": "ST-1"}
    # a followed storyline together with a place: the place is the scope, the storyline only filters which events are in it
    assert service.scope_kind({"story": ["ST-1"], "lat": ["1"], "lon": ["2"]}) == "location"
    w2, a2 = service._event_where({"story": ["ST-1"], "lat": ["1"], "lon": ["2"], "hours": ["24"]})
    assert "story_events" in w2 and "e.lat = %s" in w2 and a2 == ["ST-1", 1.0, 2.0] and "last_seen" not in w2
    assert service.scope_info({"story": ["ST-1"], "lat": ["1"], "lon": ["2"]})["story"] == "ST-1"
    assert service.scope_kind({}) == "world"


def test_a_storyline_series_covers_its_whole_life_and_ends_at_its_last_item(monkeypatch):
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 11, 18, 10, tzinfo=timezone.utc)
    rows = [dict(t=t0, n=2, articles=2, events=1, red=0, yellow=0), dict(t=t0 + timedelta(hours=100), n=5, articles=4, events=2, red=1, yellow=0)]
    ev = [dict(event_id="EV-1", primary_domain="D01", sev_s=10.0, sev_level="1", n_items=2, n_articles=2, killed=None, injured=None, lane_mix={"gdelt": 2})]
    monkeypatch.setattr(service, "horizon", lambda: (t0 + timedelta(hours=400), None))
    monkeypatch.setattr(service, "q", lambda sql, args=None: rows if "date_trunc" in sql else ev)
    story = service._scoped_series({"story": ["ST-1"], "hours": ["72"]})
    assert len(story["buckets"]) == 101 and story["buckets"][0]["t"] == t0 and story["buckets"][-1]["t"] == t0 + timedelta(hours=100)   # not cut to 72 h, not stretched to the horizon
    assert story["scope"] == {"kind": "story", "id": "ST-1"}
    cell = service._scoped_series({"lat": ["1"], "lon": ["2"], "hours": ["72"]})
    assert len(cell["buckets"]) == 73                                                                                                      # a place keeps the window


def test_story_bounds_and_places():
    evs = [dict(lat=10.0, lon=20.0, loc_name="Dhaka", country="BD"), dict(lat=12.5, lon=18.0, loc_name="Dhaka", country="BD"), dict(lat=None, lon=None, loc_name=None, country="IN"),
           dict(lat=None, lon=None, loc_name=None, country=None)]
    assert service.story_bounds(evs) == [[10.0, 18.0], [12.5, 20.0]] and service.story_bounds([dict(lat=None, lon=None)]) is None
    assert service.story_places(evs)[0] == {"name": "Dhaka", "n": 2}
    assert {"name": "no location", "n": 1} in service.story_places(evs)


def test_story_detail_carries_tracked_events_daily_metrics_outlets_and_bounds(monkeypatch):
    def fake_q(sql, args=None):
        if "from story_events se join events e using" in sql:
            return [dict(event_id="EV-1", headline="h1", sev_level="4", lat=10.0, lon=20.0, loc_name="Dhaka", country="BD", killed=3, injured=1, n_articles=2),
                    dict(event_id="EV-2", headline="h2", sev_level="1", lat=None, lon=None, loc_name=None, country="IN", killed=None, injured=None, n_articles=1)]
        if "from story_events se join event_members" in sql:
            return [dict(article_id="a1", url="https://www.dawn.com/x"), dict(article_id="a2", url="https://dawn.com/y"), dict(article_id="a3", url="https://bbc.com/z")]
        if "from metrics_daily" in sql:
            assert "entity_kind=%s" in sql and args == ("story", "ST-1")
            return [dict(day="2026-11-23", items=10, velocity=4.7, acceleration=4.3, burst_z=15.2, burst_state="1", severity=17.5, insufficient_history=False)]
        return []
    monkeypatch.setattr(service, "q", fake_q)
    monkeypatch.setattr(service, "one", lambda sql, args=None: dict(story_id="ST-1", title="T", phase="escalation") if "from stories" in sql else None)
    monkeypatch.setattr(service, "cached", lambda name, p, build: build())
    r = service.api_story({"id": ["ST-1"]})
    assert r["n_members_open"] == 2 and [e["tier"] for e in r["events"]] == ["red", "green"]
    assert r["n_articles"] == 3 and r["n_outlets"] == 2                                  # dawn.com counts once
    assert r["daily"][0]["burst_state"] == "1" and r["bounds"] == [[10.0, 20.0], [10.0, 20.0]]
    assert r["killed"] == 3 and r["injured"] == 1 and r["places"][0]["name"] == "Dhaka"


def test_daily_rows_mark_the_day_the_data_ends_and_later_as_partial(monkeypatch):
    from datetime import date, datetime, timedelta, timezone
    monkeypatch.setattr(service, "horizon", lambda: (datetime(2026, 11, 25, 5, 16, tzinfo=timezone(timedelta(hours=5, minutes=30))), None))      # data ends 25 Nov 05:16 IST
    monkeypatch.setattr(service, "q", lambda sql, args=None: [dict(day=date(2026, 11, 24), items=43, partial_day=False), dict(day=date(2026, 11, 25), items=0, partial_day=False)])
    r = service.daily_rows("story", "ST-1")
    assert [x["partial_day"] for x in r] == [False, True]          # the 25th is only 5 hours long in the data: not "now"


def test_the_storylines_view_keeps_only_events_that_belong_to_a_storyline_and_keeps_the_other_filters(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    where, args = service._event_where({"stories": ["1"], "hours": ["24"], "domain": ["D01"]})
    assert "exists (select 1 from story_events se where se.event_id = e.event_id)" in where
    assert "last_seen >=" in where and "primary_domain = any" in where                    # unlike a followed storyline, the rail filters still apply
    assert "story_events" not in service._event_where({"hours": ["24"]})[0]
    assert "story_events" not in service._event_where({"stories": ["0"]})[0]


def test_a_followed_event_is_exactly_that_event_and_pauses_the_rail_filters(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    where, args = service._event_where({"event": ["EV-1"], "hours": ["24"], "domain": ["D01"], "q": ["x"]})
    assert "e.event_id = %s" in where and args == ["EV-1"] and "last_seen" not in where and "primary_domain" not in where and "past" not in where
    w2, a2 = service._event_where({"event": ["EV-1"], "story": ["ST-1"], "lat": ["1"], "lon": ["2"]})
    assert "e.event_id = %s" in w2 and "story_events" not in w2 and "e.lat = %s" in w2 and a2 == ["EV-1", 1.0, 2.0]       # the event wins over a storyline; a place still narrows it
    assert service.scope_info({"event": ["EV-1"]}) == {"kind": "event", "id": "EV-1"}
    assert service.scope_kind({"event": ["EV-1"], "lat": ["1"], "lon": ["2"]}) == "location"


def test_tracking_state_is_measured_from_the_end_of_the_data():
    from datetime import datetime, timedelta, timezone
    h = datetime(2026, 11, 25, 5, 0, tzinfo=timezone.utc)
    old, recent = h - timedelta(hours=60), h - timedelta(hours=5)
    ts = service.tracking_state
    assert ts(1, old, 0, 0, h) == "single"                    # one article: nothing to track
    assert ts(4, old, 0, 3, h) == "quiet"                     # no article in the last 24 h of data
    assert ts(3, recent, 3, 0, h) == "new"                    # first article inside the last 24 h
    assert ts(5, old, 3, 1, h) == "growing"
    assert ts(5, old, 2, 2, h) == "steady"
    assert ts(5, old, 1, 4, h) == "cooling"
    assert ts(3, h - timedelta(hours=24), 1, 0, h) == "new"   # exactly 24 h counts as inside


def test_sparkline_buckets_cover_the_whole_life_and_keep_every_article():
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 11, 20, tzinfo=timezone.utc)
    times = [t0, t0 + timedelta(hours=1), t0 + timedelta(hours=1), t0 + timedelta(hours=10)]
    sp = service.spark_buckets(times, n=5)
    assert len(sp) == 5 and sum(sp) == 4 and sp[0] == 3 and sp[-1] == 1
    assert service.spark_buckets([t0, t0]) == [2] and service.spark_buckets([t0]) == [1] and service.spark_buckets([]) == []
    assert service.spark_buckets([None, t0]) == [1]


def test_outlet_timeline_orders_outlets_by_their_first_report_with_the_delay():
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 11, 24, 6, 0, tzinfo=timezone.utc)
    items = [dict(item_uid="u3", article_id="a3", url="https://c.net/z", title="c", event_time=t0 + timedelta(hours=3)),
             dict(item_uid="u1", article_id="a1", url="https://www.a.com/x", title="a1", event_time=t0),
             dict(item_uid="u2", article_id="a2", url="https://a.com/y", title="a2", event_time=t0 + timedelta(hours=1)),
             dict(item_uid="u4", article_id="a4", url="https://b.org/q", title="b", event_time=t0 + timedelta(hours=2))]
    tl = service.outlet_timeline(items)
    assert [o["host"] for o in tl] == ["a.com", "b.org", "c.net"]
    assert [o["delay_s"] for o in tl] == [0, 7200, 10800] and tl[0]["n"] == 2 and tl[0]["url"] == "https://www.a.com/x"
    assert service.outlet_timeline([]) == []


def test_tracking_board_unions_automatic_and_pinned_events_and_reports_merged_pins(monkeypatch):
    from datetime import datetime, timedelta, timezone
    h = datetime(2026, 11, 25, 5, 0, tzinfo=timezone.utc)
    hrs = lambda n: h - timedelta(hours=n)
    base = dict(headline="x", primary_domain="D01", n_items=1, n_sources=1, sev_s=20.0, sev_level="1", initiators=[], targets=[], lane_mix={}, past=False)

    def fake_q(sql, args=None):
        if "select e.event_id from events e where" in sql and "order by e.last_seen" in sql:
            return [dict(event_id="EV-A"), dict(event_id="EV-B")]
        if "select e.event_id from events e where" in sql:                       # which pinned events pass the rail filters
            return [dict(event_id="EV-C")]
        if "select event_id, status, headline from events" in sql:
            return [dict(event_id="EV-OLD", status="merged", headline="old"), dict(event_id="EV-C", status="open", headline="c")]
        if "from event_id_remap" in sql:
            return [dict(old_id="EV-OLD", new_id="EV-A")]
        if "select event_id, headline from events" in sql:
            return [dict(event_id="EV-A", headline="the survivor")]
        if "event_id, headline, primary_domain" in sql:
            return [{**base, "event_id": "EV-A", "n_articles": 3}, {**base, "event_id": "EV-B", "n_articles": 2}, {**base, "event_id": "EV-C", "n_articles": 1}]
        if "group by m.event_id, i.article_id" in sql:
            mk = lambda e, a, t, u: dict(event_id=e, article_id=a, t=t, run_id=1, url=u)
            return [mk("EV-A", "a1", hrs(2), "https://x.com/1"), mk("EV-A", "a2", hrs(3), "https://y.com/2"), mk("EV-A", "a3", hrs(30), "https://x.com/3"),
                    mk("EV-B", "b1", hrs(60), "https://x.com/4"), mk("EV-B", "b2", hrs(50), "https://z.com/5"), mk("EV-C", "c1", hrs(4), "https://x.com/6")]
        if "from event_timeline" in sql:
            return [dict(event_id="EV-A", first=10.0, last=25.0)]
        if "from metrics_daily" in sql:
            return [dict(entity_id="EV-A", burst_state="1")]
        return []

    monkeypatch.setattr(service, "q", fake_q)
    monkeypatch.setattr(service, "horizon", lambda: (h, None))
    monkeypatch.setattr(service, "last_run_id", lambda: 1)
    monkeypatch.setattr(service, "cached", lambda name, p, build: build())
    r = service.api_tracking({"watch": ["EV-C,EV-OLD"]})
    by = {e["event_id"]: e for e in r["events"]}
    assert [e["event_id"] for e in r["events"]][0] == "EV-A"                                             # fastest growing first
    assert by["EV-A"]["state"] == "growing" and by["EV-A"]["added_24h"] == 2 and by["EV-A"]["added_prev_24h"] == 1 and by["EV-A"]["n_outlets"] == 2
    assert by["EV-A"]["sev_delta"] == 10.0 and by["EV-A"]["burst"] == 1 and sum(by["EV-A"]["spark"]) == 3
    assert by["EV-B"]["state"] == "quiet" and by["EV-C"]["state"] == "single" and by["EV-C"]["pinned"] and not by["EV-A"]["pinned"]
    assert r["counts"] == {"growing": 1, "quiet": 1} and r["total_auto"] == 2                            # pinned events are not counted in the automatic board
    assert r["unavailable"] == [dict(event_id="EV-OLD", status="merged", headline="old", merged_into="EV-A", merged_headline="the survivor")]
    only_quiet = service.api_tracking({"watch": ["EV-C"], "state": ["quiet"]})
    assert {e["event_id"] for e in only_quiet["events"]} == {"EV-B", "EV-C"}                             # the state filter never hides a pinned event


def test_buckets_follow_ist_days_iso_weeks_and_calendar_months():
    from datetime import datetime, timezone
    t = datetime(2026, 11, 24, 19, 30, tzinfo=timezone.utc)                  # 25 Nov 01:00 IST (a Wednesday)
    f = service.bucket_floor
    assert f(t, "hour") == datetime(2026, 11, 24, 19, 0, tzinfo=timezone.utc)
    assert f(t, "day") == datetime(2026, 11, 25, 0, 0, tzinfo=service.IST)      # the IST day, not the UTC date
    assert f(t, "week") == datetime(2026, 11, 23, 0, 0, tzinfo=service.IST)     # the Monday of that week
    assert f(t, "month") == datetime(2026, 11, 1, 0, 0, tzinfo=service.IST)
    n = service.bucket_next
    assert n(f(t, "month"), "month") == datetime(2026, 12, 1, 0, 0, tzinfo=service.IST)
    assert n(datetime(2026, 12, 1, tzinfo=service.IST), "month") == datetime(2027, 1, 1, tzinfo=service.IST)     # across the year
    assert n(f(t, "week"), "week") == datetime(2026, 11, 30, 0, 0, tzinfo=service.IST)
    assert service.bucket_param({"bucket": ["week"]}) == "week" and service.bucket_param({"bucket": ["x"]}) == "hour" and service.bucket_param({}) == "hour"


def test_a_daily_weekly_or_monthly_series_is_zero_filled_and_not_clipped_to_the_window(monkeypatch):
    from datetime import datetime, timedelta, timezone
    ist = service.IST
    rows = [dict(t=datetime(2026, 10, 2, 0, 0), n=2, articles=2, events=1, red=0, yellow=0), dict(t=datetime(2026, 11, 20, 0, 0), n=5, articles=4, events=1, red=0, yellow=0)]
    ev = [dict(event_id="EV-1", primary_domain="D01", sev_s=10.0, sev_level="1", n_items=7, n_articles=6, killed=None, injured=None, lane_mix={"gdelt": 7})]
    seen = []
    monkeypatch.setattr(service, "horizon", lambda: (datetime(2026, 11, 25, tzinfo=ist), None))
    monkeypatch.setattr(service, "q", lambda sql, args=None: (seen.append(sql), rows if "date_trunc" in sql else ev)[1])
    day = service._scoped_series({"event": ["EV-1"], "bucket": ["day"], "hours": ["72"]})
    assert "date_trunc('day', i.event_time at time zone 'Asia/Kolkata')" in seen[0] and "'satp'" not in seen[0]      # SATP (date only) is counted from the day bucket up
    assert day["bucket"] == "day" and day["bucket_hours"] == 24 and len(day["buckets"]) == 50      # 2 Oct .. 20 Nov, every day present
    assert day["buckets"][0]["t"].tzinfo is not None and day["buckets"][0]["n"] == 2 and day["buckets"][-1]["n"] == 5
    assert all(b["n"] == 0 for b in day["buckets"][1:-1])
    rows[:] = [dict(t=datetime(2026, 9, 1), n=1, articles=1, events=1, red=0, yellow=0), dict(t=datetime(2026, 11, 1), n=4, articles=4, events=1, red=0, yellow=0)]
    month = service._scoped_series({"event": ["EV-1"], "bucket": ["month"]})
    assert [b["t"].month for b in month["buckets"]] == [9, 10, 11] and month["bucket_hours"] == 720 and month["buckets"][1]["n"] == 0
    assert month["buckets"][2]["vel"] == 4 and month["buckets"][2]["acc"] == 5                       # velocity and acceleration over months


def test_day_groups_read_an_event_as_a_story_over_its_days():
    from datetime import datetime, timezone
    mk = lambda u, a, url, t, title: dict(item_uid=u, article_id=a, url=url, event_time=t, title=title)
    items = [mk("u1", "a1", "https://x.com/1", datetime(2026, 11, 24, 3, 0, tzinfo=timezone.utc), "first"),
             mk("u2", "a1", "https://x.com/1", datetime(2026, 11, 24, 3, 5, tzinfo=timezone.utc), "first"),             # a second item of the same article
             mk("u3", "a2", "https://y.org/2", datetime(2026, 11, 24, 20, 0, tzinfo=timezone.utc), "next day in IST"),   # 01:30 IST on the 25th
             mk("u4", "a3", "https://z.net/3", datetime(2026, 11, 26, 5, 0, tzinfo=timezone.utc), "later"),
             mk("u5", "a4", "https://z.net/4", None, "untimed")]
    g = service.day_groups(items)
    assert [(d["day"], d["articles"], d["outlets"]) for d in g] == [("2026-11-24", 1, 1), ("2026-11-25", 1, 1), ("2026-11-26", 1, 1)]
    assert g[1]["headlines"][0]["title"] == "next day in IST" and service.day_groups([]) == []


def test_tracking_can_be_limited_to_recently_active_events_and_sorted_by_life_span():
    srt = service.TRACK_SORTS["longest"]
    a, b = dict(span_days=12.5, n_articles=3), dict(span_days=0.5, n_articles=9)
    assert sorted([b, a], key=srt) == [a, b]                               # the longest-running first
    assert srt(dict(span_days=None, n_articles=2)) == (0, -2)              # an event with no timed article sorts last, never raises


def test_satp_is_left_out_of_the_hourly_view_only(monkeypatch):
    from datetime import datetime, timezone
    seen = []
    monkeypatch.setattr(service, "horizon", lambda: (datetime(2026, 11, 25, tzinfo=timezone.utc), None))
    monkeypatch.setattr(service, "q", lambda sql, args=None: (seen.append(sql), [])[1])
    service._scoped_series({"event": ["EV-1"]})
    service._scoped_series({"event": ["EV-1"], "bucket": ["week"]})
    assert "i.lane <> 'satp'" in seen[0] and "i.lane <> 'satp'" not in seen[2]


def test_tracked_scope_is_exactly_the_boards_ids_and_pauses_the_rail_filters(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    where, args = service._event_where({"tracked": ["1"], "ids": ["EV-1,EV-2", "EV-3"], "hours": ["24"], "domain": ["D01"], "q": ["x"]})
    assert "e.event_id = any(%s)" in where and args == [["EV-1", "EV-2", "EV-3"]]
    assert "last_seen" not in where and "primary_domain" not in where and "ilike" not in where
    assert "e.status='open'" in where and "not e.stray" in where
    # a place selected on the map narrows it to the tracked events inside it
    w2, a2 = service._event_where({"tracked": ["1"], "ids": ["EV-1"], "lat": ["1"], "lon": ["2"]})
    assert "e.lat = %s" in w2 and a2[0] == ["EV-1"]
    # no board ids: nothing, never the whole window
    w3, a3 = service._event_where({"tracked": ["1"]})
    assert a3 == [[]]
    # a followed event still wins over the board
    w4, a4 = service._event_where({"tracked": ["1"], "ids": ["EV-1"], "event": ["EV-9"]})
    assert a4 == ["EV-9"]


def test_date_range_replaces_the_window_and_counts_whole_ist_days(monkeypatch):
    from datetime import datetime, timedelta
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    lo, hi = service._range({"date_from": ["2026-11-02"], "date_to": ["2026-11-03"]})
    assert lo == datetime(2026, 11, 2, tzinfo=service.IST) and hi == datetime(2026, 11, 4, tzinfo=service.IST)
    assert service._range({"date_from": ["2026-11-03"], "date_to": ["2026-11-02"]}) == (lo, hi)            # reversed pair
    assert service._range({"date_from": ["2026-11-02"]}) == (lo, datetime(2026, 11, 3, tzinfo=service.IST))   # one end = that day
    assert service._range({}) is None and service._range({"date_from": ["nonsense"]}) is None
    f, t = service._range({"date_from": ["2026-01-01"], "date_to": ["2026-11-03"]})
    assert (t - f).days == service.MAX_RANGE_DAYS and t == hi                                              # keeps the end day, loses the oldest
    where, args = service._event_where({"date_from": ["2026-11-02"], "date_to": ["2026-11-03"], "hours": ["24"]})
    assert "e.last_seen >= %s and e.first_seen < %s" in where and "make_interval" not in where and args == [lo, hi]
    w2, a2 = service._event_where({"hours": ["24"]})
    assert "make_interval" in w2 and "first_seen" not in w2


def test_taxa_filter_expands_ticks_to_categories_and_never_matches_everything_by_mistake(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    where, args = service._event_where({"taxa": ["D02.T04,D01.T02.C01"]})
    cats = args[-1]
    assert "e.category_id = any(%s)" in where and "D01.T02.C01" in cats and all(c.startswith(("D02.T04", "D01.T02")) for c in cats)
    # an unknown tick leaves an empty list: the filter matches nothing, not everything
    where2, args2 = service._event_where({"taxa": ["junk"]})
    assert "e.category_id = any(%s)" in where2 and args2[-1] == []
    # a followed event ignores the ticks like every other rail filter
    where3, _ = service._event_where({"event": ["EV-1"], "taxa": ["D01"]})
    assert "category_id" not in where3


def test_taxa_endpoint_has_the_s2_shape_and_counts_ignore_the_ticks(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    seen = {}

    def fake_q(sql, args=None):
        seen["sql"], seen["args"] = sql, args
        return [{"code": "D02.T04.C03", "n": 7}, {"code": "D02.T04.C01", "n": 3}]

    monkeypatch.setattr(service, "q", fake_q)
    monkeypatch.setattr(service, "cached", lambda name, p, fn: fn())
    out = service.api_taxa({"taxa": ["D01"], "domain": ["D01"], "hours": ["24"]})
    assert "category_id = any" not in seen["sql"]                 # the ticks themselves are ignored
    d02 = next(d for d in out["domains"] if d["code"] == "D02")
    t04 = next(t for t in d02["topics"] if t["code"] == "D02.T04")
    assert d02["n_events"] == 10 and t04["n_events"] == 10 and {c["code"]: c["n_events"] for c in t04["categories"]}["D02.T04.C03"] == 7
    assert out["n_events"] == 10 and len(out["domains"]) == 9 and out["source"] == "evg"
    assert "primary_domain" not in seen["sql"]                    # the domain tick is ignored too


def test_countries_endpoint_lists_events_or_all_and_ignores_the_country_ticks(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    calls = []

    def fake_q(sql, args=None):
        calls.append(sql)
        return [{"code": "IN", "n_events": 5}, {"code": "PK", "n_events": 2}] if "n_events" in sql else [{"code": "IN"}, {"code": "NP"}]

    monkeypatch.setattr(service, "q", fake_q)
    monkeypatch.setattr(service, "cached", lambda name, p, fn: fn())
    ev = service.api_countries({"country": ["IN"], "hours": ["24"]})
    assert [c["code"] for c in ev["countries"]] == ["IN", "PK"] and ev["list_mode"] == "events" and "e.country = any" not in calls[0]
    al = service.api_countries({"country_list": ["all"]})
    assert {c["code"]: c["n_events"] for c in al["countries"]} == {"IN": 5, "PK": 2, "NP": 0} and al["list_mode"] == "all"


def test_tracking_board_applies_the_rail_filters_but_not_the_time_window(monkeypatch):
    from datetime import datetime, timezone
    h = datetime(2026, 11, 25, 5, 0, tzinfo=timezone.utc)
    seen = []

    def fake_q(sql, args=None):
        seen.append((sql, args))
        if "select e.event_id from events e where" in sql and "order by e.last_seen" in sql:
            return []
        if "select e.event_id from events e where" in sql:
            return []                                                              # the pinned event does not pass the country filter
        if "select event_id, status, headline from events" in sql:
            return [dict(event_id="EV-P", status="open", headline="p")]
        return []

    monkeypatch.setattr(service, "q", fake_q)
    monkeypatch.setattr(service, "horizon", lambda: (h, None))
    monkeypatch.setattr(service, "last_run_id", lambda: 1)
    monkeypatch.setattr(service, "cached", lambda name, p, build: build())
    r = service.api_tracking({"watch": ["EV-P"], "country": ["IN"], "domain": ["D01"], "hours": ["24"], "min_level": ["3"]})
    auto_sql, auto_args = next((sql, a) for sql, a in seen if "order by e.last_seen" in sql)
    assert "e.country = any(%s)" in auto_sql and "e.primary_domain = any(%s)" in auto_sql and "e.n_articles >= %s" in auto_sql
    assert ["IN"] in auto_args and ["D01"] in auto_args and 3 in auto_args
    assert "last_seen >=" not in auto_sql.split("order by")[0]                      # the window (hours) is the board's own `active in`, not the rail's
    assert r["filtered_pins"] == 1 and r["events"] == [] and r["unavailable"] == []   # a pin hidden by a filter is neither listed nor reported as gone


def test_event_where_can_leave_the_window_out(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    with_w, _ = service._event_where({"hours": ["24"], "country": ["IN"]})
    no_w, a = service._event_where({"hours": ["24"], "country": ["IN"]}, window=False)
    assert "last_seen" in with_w and "last_seen" not in no_w and "e.country = any(%s)" in no_w and a == [["IN"]]


def test_range_window_applies_only_a_chosen_date_range_never_the_hours_default(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    with_range, a1 = service._event_where({"date_from": ["2026-10-30"], "date_to": ["2026-11-01"], "country": ["IN"]}, window="range")
    assert "last_seen >= %s and" in with_range and "first_seen < %s" in with_range and "e.country = any(%s)" in with_range
    no_range, a2 = service._event_where({"country": ["IN"], "hours": ["24"]}, window="range")
    assert "last_seen" not in no_range and a2 == [["IN"]]                       # no range chosen: no time limit at all (hours is not used)
    default, _ = service._event_where({"country": ["IN"]})
    assert "last_seen" in default                                               # the Events list and the map keep their window


def test_storylines_list_follows_the_date_range_and_filters(monkeypatch):
    monkeypatch.setattr(service, "horizon", lambda: (H, None))
    seen = []
    monkeypatch.setattr(service, "q", lambda sql, args=None: (seen.append((sql, args)) or [dict(story_id="ST-1", n_in_range=2, listed=7)]))
    monkeypatch.setattr(service, "one", lambda sql, args=None: dict(n=30))
    monkeypatch.setattr(service, "cached", lambda name, p, build: build())
    r = service.api_stories({"date_from": ["2026-10-30"], "date_to": ["2026-11-01"], "country": ["IN"], "limit": ["50"]})
    sql, args = seen[0]
    assert "join events e" in sql and "e.country = any(%s)" in sql and "first_seen < %s" in sql and "join c on c.story_id = s.story_id" in sql
    assert ["IN"] in args and args[-1] == 50
    assert r == {"stories": [dict(story_id="ST-1", n_in_range=2, listed=7)], "total": 30, "listed": 7}


def test_each_run_reports_when_its_news_happened_not_only_when_it_was_processed():
    from datetime import datetime, timezone
    t = lambda d, h, m=0: datetime(2026, 10, d, h, m, tzinfo=timezone.utc)
    items = [dict(article_id="a1", url="https://x.com/1", title="one", run_id=3, event_time=t(30, 14, 10)),
             dict(article_id="a2", url="https://y.com/2", title="two", run_id=4, event_time=t(30, 17, 45)),
             dict(article_id="a3", url="https://z.com/3", title="three", run_id=4, event_time=t(30, 15, 5))]
    _o, per_run = service.outlets_by_run(items, [3, 4])
    assert per_run[3]["news_from"] == per_run[3]["news_to"] == t(30, 14, 10)
    assert per_run[4]["news_from"] == t(30, 15, 5) and per_run[4]["news_to"] == t(30, 17, 45)
    assert {a["at"] for a in per_run[4]["added"]} == {t(30, 17, 45), t(30, 15, 5)}
    assert service.outlets_by_run([], [5])[1][5]["news_from"] is None            # a run that added nothing has no news time of its own


def test_article_popup_uses_the_translation_made_at_the_source(monkeypatch):
    art = dict(article_id="raw.scraped_articles_trusted:7", lane="trusted", source_table="scraped_articles_trusted", url="https://x.com/a", source="x.com", title="শিরোনাম",
               published_at=None, event_time=None, time_basis=None, language="bn")

    def fake_one(sql, args=None):
        if "from articles where article_id" in sql:
            return art
        if "select article_content as body" in sql:
            return dict(body="মূল লেখা")
        if "from raw.trustedsource_translated" in sql:
            return dict(translated_title="Headline", translated_content="Full text", detected_language="bn")
        return None                                                              # nothing in the worker's own translations table

    monkeypatch.setattr(service, "one", fake_one)
    monkeypatch.setattr(service, "q", lambda sql, args=None: [])
    r = service.api_article({"id": ["raw.scraped_articles_trusted:7"]})
    assert r["translation"] == "Full text" and r["article"]["title_en"] == "Headline" and r["translation_pending"] is False and r["non_english"]


def test_passages_are_located_in_the_article_text_with_their_own_domain_and_event():
    body = "Live blog\n\nFired general admits leaking intel.\nThe general said on Thursday he leaked files.\n\nTanker hit near Hormuz.\n\nA tanker was struck  by a projectile\nwhile leaving the Strait."
    items = [dict(item_uid="u1", event_id="E1", primary_domain="D07", topic_id="D07.T03", category_id="D07.T03.C02",
                  text="Fired general admits leaking intel.\nThe general said on Thursday he leaked files."),
             dict(item_uid="u2", event_id="E2", primary_domain="D04", topic_id="D04.T05", category_id="D04.T05.C01",
                  text="Tanker hit near Hormuz. A tanker was struck by a projectile while leaving the Strait."),
             dict(item_uid="u3", event_id="E3", primary_domain="D02", topic_id=None, category_id=None, text="short")]
    ps = service.locate_passages(body, items)
    assert [p["item_uid"] for p in ps] == ["u1", "u2"]                          # the passage of u3 is too short to place
    assert body[ps[0]["start"]:ps[0]["end"]].startswith("Fired general") and body[ps[0]["start"]:ps[0]["end"]].endswith("leaked files.")
    assert body[ps[1]["start"]:ps[1]["end"]].startswith("Tanker hit") and body[ps[1]["start"]:ps[1]["end"]].endswith("the Strait.")   # whitespace differences do not matter
    assert ps[1]["domain"] == "D04" and ps[1]["category_id"] == "D04.T05.C01" and ps[1]["event_id"] == "E2"


def test_a_passage_whose_headline_is_not_in_the_text_is_still_found_by_its_body():
    body = "The article opens here and goes on for a good while about something quite different from the headline above."
    items = [dict(item_uid="u1", event_id="E1", primary_domain="D01", topic_id=None, category_id=None,
                  text="A headline that is not in the text\nThe article opens here and goes on for a good while about something quite different from the headline above.")]
    ps = service.locate_passages(body, items)
    assert len(ps) == 1 and ps[0]["start"] == 0 and ps[0]["end"] == len(body)


def test_a_storyline_without_dynamics_gets_plain_daily_counts():
    from datetime import date
    rows = [dict(day=date(2026, 10, 26), items=3, sources=2), dict(day=date(2026, 10, 28), items=7, sources=4)]
    out = service.story_daily_from_counts(rows, date(2026, 10, 28))
    assert [r["day"] for r in out] == [date(2026, 10, 26), date(2026, 10, 27), date(2026, 10, 28)]      # the quiet day is there with zero
    assert [r["items"] for r in out] == [3, 0, 7] and [r["velocity"] for r in out] == [None, -3, 7] and [r["acceleration"] for r in out] == [None, None, 10]
    assert all(r["insufficient_history"] and r["burst_state"] == 0 and r["burst_z"] is None for r in out) and out[-1]["partial_day"] and not out[0]["partial_day"]
    assert service.story_daily_from_counts([]) == []


def test_day_groups_keep_every_headline_of_a_busy_day_for_the_expand_link():
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 11, 24, 3, 0, tzinfo=timezone.utc)
    items = [dict(item_uid=f"u{k}", article_id=f"a{k}", url=f"https://h{k % 5}.com/{k}", event_time=t0 + timedelta(minutes=k), title=f"headline {k}") for k in range(26)]
    g = service.day_groups(items)
    assert len(g) == 1 and g[0]["articles"] == 26 and len(g[0]["headlines"]) == 26 and g[0]["headlines"][0]["title"] == "headline 0"
    assert len(service.day_groups(items, per_day=3)[0]["headlines"]) == 3                   # a smaller cap can still be asked for


def test_event_rows_say_whether_the_event_is_tracked_and_which_storyline_it_is_in(monkeypatch):
    base = dict(headline="h", primary_domain="D01", n_items=1, sev_level="2", initiators=[], targets=[])
    rows = [{**base, "event_id": "E1", "n_articles": 3, "story_id": "ST-1"}, {**base, "event_id": "E2", "n_articles": 1, "story_id": None}]

    def fake_q(sql, args=None):
        if "from stories where story_id = any" in sql:
            return [dict(story_id="ST-1", title="The storyline", phase="onset", n_events=5)]
        return rows if "from events e where" in sql else []

    monkeypatch.setattr(service, "q", fake_q)
    monkeypatch.setattr(service, "en_map", lambda names: {})
    out = service._event_list_rows("e.status='open'", [])
    assert out[0]["tracked"] is True and out[0]["story"] == {"story_id": "ST-1", "title": "The storyline", "phase": "onset", "n_events": 5}
    assert out[1]["tracked"] is False and out[1]["story"] is None                      # a one-article event in no storyline gets neither chip


def test_bands_filter_is_exact_and_ignored_when_all_or_none(monkeypatch):
    S = service
    monkeypatch.setattr(S, "horizon", lambda: (H, None))
    where = lambda b: S._event_where({"bands": b} if b is not None else {})[0]      # noqa: E731
    assert ">= 4" in where(["red"]) and "= 3" not in where(["red"]) and "between 1 and 2" not in where(["red"])
    w = where(["yellow"]); assert "= 3" in w and ">= 4" not in w and "between 1 and 2" not in w
    w = where(["green"]); assert "between 1 and 2" in w and ">= 4" not in w
    w = where(["yellow", "red"]); assert "= 3" in w and ">= 4" in w and " or " in w
    for none in (None, ["red", "yellow", "green"], [], ["bogus"]):
        w = where(none); assert ">= 4" not in w and "between 1 and 2" not in w        # all three, or nothing usable: no severity filter


# ---- rolling-mean severity (tracked events) ------------------------------------------------------------------------------------
from datetime import datetime as _dt, timezone as _tz


def _t(s):
    return _dt.fromisoformat(s).replace(tzinfo=_tz.utc)


def test_daily_severity_groups_runs_by_ist_news_day_and_the_latest_run_of_a_day_wins():
    runs = [{"run_id": 1, "n_added": 1, "news_to": _t("2026-11-03T05:00:00"), "sev_s": 20.0},
            {"run_id": 2, "n_added": 1, "news_to": _t("2026-11-03T08:00:00"), "sev_s": 30.0},          # same IST day: overrides
            {"run_id": 3, "n_added": 1, "news_to": _t("2026-11-03T20:00:00"), "sev_s": 40.0}]          # 20:00 UTC is already 4 Nov in IST
    d = service.daily_severity(runs)
    assert [(x["day"], x["sev"]) for x in d] == [("2026-11-03", 30.0), ("2026-11-04", 40.0)]


def test_daily_severity_time_fallback_and_null_scores_and_rescores():
    runs = [{"run_id": 1, "n_added": 2, "news_to": None, "data_to": _t("2026-11-01T06:00:00"), "ts": _t("2026-11-30T06:00:00"), "sev_s": 10.0},   # no article time: the data end
            {"run_id": 2, "n_added": 1, "news_to": None, "data_to": None, "ts": _t("2026-11-02T06:00:00"), "sev_s": None},                    # unscored: ignored
            {"run_id": 3, "n_added": 0, "ts": _t("2026-11-30T09:00:00"), "sev_s": 18.0}]                                                         # a re-score: the latest news day
    d = service.daily_severity(runs)
    assert [(x["day"], x["sev"]) for x in d] == [("2026-11-01", 10.0), ("2026-11-02", 18.0)]


def test_rolling_mean_over_the_last_three_news_days_skips_quiet_days():
    daily = [{"day": "2026-11-01", "sev": 10.0}, {"day": "2026-11-02", "sev": 40.0}, {"day": "2026-11-05", "sev": 70.0}, {"day": "2026-11-09", "sev": 10.0}]
    r = service.rolling_severity(daily)
    assert [x["rolling"] for x in r] == [10.0, 25.0, 40.0, 40.0]           # the gaps (3-4 Nov, 6-8 Nov) are not counted as zero
    s = service.rolling_summary(r)
    assert s == {"sev_rolling": 40.0, "sev_rolling_delta": 0.0, "sev_rolling_days": 4}
    assert service.rolling_summary(service.rolling_severity(daily[:3]))["sev_rolling_delta"] == 15.0


def test_single_day_event_rolling_equals_its_score_and_empty_is_none():
    assert service.rolling_summary(service.rolling_severity([{"day": "2026-11-01", "sev": 33.3}])) == {"sev_rolling": 33.3, "sev_rolling_delta": 0.0, "sev_rolling_days": 1}
    assert service.rolling_summary([])["sev_rolling"] is None


def test_runs_with_news_assigns_articles_to_the_run_that_added_them():
    tl = [{"run_id": 5, "sev_s": 1}, {"run_id": 9, "sev_s": 2}]
    items = [{"run_id": 3, "event_time": _t("2026-11-01T01:00:00")}, {"run_id": 5, "event_time": _t("2026-11-01T02:00:00")}, {"run_id": 8, "event_time": _t("2026-11-04T02:00:00")}]
    r = service.runs_with_news(tl, items)
    assert [(x["run_id"], x["n_added"], x["news_to"]) for x in r] == [(5, 2, _t("2026-11-01T02:00:00")), (9, 1, _t("2026-11-04T02:00:00"))]   # run 5 also takes run 3 (merged in)


def test_tracking_severity_sort_ranks_by_the_rolling_change():
    evs = [{"sev_rolling_delta": 0.0, "sev_rolling": 50}, {"sev_rolling_delta": 12.0, "sev_rolling": 20}, {"sev_rolling_delta": None, "sev_rolling": None}]
    evs.sort(key=service.TRACK_SORTS["severity"])
    assert [e["sev_rolling_delta"] for e in evs] == [12.0, 0.0, None]
