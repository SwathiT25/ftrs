"""One-shot clean-up of classification_master_aircraft_registry (2026-10-11).

  python registry_cleanup_v2.py            # dry run: counts only
  python registry_cleanup_v2.py --apply    # back up, merge, delete, normalise

Problems fixed (found 2026-10-11):
  * 505,821 rows (46 %) keyed by FR24's synthetic 8-character radar ids (plus ~35 other non-ICAO keys). They change per
    flight, so they can never match a later sighting, yet each carried a heuristic category/country that read back as a
    "stage-1 registry" fact. Deleted, except operator-verified rows.
  * 26,949 aircraft stored twice: the registry sync wrote lower-case keys, the ingestor/API upper-case. Merged into one
    upper-case row (operator-verified row wins; empty fields are filled from the other row; the survivor's own category
    is kept unless it has none and the other's category was confirmed by the feed or an operator).
  * every remaining lower-case key is renamed to upper-case so ON CONFLICT (icao24) upserts match.
Backups: classification_master_aircraft_registry_backup_20261011 (every deleted or merged row, original key case).
The sources are fixed in the same change (ingestor no longer learns non-ICAO keys; registry_sync writes upper-case
6-hex keys only), so the table does not regrow.
"""
import argparse
import os
import re
import sys
from collections import Counter

import psycopg2
import psycopg2.extras

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from backfill_mil_rules_v2 import db_url  # noqa: E402

TABLE = "flight_tracking_adsb.classification_master_aircraft_registry"
BACKUP = "flight_tracking_adsb.classification_master_aircraft_registry_backup_20261011"
HEX6 = re.compile(r"^[0-9A-Fa-f]{6}$")
EMPTY = (None, "", "Unknown", "unknown", "nan", "None")
FILL = ["registration", "manufacturer", "model", "typecode", "serial_number", "owner", "operator", "icao_aircraft_type",
        "year_built", "registered_until", "status", "country"]


def empty(v):
    return v in EMPTY


def merge_rows(a, b):
    """Merge two rows of the same aircraft. Returns (survivor_values: dict, loser_key). Pure; unit tested."""
    def rank(r):
        return (bool(r.get("is_user_verified")), r["icao24"] == r["icao24"].upper())
    keep, other = (a, b) if rank(a) >= rank(b) else (b, a)
    out = {"icao24": keep["icao24"].upper()}
    for col in FILL:
        out[col] = keep.get(col) if not empty(keep.get(col)) else (other.get(col) if not empty(other.get(col)) else keep.get(col))
    # category: the survivor's own; borrow only a feed/operator-confirmed one when it has none
    if empty(keep.get("category")) and other.get("category_source") in ("feed", "user") and not empty(other.get("category")):
        out["category"], out["category_source"], out["category_updated_at"] = other["category"], other["category_source"], other.get("category_updated_at")
    else:
        out["category"], out["category_source"], out["category_updated_at"] = keep.get("category"), keep.get("category_source"), keep.get("category_updated_at")
    out["is_vip"] = bool(keep.get("is_vip") or other.get("is_vip"))
    dates = [d for d in (keep.get("last_seen_date"), other.get("last_seen_date")) if not empty(d)]
    out["last_seen_date"] = max(dates) if dates else keep.get("last_seen_date")
    alts = sorted(set((keep.get("alternate_hexes") or []) + (other.get("alternate_hexes") or [])))
    out["alternate_hexes"] = alts or None
    ver = keep if keep.get("is_user_verified") else (other if other.get("is_user_verified") else keep)
    for col in ("is_user_verified", "verified_by", "verified_at", "verification_notes"):
        out[col] = ver.get(col)
    out["source"] = keep.get("source")
    return out, other["icao24"], keep["icao24"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = psycopg2.connect(db_url(), connect_timeout=10)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute(f"SELECT * FROM {TABLE}")
    rows = cur.fetchall()
    cols = list(rows[0].keys())
    groups = {}
    for r in rows:
        groups.setdefault(r["icao24"].upper(), []).append(r)
    dup = {k: v for k, v in groups.items() if len(v) > 1}
    junk = [r for r in rows if not HEX6.match(r["icao24"]) and not r["is_user_verified"]]
    kept_junk = [r for r in rows if not HEX6.match(r["icao24"]) and r["is_user_verified"]]
    lower_only = [r for k, v in groups.items() if len(v) == 1 for r in v if r["icao24"] != r["icao24"].upper() and HEX6.match(r["icao24"])]
    print(f"rows {len(rows):,}; duplicate groups {len(dup):,}; non-ICAO keys to delete {len(junk):,} "
          f"(operator-verified kept: {len(kept_junk)}); lower-case keys to rename {len(lower_only):,}")
    print("  non-ICAO key lengths:", dict(Counter(len(r['icao24']) for r in junk)))
    print("  junk rows by category:", dict(Counter(r.get('category') for r in junk).most_common(5)))
    if not args.apply:
        print("(dry run: nothing written)")
        return
    w = psycopg2.connect(db_url(), connect_timeout=10)
    wc = w.cursor()
    wc.execute(f"CREATE TABLE IF NOT EXISTS {BACKUP} AS SELECT * FROM {TABLE} WHERE false")
    already = set()
    wc.execute(f"SELECT icao24 FROM {BACKUP}")
    already = {r[0] for r in wc.fetchall()}
    to_backup = [r for r in junk if r["icao24"] not in already] + [r for v in dup.values() for r in v if r["icao24"] not in already]
    for i in range(0, len(to_backup), 2000):
        chunk = to_backup[i:i + 2000]
        psycopg2.extras.execute_values(wc, f"INSERT INTO {BACKUP} ({','.join(cols)}) VALUES %s",
                                       [tuple(r[c] for c in cols) for r in chunk], page_size=2000)
    w.commit()
    print(f"backed up {len(to_backup):,} rows to {BACKUP}")
    # 1. merge duplicates
    done = 0
    for k, (a, b) in ((k, v) for k, v in dup.items()):
        out, loser, survivor_key = merge_rows(a, b)
        wc.execute(f"DELETE FROM {TABLE} WHERE icao24 = %s", (loser,))
        sets = ", ".join(f"{c} = %s" for c in out if c != "icao24")
        wc.execute(f"UPDATE {TABLE} SET icao24 = %s, {sets} WHERE icao24 = %s",
                   [out["icao24"]] + [out[c] for c in out if c != "icao24"] + [survivor_key])
        done += 1
        if done % 2000 == 0:
            w.commit()
    w.commit()
    print(f"merged {done:,} duplicate pairs")
    # 2. delete non-ICAO junk
    keys = [r["icao24"] for r in junk]
    for i in range(0, len(keys), 20000):
        wc.execute(f"DELETE FROM {TABLE} WHERE icao24 = ANY(%s)", (keys[i:i + 20000],))
        w.commit()
    print(f"deleted {len(keys):,} non-ICAO rows")
    # 3. upper-case the remaining keys
    lk = [r["icao24"] for r in lower_only]
    for i in range(0, len(lk), 20000):
        wc.execute(f"UPDATE {TABLE} SET icao24 = upper(icao24) WHERE icao24 = ANY(%s)", (lk[i:i + 20000],))
        w.commit()
    print(f"upper-cased {len(lk):,} keys")
    wc.execute(f"SELECT count(*), count(*) FILTER (WHERE icao24 <> upper(icao24)), count(*) FILTER (WHERE icao24 !~ '^[0-9A-F]{{6}}$') FROM {TABLE}")
    print("after: rows, lower-case keys, non-ICAO keys =", wc.fetchone())
    w.commit()


if __name__ == "__main__":
    main()
