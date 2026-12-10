from datetime import datetime, timezone

from adsb_backend import flight_summary as fs


def row(**kw):
    base = {"hex": "abc123", "o_icao": None, "d_icao": None, "reg_c": None, "f_lat": None, "f_lon": None, "l_lat": None, "l_lon": None}
    base.update(kw)
    return base


AIRPORTS = {"VIDP": "India", "OPKC": "Pakistan"}


def test_airport_beats_position():
    r = fs.resolve(row(o_icao="VIDP", d_icao="OPKC", f_lat=31.5, f_lon=74.3, l_lat=28.6, l_lon=77.2, reg_c="Germany"), AIRPORTS)
    assert r == ("Germany", "registry", "India", "airport", "VIDP", "Pakistan", "airport", "OPKC")


def test_position_used_when_no_airport():
    r = fs.resolve(row(f_lat=28.6, f_lon=77.2, l_lat=24.86, l_lon=67.0, reg_c="India"), AIRPORTS)
    assert r[2:4] == ("India", "position") and r[5:7] == ("Pakistan", "position")


def test_unknown_airport_and_open_sea_stay_empty():
    r = fs.resolve(row(o_icao="ZZZZ", f_lat=0.0, f_lon=-30.0), AIRPORTS)
    assert r[2] is None and r[3] is None


def test_alt_prefers_geometric():
    assert fs._alt(35000, "34000") == 35000.0
    assert fs._alt(None, "ground") == 0.0


def test_stats_dates_default_and_swap():
    from adsb_backend import main_v3 as m
    d0, d1, notes = m._stats_dates(None, None)
    # No start date = all history (1c10df4 "Statistics - all history by default"), with a notice saying so.
    assert d0.isoformat() == "2000-01-01" and d1 == datetime.now(timezone.utc).date()
    assert any("all history" in n for n in notes)
    a = datetime(2026, 10, 5, tzinfo=timezone.utc)
    b = datetime(2026, 10, 1, tzinfo=timezone.utc)
    s0, s1, _ = m._stats_dates(a, b)
    assert s0 <= s1


def test_csv_line_defuses_formulas_but_not_numbers_or_dashes():
    from adsb_backend import main_v3 as m
    assert m._csv_line(["=SUM(A1)", "-5", "----", 'a,"b"', None]) == "'=SUM(A1),-5,----,\"a,\"\"b\"\"\",\r\n"
