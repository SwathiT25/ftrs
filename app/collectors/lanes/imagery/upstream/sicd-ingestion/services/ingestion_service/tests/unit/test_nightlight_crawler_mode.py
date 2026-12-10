"""The crawler mode of the night-light feed (own DuckDB, scheduler switch, state folder, Live-layout mirror): opt-in, so GeoInt Dev's default behaviour is untouched."""
import json
import os
from pathlib import Path
import pytest
from ingestion_service.platform.errors import NotConfigured
from ingestion_service.runner.feed import run_feed
from ingestion_service.runner.ledger import Ledger
from ingestion_service.workers import nightlight as nl


class Sink:
    def __init__(self): self.units = []
    def send(self, units): self.units += units


class Known:
    def __init__(self, nights=None): self.nights = nights or {}
    def get(self): return {"nights": self.nights}


def night(root: Path, day: str, sat="noaa21", valid=500, qa=True, png=True, csv=None, masks=False, size=8):
    y, m, d = day.split("-")
    tif = root / "nightly" / y / m / f"vnl_{sat}_{y}{m}{d}_radiance.tif"
    tif.parent.mkdir(parents=True, exist_ok=True)
    tif.write_bytes(b"x" * size)
    if qa:
        q = root / "qa"; q.mkdir(exist_ok=True)
        (q / f"qa_{sat}_{y}{m}{d}.json").write_text(json.dumps({"granules_processed": 4, "surviving_clean_pixels": valid}))
    if png:
        (root / "pngs_bright").mkdir(exist_ok=True); (root / "pngs_bright" / f"{day}.png").write_bytes(b"\x89PNG")
    if masks:
        for k in ("cloud", "quality"):
            (root / "pngs_masks" / k).mkdir(parents=True, exist_ok=True); (root / "pngs_masks" / k / f"{day}.png").write_bytes(b"\x89PNG")
    if csv is not None:
        (root / "nightly_catalogue.csv").write_text("date,satellite,granules,valid_cells,mean_radiance_nW,output_tif,qa_json\n" + "\n".join(csv) + "\n")
    return tif


def feed(root, known=None, sink=None, **kw):
    return nl.NightLightFeed(nl.NightScanner(str(root)), Known(known), sink or Sink(), attempts=1, base=0, cap=0, **kw)


def test_duckdb_known_nights_and_sink_register_like_live(tmp_path):
    import duckdb
    from ingestion_service.workers.nightlight import DuckDbKnownNights, DuckDbNightSink
    db = tmp_path / "nightlight.duckdb"
    c = duckdb.connect(str(db))
    c.execute("""CREATE TABLE nightlight_nights (night_date DATE NOT NULL, satellite VARCHAR NOT NULL, version VARCHAR NOT NULL, tif_path VARCHAR NOT NULL,
        granules INTEGER NOT NULL DEFAULT 0, valid_cells BIGINT NOT NULL DEFAULT 0, mean_radiance DOUBLE NOT NULL DEFAULT 0, west DOUBLE, south DOUBLE, east DOUBLE, north DOUBLE,
        display_png VARCHAR, cloud_png VARCHAR, quality_png VARCHAR, qa_path VARCHAR, registered_at TIMESTAMP NOT NULL, PRIMARY KEY (night_date, satellite))""")
    c.close()
    assert DuckDbKnownNights(str(db)).get() == {"nights": {}}
    unit = {"key": "nl:2026-12-07:v1", "payload": {"date": "2026-12-07", "version": "v1", "satellites": [
        {"satellite": "noaa20", "tif": "nights/2026/2026-12-07/noaa20_2026-12-07_radiance.tif", "granules": 3, "valid_cells": 10, "mean_radiance_nw": 1.5}]}}
    sink = DuckDbNightSink(str(db), str(tmp_path))
    sink.send([unit]); sink.send([unit])                                   # twice: one row (replace, not duplicate)
    assert DuckDbKnownNights(str(db)).get() == {"nights": {"2026-12-07": {"noaa20": "v1"}}}
    c = duckdb.connect(str(db), read_only=True)
    assert c.execute("select tif_path from nightlight_nights").fetchone()[0] == f"{tmp_path.as_posix()}/nights/2026/2026-12-07/noaa20_2026-12-07_radiance.tif"      # a full path, as Live stores it




