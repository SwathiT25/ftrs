"""Offline tests for the validation drawer's place search (validation_backend.places) and its two routes."""

from __future__ import annotations

import contextlib

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from auth.deps import require_user
from validation_backend import main as vmain
from validation_backend import places
from validation_backend.schemas import ValidationStepIn

USER = {"id": 7, "username": "ann", "full_name": "Ann", "role": "user"}


class FakeCur:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, args=()):
        self.conn.calls.append((" ".join(sql.split()), list(args)))

    def fetchall(self):
        return list(self.conn.rows)


class FakeConn:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def cursor(self, **kw):
        return FakeCur(self)


@pytest.fixture
def db(monkeypatch):
    holder = {}

    @contextlib.contextmanager
    def connection():
        yield holder["conn"]
    monkeypatch.setattr(places.store, "connection", connection)

    def use(rows):
        holder["conn"] = FakeConn(rows)
        return holder["conn"]
    return use


def prow(pid="kb:gn:1", name="Patna", display="Patna, Bihar, India", kind="city", lat=25.59408, lon=85.13563, **kw):
    return {"place_id": pid, "name": name, "display": display, "kind": kind, "detail": "PPLA", "iso2": "IN", "country": "India",
            "admin1": "Bihar", "lat": lat, "lon": lon, **kw}


# --- search keys and query parsing --------------------------------------------------------------

def test_norm_place_drops_accents_case_and_punctuation():
    assert places.norm_place("São Tomé & Príncipe") == "sao tome principe"
    assert places.norm_place("  N'Djamena  ") == "n djamena"
    assert places.norm_place("Zürich") == places.norm_place("zurich") == "zurich"
    assert places.norm_place("पटना") == "पटना"                       # other scripts are kept whole (vowel signs included)
    assert places.norm_place("القاهرة") == "القاهرة" and places.norm_place("北京市") == "北京市"
    assert places.norm_place("Łódź") == "łodz" or places.norm_place("Łódź") == "lodz"
    assert places.norm_place(None) == ""


def test_parse_query_first_part_is_the_name_the_rest_narrows():
    assert places.parse_query("Patna") == ("patna", [])
    assert places.parse_query("Patna, Bihar") == ("patna", ["bihar"])
    assert places.parse_query("  ,, ") == ("", [])
    assert places.parse_query("x" * 500)[0] == "x" * places.MAX_QUERY_CHARS


# --- search ---------------------------------------------------------------------------------------

def test_a_query_shorter_than_two_characters_never_touches_the_database(db):
    conn = db([prow()])
    assert places.search("p") == [] and places.search("") == [] and conn.calls == []


def test_search_is_a_prefix_match_ranked_on_the_key_table_and_returns_rounded_rows(db):
    conn = db([prow(exact=True)])
    out = places.search("Patna", limit=1)
    assert len(conn.calls) == 1                                          # one place was enough: stage 2 never ran
    sql, args = conn.calls[0]
    assert "gazetteer.place_names" in sql and "n.norm = %s" in sql and "n.norm LIKE %s ESCAPE" in sql and "n.big" in sql
    assert args[0] == "patna" and "patna%" in args
    assert out == [{"id": "kb:gn:1", "name": "Patna", "display": "Patna, Bihar, India", "kind": "city", "detail": "PPLA", "iso2": "IN",
                    "country": "India", "admin1": "Bihar", "lat": 25.59408, "lon": 85.13563}]


def test_stage_two_scans_the_other_places_only_when_the_well_known_ones_do_not_fill_the_list(db):
    conn = db([])
    places.search("hazratbal", limit=5)
    assert len(conn.calls) == 2
    s1, s2 = conn.calls[0][0], conn.calls[1][0]
    assert "n.big" in s1 and "NOT n.big" in s2 and "n.place_id <> ALL(%s)" in s2
    conn = db([prow(pid=f"p{i}") for i in range(5)])
    places.search("san", limit=5)
    assert len(conn.calls) == 1                                          # five well-known matches: no second scan


def test_wildcards_in_what_the_user_types_are_literal(db):
    conn = db([])
    places.search("50%_off")
    assert "50 \\_off%" in conn.calls[0][1]                             # % is punctuation (a space); _ is escaped, never a wildcard
    places.search("a_b")
    assert "a\\_b%" in conn.calls[2][1]


def test_two_letter_queries_only_look_at_well_known_places_and_country_mode_only_at_countries(db):
    conn = db([])
    places.search("pa")
    assert len(conn.calls) == 1 and "n.big" in conn.calls[0][0]            # two letters match half the world: no full scan
    places.search("pak", kind="country")
    assert len(conn.calls) == 2 and conn.calls[1][0].count("n.krank = 1") == 2 and "NOT n.big" not in conn.calls[1][0]
    places.search("pat")
    assert len(conn.calls) == 4 and "NOT n.big" in conn.calls[3][0] and "n.krank = 1" not in conn.calls[3][0]


def test_text_after_a_comma_narrows_by_state_or_country(db):
    conn = db([])
    places.search("Patna, Bihar, India")
    sql, args = conn.calls[0]
    assert sql.count("p.search_text LIKE %s") == 2 and "%bihar%" in args and "%india%" in args


def test_country_and_nearness_only_order_ties(db):
    conn = db([])
    places.search("pat", iso2="in", near=(25.6, 85.1), limit=3)
    sql, args = conn.calls[0]
    assert "(p.iso2 = %s) DESC" in sql and "IN" in args and "(p.lat - %s)" in sql and 25.6 in args
    places.search("pat", limit=500)
    assert conn.calls[-2][1][-1] == places.MAX_LIMIT or conn.calls[-1][1][-1] <= places.MAX_LIMIT


