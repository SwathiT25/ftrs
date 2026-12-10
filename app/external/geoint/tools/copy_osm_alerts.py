#!/usr/bin/env python3
"""Copy the OpenStreetMap alerts (alerts.source = 'osm_change') from one geoint_master.duckdb into another.

An alert is identified by its key (`osm:<run>:<area>:<rule>`, kept in fortress_change_run_id), so running this twice adds nothing the second time.
New alert ids come from the target's own sequence (no clash with alerts the target raised meanwhile). The SOURCE is opened READ-ONLY.
Run it only with the target's backend STOPPED (DuckDB lets one process open the file), on a copy first when in doubt.
Usage (inside the backend image):  copy_osm_alerts.py SOURCE_MASTER.duckdb TARGET_MASTER.duckdb
"""
import sys

import duckdb

COLS = ("change_id, location_id, location_name, before_date, after_date, total_area_sq_m, changed_area_sq_m, changed_area_percent, created_at, "
        "is_read, email_sent, email_error, source, fortress_change_run_id, deep_link")


def main(src: str, dst: str) -> int:
    con = duckdb.connect(dst)
    con.execute(f"ATTACH '{src}' AS s (READ_ONLY)")
    before = con.execute("SELECT count(*) FROM main.alerts WHERE source = 'osm_change'").fetchone()[0]
    con.execute(
        f"INSERT INTO main.alerts ({COLS}) SELECT {COLS} FROM s.main.alerts x WHERE x.source = 'osm_change' "
        "AND x.fortress_change_run_id NOT IN (SELECT fortress_change_run_id FROM main.alerts WHERE source = 'osm_change' AND fortress_change_run_id IS NOT NULL) "
        "ORDER BY x.alert_id"
    )
    after = con.execute("SELECT count(*) FROM main.alerts WHERE source = 'osm_change'").fetchone()[0]
    print(f"osm alerts: {before} -> {after} (+{after - before})")
    con.execute("CHECKPOINT")
    con.close()
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
