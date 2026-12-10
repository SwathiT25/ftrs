import io
from datetime import datetime, timezone

from openpyxl import load_workbook

from adsb_backend import geofence_report as gr

UTC = timezone.utc
P1 = (datetime(2026, 10, 20, 4, 30, tzinfo=UTC), datetime(2026, 10, 20, 7, 30, tzinfo=UTC))
P2 = (datetime(2026, 10, 21, 4, 30, tzinfo=UTC), datetime(2026, 10, 21, 6, 0, tzinfo=UTC))          # the second window cut at "now"
OBS = [
    {"id": 1, "hex": "7a3071", "callsign": "PLA1", "aircraft_category": "Military", "lat": 25.0, "lon": 85.0, "alt_baro": 18000, "ground_speed": 400, "timestamp": datetime(2026, 10, 20, 5, 0, tzinfo=UTC)},
    {"id": 2, "hex": "7a3071", "callsign": "PLA1", "aircraft_category": "Military", "lat": 25.1, "lon": 85.1, "alt_baro": 19000, "ground_speed": 420, "timestamp": datetime(2026, 10, 20, 6, 0, tzinfo=UTC)},
    {"id": 3, "hex": "760a05", "callsign": "@evil", "aircraft_category": "UAV", "lat": 24.0, "lon": 84.0, "alt_baro": "ground", "timestamp": datetime(2026, 10, 21, 5, 0, tzinfo=UTC)},
]
REGISTRY = {"7A3071": {"owner": "PLAAF", "typecode": "Y20"}}


def test_each_observation_is_tagged_with_its_active_period():
    cols, rows = gr.observation_table(OBS, [P1, P2])
    assert [r["period"] for r in rows] == [1, 1, 2] and rows[2]["period_start"] == "2026-10-21T04:30:00+00:00"
    assert cols[:2] == ["hex", "callsign"] and cols[-2:] == ["period", "period_start"] and "id" not in cols
    assert rows[0]["timestamp"] == "2026-10-20T05:00:00+00:00"
    assert gr.period_of([P1, P2], datetime(2026, 10, 20, 8, 0, tzinfo=UTC)) is None             # between the windows


def test_aircraft_summary_first_last_counts_ranges_and_registry():
    rows = [dict(r, timestamp=r["timestamp"]) for r in OBS]
    cols, ac = gr.aircraft_summary(rows, REGISTRY)
    by = {a["hex"]: a for a in ac}
    a = by["7A3071"]
    assert a["observations"] == 2 and a["min_alt_ft"] == 18000 and a["max_alt_ft"] == 19000 and a["max_speed_kts"] == 420
    assert a["first_seen_inside"] == "2026-10-20T05:00:00+00:00" and a["last_seen_inside"] == "2026-10-20T06:00:00+00:00"
    assert a["registry_owner"] == "PLAAF" and a["registry_typecode"] == "Y20"
    assert by["760A05"]["min_alt_ft"] is None and by["760A05"]["observations"] == 1                # "ground" is not a number


def test_workbook_has_the_five_sheets_and_defuses_text():
    cols, obs = gr.observation_table(OBS, [P1, P2])
    ac_cols, ac = gr.aircraft_summary(OBS, REGISTRY)
    anomalies = [{"detected_at": "2026-10-20T05:10:00+00:00", "hex": "7a3071", "callsign": "PLA1", "anomaly_type": "altitude_jump", "rule_code": "RULE-021", "rule_name": "x",
                  "severity_level": "medium", "description": "=cmd", "detected_lat": 25.0, "detected_lon": 85.0, "inside_geofence": True, "audience": "shared"}]
    info = [{"period": 1, "from_utc": "a", "to_utc": "b", "effective": "e", "observations": 2, "aircraft": 1}]
    data = gr.build_xlsx([("Geofence", "G"), ("Note", "n")], info, ac_cols, ac, cols, obs, anomalies)
    wb = load_workbook(io.BytesIO(data), read_only=True)
    assert wb.sheetnames == ["Summary", "Active periods", "Aircraft", "Observations", "Anomalies"]
    rows = lambda n: [list(r) for r in wb[n].iter_rows(values_only=True)]
    assert rows("Summary")[0] == ["Geofence", "G"] and len(rows("Observations")) == 4 and len(rows("Aircraft")) == 3
    an = rows("Anomalies")
    assert an[0][:3] == ["detected_at", "hex", "callsign"] and an[1][an[0].index("description")] == "'=cmd" and an[1][an[0].index("inside_geofence")] is True
    ob = rows("Observations")
    assert ob[3][ob[0].index("callsign")] == "'@evil"


def test_empty_report_still_builds():
    data = gr.build_xlsx([("Geofence", "G")], [], [], [], [], [], [])
    wb = load_workbook(io.BytesIO(data), read_only=True)
    assert wb.sheetnames == ["Summary", "Active periods", "Aircraft", "Observations", "Anomalies"]
