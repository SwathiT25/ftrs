#!/usr/bin/env python3
"""Remove test areas (and what only they produced) from an osm.duckdb before it goes to production.

Only areas created by a person (origin <> 'default') are candidates, and only the ones NAMED on the command line are removed: nothing is guessed.
Edits that also belong to another area stay. Demo rows ([DEMO] edits) are always removed.
Usage (inside the backend image):  clean_osm_store.py OSM.duckdb AREA_ID [AREA_ID ...]
"""
import sys

import duckdb


def main(path: str, areas: list[str]) -> int:
    con = duckdb.connect(path)
    have = {r[0]: r[1] for r in con.execute("SELECT area_id, origin FROM main.monitoring_osm_areas").fetchall()}
    for a in areas:
        if a not in have:
            print(f"area {a}: not present (nothing to do)")
        elif have[a] == "default":
            sys.exit(f"area {a} is a default (system) area: refusing to remove it")
    ids = [a for a in areas if a in have]
    marks = ",".join("?" for _ in ids)
    if ids:
        # edits that belong ONLY to the removed areas go with them; an edit that is also in another area stays
        only = con.execute(f"SELECT DISTINCT a.edit_key FROM main.monitoring_osm_edit_areas a WHERE a.area_id IN ({marks}) AND NOT EXISTS "
                           f"(SELECT 1 FROM main.monitoring_osm_edit_areas b WHERE b.edit_key = a.edit_key AND b.area_id NOT IN ({marks}))", ids + ids).fetchall()
        keys = [r[0] for r in only]
        n_links = con.execute(f"SELECT count(*) FROM main.monitoring_osm_edit_areas WHERE area_id IN ({marks})", ids).fetchone()[0]
        con.execute(f"DELETE FROM main.monitoring_osm_edit_areas WHERE area_id IN ({marks})", ids)
        for k in range(0, len(keys), 500):
            chunk = keys[k:k + 500]
            con.execute(f"DELETE FROM main.monitoring_osm_edits WHERE edit_key IN ({','.join('?' for _ in chunk)})", chunk)
        con.execute(f"DELETE FROM main.monitoring_osm_areas WHERE area_id IN ({marks})", ids)
        print(f"removed {n_links} edit links and {len(keys)} edits that belonged only to {ids}")
    demo = con.execute("SELECT count(*) FROM main.monitoring_osm_demo").fetchone()[0]
    con.execute("DELETE FROM main.monitoring_osm_demo")
    print(f"removed areas {ids}; demo rows removed: {demo}")
    con.execute("CHECKPOINT")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2:]))
