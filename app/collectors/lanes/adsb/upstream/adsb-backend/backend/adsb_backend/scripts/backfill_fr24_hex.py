"""Backfill tactical_flight_history rows written with FR24's flight id as `hex`.

Until the fr24_scraper fix (commit 7078b02), FR24 rows stored FR24's 8-char flight id in `hex`.
This maps such rows to the aircraft's 24-bit ICAO hex through their registration, using
classification_master_aircraft_registry, but only when the registration has exactly one 6-char
icao24 there. Rows with no registration, or an ambiguous one, are left alone.

Reversible: each updated row keeps its old id in fr24_id, which is NULL on every row this touches.
    UPDATE flight_tracking_adsb.tactical_flight_history
       SET hex = fr24_id, fr24_id = NULL
     WHERE last_seen_source = 'FR24' AND length(fr24_id) = 8 AND length(hex) = 6
       AND timestamp < '<cutoff printed at start>';

Usage (ADSB_DATABASE_URL in the environment):
    python backfill_fr24_hex.py --start 2026-09-09 --end 2026-10-10 [--max-rows N] [--dry-run]
Work goes one UTC day at a time, newest first, one registration per statement.
"""
import argparse
import asyncio
import os
import re
import time
from datetime import date, datetime, timedelta, timezone

import asyncpg

HEX6 = re.compile(r"^[0-9A-F]{6}$")


def log(msg):
    print(f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S} {msg}", flush=True)


async def registry_map(conn, keys):
    """normalised registration -> icao hex, only when the registry has exactly one 6-char icao24."""
    rows = await conn.fetch(
        """SELECT upper(trim(registration)) AS reg,
                  array_agg(DISTINCT upper(icao24)) FILTER (WHERE length(icao24) = 6) AS hx
             FROM classification_master_aircraft_registry
            WHERE upper(trim(registration)) = ANY($1::text[])
            GROUP BY 1""",
        list(keys),
    )
    out = {}
    for r in rows:
        hx = [h for h in (r["hx"] or []) if HEX6.match(h)]
        if len(hx) == 1:
            out[r["reg"]] = hx[0]
    return out


async def day(conn, d0, args, totals):
    d1 = d0 + timedelta(days=1)
    t0 = time.monotonic()
    regs = await conn.fetch(
        """SELECT registration, count(*) AS n
             FROM tactical_flight_history
            WHERE timestamp >= $1 AND timestamp < $2
              AND length(hex) = 8 AND fr24_id IS NULL AND last_seen_source = 'FR24'
              AND coalesce(trim(registration), '') <> ''
            GROUP BY 1""",
        d0, d1,
    )
    if not regs:
        log(f"{d0:%Y-%m-%d}: no 8-char rows with a registration")
        return
    mapping = await registry_map(conn, {r["registration"].strip().upper() for r in regs})
    todo = [(r["registration"], mapping[r["registration"].strip().upper()], r["n"])
            for r in regs if r["registration"].strip().upper() in mapping]
    cand = sum(r["n"] for r in regs)
    mapped_rows = sum(n for _, _, n in todo)
    updated = 0
    if not args.dry_run:
        for raw_reg, hx, _ in todo:
            async with conn.transaction():
                res = await conn.execute(
                    """UPDATE tactical_flight_history
                          SET fr24_id = hex, hex = $2
                        WHERE registration = $1 AND timestamp >= $3 AND timestamp < $4
                          AND length(hex) = 8 AND fr24_id IS NULL AND last_seen_source = 'FR24'""",
                    raw_reg, hx, d0, d1,
                )
            updated += int(res.split()[-1])
            if args.max_rows and totals["updated"] + updated >= args.max_rows:
                break
            if args.pause:
                await asyncio.sleep(args.pause)
    totals["updated"] += updated
    totals["candidates"] += cand
    totals["mapped"] += mapped_rows
    log(f"{d0:%Y-%m-%d}: 8-char rows with reg {cand}, mappable {mapped_rows} "
        f"({len(todo)}/{len(regs)} regs), updated {updated}, {time.monotonic() - t0:.0f}s")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True, help="first UTC day (inclusive), YYYY-MM-DD")
    ap.add_argument("--end", required=True, help="last UTC day (exclusive), YYYY-MM-DD")
    ap.add_argument("--max-rows", type=int, default=0, help="stop after this many updated rows (pilot)")
    ap.add_argument("--pause", type=float, default=0.05, help="seconds between registrations")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-growth-gb", type=float, default=5.0,
                    help="stop when the table's total size grows more than this from the start")
    args = ap.parse_args()
    conn = await asyncpg.connect(os.environ["ADSB_DATABASE_URL"], timeout=15)
    await conn.execute("SET search_path = flight_tracking_adsb, public; "
                       "SET statement_timeout = '60s'; SET lock_timeout = '5s'")
    if args.dry_run:
        await conn.execute("SET default_transaction_read_only = on")
    log(f"backfill start (cutoff for rollback: {datetime.now(timezone.utc).isoformat()}) "
        f"{args.start}..{args.end} dry_run={args.dry_run} max_rows={args.max_rows}")
    size_sql = "SELECT pg_total_relation_size('flight_tracking_adsb.tactical_flight_history')"
    size0 = await conn.fetchval(size_sql)
    log(f"table size at start: {size0 / 1e9:.2f} GB (guard: +{args.max_growth_gb} GB)")
    totals = {"updated": 0, "candidates": 0, "mapped": 0}
    d = date.fromisoformat(args.end) - timedelta(days=1)
    stop = date.fromisoformat(args.start)
    while d >= stop:
        d0 = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        try:
            await day(conn, d0, args, totals)
        except Exception as e:  # keep going; a day can be re-run (the WHERE clause is idempotent)
            log(f"{d:%Y-%m-%d}: ERROR {type(e).__name__}: {e}")
        if args.max_rows and totals["updated"] >= args.max_rows:
            break
        grown = (await conn.fetchval(size_sql) - size0) / 1e9
        log(f"table growth so far: {grown:+.2f} GB, rows updated so far: {totals['updated']}")
        if grown > args.max_growth_gb:
            log(f"STOP: growth {grown:.2f} GB exceeds the guard; resume later with --end {d:%Y-%m-%d}")
            break
        d -= timedelta(days=1)
    log(f"backfill done: candidates {totals['candidates']}, mappable {totals['mapped']}, "
        f"updated {totals['updated']}")
    await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