def test_a_place_and_its_twin_are_listed_once(db):
    db([prow(pid="a"), prow(pid="b", lat=25.6, lon=85.14), prow(pid="c", display="Patna, Scotland, United Kingdom", lat=55.36, lon=-4.5)])
    out = places.search("patna", limit=8)
    assert [p["id"] for p in out][0] == "a" and "b" not in [p["id"] for p in out] and len(out) >= 2       # b is the same place


# --- nearest --------------------------------------------------------------------------------------

def test_nearest_picks_the_closest_by_great_circle_distance_and_states_it(db):
    db([prow(pid="far", display="Far", lat=26.0, lon=85.6), prow(pid="near", display="Near", lat=25.61, lon=85.12)])
    out = places.nearest(25.6, 85.1167)
    assert out["id"] == "near" and 0 < out["distance_km"] < 3


def test_nearest_prefers_a_recognisable_city_nearly_as_close_as_a_hamlet(db):
    db([prow(pid="hamlet", display="Punai Chak", kind="place", lat=25.6, lon=85.1167),
        prow(pid="city", display="Patna, Bihar, India", kind="city", lat=25.594, lon=85.1356)])
    out = places.nearest(25.6, 85.1167)
    assert out["id"] == "city" and out["distance_km"] < 3
    db([prow(pid="hamlet", display="Punai Chak", kind="place", lat=25.6, lon=85.1167),
        prow(pid="far-city", display="Far City", kind="city", lat=26.4, lon=85.6)])      # a city 100 km away does not win
    assert places.nearest(25.6, 85.1167)["id"] == "hamlet"


def test_nearest_returns_none_for_open_sea_and_for_impossible_coordinates(db):
    conn = db([])
    assert places.nearest(0, -140) is None
    assert len(conn.calls) == 3                                           # it widened the box twice before giving up
    assert places.nearest(95, 10) is None and places.nearest(10, 190) is None


def test_haversine_known_distance():
    assert places.haversine_km(28.6139, 77.2090, 19.0760, 72.8777) == pytest.approx(1148, rel=0.01)   # Delhi - Mumbai


# --- how the correction is stored -------------------------------------------------------------------

def test_a_location_correction_records_how_the_place_was_given():
    s = ValidationStepIn(article_url="https://e.org/a", step="location", location_ok=False,
                         location_corrected={"place": "Patna, Bihar", "country": "India", "lat": 25.59, "lon": 85.13,
                                             "place_id": "kb:gn:1260086", "chosen": "search"})
    assert (s.location_corrected.place_id, s.location_corrected.chosen) == ("kb:gn:1260086", "search")
    m = ValidationStepIn(article_url="https://e.org/a", step="location", location_ok=False, location_corrected={"place": "Hazratbal"})
    assert (m.location_corrected.place_id, m.location_corrected.chosen) == ("", "")           # rows saved before stay valid
    with pytest.raises(ValidationError):
        ValidationStepIn(article_url="https://e.org/a", step="location", location_ok=False,
                         location_corrected={"place": "x", "chosen": "guessed"})


# --- routes -----------------------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    vmain.app.dependency_overrides[require_user] = lambda: USER
    c = TestClient(vmain.app)
    try:
        yield c
    finally:
        vmain.app.dependency_overrides.clear()


def test_places_route_passes_the_query_and_hints_through(client, monkeypatch):
    seen = {}

    def fake(q, **kw):
        seen["q"], seen["kw"] = q, kw
        return [{"id": "kb:gn:1", "display": "Patna, Bihar, India"}]
    monkeypatch.setattr(vmain.places, "search", fake)
    r = client.get("/api/validation/places", params={"q": "Patna, Bi", "limit": 5, "iso2": "in", "near": "25.6,85.1"})
    assert r.status_code == 200 and r.json() == {"places": [{"id": "kb:gn:1", "display": "Patna, Bihar, India"}]}
    assert seen["q"] == "Patna, Bi" and seen["kw"] == {"kind": "any", "limit": 5, "iso2": "in", "near": (25.6, 85.1)}


def test_places_route_validates_its_inputs(client):
    assert client.get("/api/validation/places", params={"q": "x", "kind": "planet"}).status_code == 422
    assert client.get("/api/validation/places", params={"q": "x", "near": "abc"}).status_code == 422
    assert client.get("/api/validation/places", params={"q": "x", "limit": 99}).status_code == 422
    assert client.get("/api/validation/places", params={"q": "x", "iso2": "IND"}).status_code == 422


def test_places_routes_need_a_signed_in_account():
    routes = {r.path: r for r in vmain.router.routes if r.path.startswith("/api/validation/places")}
    assert set(routes) == {"/api/validation/places", "/api/validation/places/nearest"}
    for path, route in routes.items():
        assert any(d.call is require_user for d in route.dependant.dependencies), path       # same gate as every other route


def test_a_missing_gazetteer_is_a_503_with_a_usable_message_not_a_crash(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError('relation "gazetteer.places" does not exist')
    monkeypatch.setattr(vmain.places, "search", boom)
    r = client.get("/api/validation/places", params={"q": "patna"})
    assert r.status_code == 503 and r.json()["error"] == "service_unavailable" and "type the place" in r.json()["detail"]


def test_nearest_route(client, monkeypatch):
    monkeypatch.setattr(vmain.places, "nearest", lambda lat, lon: {"display": "Patna", "distance_km": 2.0})
    r = client.get("/api/validation/places/nearest", params={"lat": 25.6, "lon": 85.1})
    assert r.json() == {"place": {"display": "Patna", "distance_km": 2.0}}
    assert client.get("/api/validation/places/nearest", params={"lat": 95, "lon": 85.1}).status_code == 422
