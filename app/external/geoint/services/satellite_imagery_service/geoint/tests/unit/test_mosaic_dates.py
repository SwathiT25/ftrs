"""One picture, one date: a catalogue row that only aliases a file under another date is ignored."""
from datetime import date

import duckdb

from geoint.platform.mosaic_dates import drop_phantom_rows, file_date, phantom_row_sql

P = "/mnt/live/zoom_15/Mugu/mosaics/mosaic_{d}_zoom15.png"


def _rows():
    return [
        {"location_id": 48, "acquisition_date": "2026-09-25", "mosaic_path": P.format(d="2026-09-25")},
        {"location_id": 48, "acquisition_date": "2026-09-26", "mosaic_path": P.format(d="2026-09-27")},   # alias made by a scan
        {"location_id": 48, "acquisition_date": "2026-09-27", "mosaic_path": P.format(d="2026-09-27")},
        {"location_id": 48, "acquisition_date": "2026-09-28", "mosaic_path": "/x/historical.tif"},          # no date in the name: kept
        {"location_id": 7, "acquisition_date": "2026-01-02", "mosaic_path": P.format(d="2026-01-03")},      # alone under a wrong date: kept
    ]


def test_the_date_in_the_file_name():
    assert file_date(P.format(d="2026-09-27")) == date(2026, 9, 27)
    assert file_date("/x/historical.tif") is None and file_date(None) is None and file_date("mosaic_2026-13-45") is None


def test_the_alias_is_dropped_in_python():
    kept = [r["acquisition_date"] for r in drop_phantom_rows(_rows())]
    assert kept == ["2026-09-25", "2026-09-27", "2026-09-28", "2026-01-02"]


def test_the_alias_is_dropped_in_sql():
    c = duckdb.connect()
    c.execute("CREATE TABLE mosaics (location_id INTEGER, acquisition_date DATE, mosaic_path VARCHAR)")
    c.executemany("INSERT INTO mosaics VALUES (?, ?, ?)", [(r["location_id"], r["acquisition_date"], r["mosaic_path"]) for r in _rows()])
    got = [str(r[0]) for r in c.execute(f"SELECT acquisition_date FROM mosaics m WHERE NOT {phantom_row_sql('m', 'mosaics')} ORDER BY 1").fetchall()]
    assert got == ["2026-01-02", "2026-09-25", "2026-09-27", "2026-09-28"]