def test_auto_state_is_off_by_default_and_keeps_live_style_bookkeeping(tmp_path):
    from datetime import datetime
    from ingestion_service.infrastructure.nightlight.auto_state import AutoState, IST
    a = AutoState(tmp_path)
    assert a.status()["enabled"] is False                                              # OFF by default: switching it on is a cutover step
    a.toggle(True); assert a.status()["enabled"] is True and a.status()["next_run_at"]
    a.toggle(False); assert a.status()["enabled"] is False and a.status()["next_run_at"] is None; a.toggle(True)
    # before the daily hour (06:00 IST) the newest finished night is the one before yesterday; after it, yesterday's
    assert a.candidate_nights(3, datetime(2026, 12, 8, 5, 0, tzinfo=IST)) == ["2026-12-04", "2026-12-05", "2026-12-06"]
    assert a.candidate_nights(3, datetime(2026, 12, 8, 7, 0, tzinfo=IST)) == ["2026-12-05", "2026-12-06", "2026-12-07"]
    a.mark_attempts(["2026-12-07"]); a.mark_attempts(["2026-12-07"])
    assert a.night_state()["2026-12-07"]["attempts"] == 2
    a.stop("2026-12-07"); assert a.stopped() == {"2026-12-07"}; a.resume("2026-12-07"); assert a.stopped() == set()
    a.record_downloads(["2026-12-07"]); a.record_run("SUCCESS", ["2026-12-07"])
    st = a.toggle(True); assert st["enabled"] and st["last_status"] == "SUCCESS" and st["last_download_date"] == "2026-12-07" and st["next_run_at"]
    assert AutoState(tmp_path).enabled()                                    # persisted in the crawler's own file


def test_a_scheduled_run_does_nothing_while_the_scheduler_is_off_but_a_started_run_works(tmp_path):
    from ingestion_service.workers.nightlight import NightLightFeed
    f = feed(tmp_path, sink=Sink())
    f.gated, f.state_dir = True, str(tmp_path / "state")
    f.auto().toggle(False)
    r = run_feed(f, Ledger(":memory:"))                                      # a scheduled run (no options)
    assert r.status == "idle" and r.rows_out == 0
    f.auto().toggle(True)
    assert run_feed(f, Ledger(":memory:")).status != "idle"


def test_the_crawlers_own_database_is_created_and_seeded_once(tmp_path):
    import duckdb
    from ingestion_service.infrastructure.nightlight.auto_state import ensure_db, NIGHTLIGHT_DDL
    seed = tmp_path / "live.duckdb"
    c = duckdb.connect(str(seed)); c.execute(NIGHTLIGHT_DDL)
    c.execute("insert into nightlight_nights values ('2026-12-07','noaa20','v','t.tif',1,2,3.0,null,null,null,null,null,null,null,null,now())"); c.close()
    own = ensure_db(str(tmp_path / "crawler" / "nightlight.duckdb"), str(seed))
    d = duckdb.connect(own); assert d.execute("select count(*) from nightlight_nights").fetchone()[0] == 1
    d.execute("delete from nightlight_nights"); d.close()
    ensure_db(own, str(seed))                                                # not copied again
    s = duckdb.connect(str(seed), read_only=True); assert s.execute("select count(*) from nightlight_nights").fetchone()[0] == 1      # the seed itself is never changed


def test_a_night_the_owner_lacks_is_sent_again_and_an_unreachable_owner_never_stops_the_run(tmp_path):
    class Duck:
        def get(self): return {"nights": {"2026-11-20": {"noaa21": "v1"}, "2026-11-21": {"noaa21": "v2"}}}

    class Owner:
        def __init__(self, fail=False): self.fail = fail
        def get(self):
            if self.fail:
                raise RuntimeError("backend-nl is restarting")
            return {"nights": {"2026-11-20": {"noaa21": "hash-of-the-owner"}}}

    both = nl.OwnerAndDuckKnownNights(Duck(), Owner()).get()["nights"]
    assert both == {"2026-11-20": {"noaa21": "v1"}, "2026-11-21": {}}              # the owner has only the 20th: the 21st is built and sent again
    assert nl.OwnerAndDuckKnownNights(Duck(), Owner(fail=True)).get()["nights"]["2026-11-21"] == {"noaa21": "v2"}

    seen = []

    class Rec:
        def __init__(self, name): self.name = name
        def send(self, units): seen.append((self.name, [u["key"] for u in units]))

    nl.DuckDbAndOwnerSink(Rec("duckdb"), Rec("owner")).send([{"key": "nl:2026-11-21:x"}])
    assert seen == [("duckdb", ["nl:2026-11-21:x"]), ("owner", ["nl:2026-11-21:x"])]


def test_a_scheduled_run_with_every_night_complete_is_ok_and_asks_nasa_for_nothing(tmp_path, monkeypatch):
    class Source:
        def login(self): pass
        def search(self, *a, **k): raise AssertionError("NASA must not be asked when nothing is due")
        def download(self, *a, **k): raise AssertionError("nothing to download")

    f = feed(tmp_path, sink=Sink())
    f.source, f.data_dir, f.gated, f.state_dir = Source(), str(tmp_path), True, str(tmp_path / "state")
    f.auto().toggle(True)
    monkeypatch.setattr(nl, "night_due", lambda *a, **k: (False, "complete"))
    r = run_feed(f, Ledger(":memory:"))
    assert r.status == "ok", r.stages


def test_live_layout_history_is_scanned_and_a_night_the_database_has_is_only_handed_to_the_owner(tmp_path):
    for d in ("2026-11-19", "2026-11-20"):
        t = tmp_path / "raw" / "nightly" / "2026" / "11" / f"vnl_noaa21_{d.replace('-', '')}_radiance.tif"
        t.parent.mkdir(parents=True, exist_ok=True); t.write_bytes(b"x")
    assert list(nl.NightScanner(str(tmp_path)).nights()) == ["2026-11-19", "2026-11-20"]       # NightLight_Live's folder layout is read too

    seen = []

    class Rec:
        def __init__(self, name): self.name = name
        def send(self, units): seen.append((self.name, [u["key"] for u in units]))

    class Have:
        def get(self): return {"nights": {"2026-11-19": {"noaa21": "v19"}}}

    unit = lambda d, v: {"key": f"nl:{d}:h", "payload": {"date": d, "version": "h", "satellites": [{"satellite": "noaa21", "version": v}]}}
    nl.DuckDbAndOwnerSink(Rec("duckdb"), Rec("owner"), Have()).send([unit("2026-11-19", "v19"), unit("2026-11-20", "v20")])
    assert seen == [("duckdb", ["nl:2026-11-20:h"]), ("owner", ["nl:2026-11-19:h", "nl:2026-11-20:h"])]


def test_the_scheduler_default_can_be_set_on_by_the_deployment(tmp_path, monkeypatch):
    from ingestion_service.infrastructure.nightlight.auto_state import AutoState
    monkeypatch.setenv("INGEST_NIGHTLIGHT_SCHEDULER_DEFAULT", "on")
    assert AutoState(tmp_path).status()["enabled"] is True


def test_the_seed_is_not_copied_while_live_has_uncommitted_changes(tmp_path):
    import duckdb
    from ingestion_service.infrastructure.nightlight.auto_state import ensure_db, NIGHTLIGHT_DDL
    seed = tmp_path / "live.duckdb"
    c = duckdb.connect(str(seed)); c.execute(NIGHTLIGHT_DDL)
    c.execute("insert into nightlight_nights values ('2026-12-07','noaa20','v','t.tif',1,2,3.0,null,null,null,null,null,null,null,null,now())"); c.close()
    wal = tmp_path / "live.duckdb.wal"; wal.write_bytes(b"x")                 # Live is mid-write
    own = tmp_path / "crawler" / "nightlight.duckdb"
    ensure_db(str(own), str(seed))
    assert not own.exists() and not (own.parent / "nightlight.duckdb.incoming").exists()      # nothing created: the next call seeds it
    wal.unlink()
    ensure_db(str(own), str(seed))
    d = duckdb.connect(str(own), read_only=True); assert d.execute("select count(*) from nightlight_nights").fetchone()[0] == 1; d.close()


def test_a_broken_seed_is_refused(tmp_path):
    from ingestion_service.infrastructure.nightlight.auto_state import ensure_db
    seed = tmp_path / "live.duckdb"; seed.write_bytes(b"not a database")
    own = tmp_path / "crawler" / "nightlight.duckdb"
    ensure_db(str(own), str(seed))
    assert not own.exists() and not (own.parent / "nightlight.duckdb.incoming").exists()
