"""Landing -> app copy check (plan S3 "compare counts, hashes and freshness"). Runs on the app side.

For every table landing publishes: rows on each side, highest _ingest_seq on each side, and the newest _collected_at
on the app side. Prints one line per table and a summary; exit 1 if any table is behind by more than --max-rows.
Read-only on both sides (default_transaction_read_only). Uses the puller account for landing.

usage: LANDING_DSN=... APP_DSN=... python -m importer.lagcheck [--max-rows 0]
"""
from __future__ import annotations
import argparse, os, sys
import psycopg2

RO = "-c default_transaction_read_only=on -c statement_timeout=60000"


def main() -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--max-rows", type=int, default=0); a = ap.parse_args()
    land = psycopg2.connect(os.environ["LANDING_DSN"], options=RO, application_name="appside.lagcheck")
    app = psycopg2.connect(os.environ["APP_DSN"], options=RO, application_name="appside.lagcheck")
    lq, aq = land.cursor(), app.cursor()
    lq.execute("SELECT schemaname, tablename FROM pg_publication_tables WHERE pubname='landing_pub' ORDER BY 1, 2")
    behind = 0
    for sch, t in lq.fetchall():
        q = f'SELECT count(*), coalesce(max(_ingest_seq), 0) FROM "{sch}"."{t}"'
        lq.execute(q); ln, ls = lq.fetchone()
        aq.execute(q + "", ()); an, as_ = aq.fetchone()
        aq.execute(f'SELECT max(_collected_at) FROM "{sch}"."{t}"'); fresh = aq.fetchone()[0]
        if ln or an:
            state = "OK" if ln - an <= a.max_rows else "BEHIND"
            behind += state == "BEHIND"
            print(f"{state:6} {sch}.{t:42} landing {ln:>9} app {an:>9}  seq {ls}/{as_}  newest {fresh:%d/%m %H:%M:%S}" if fresh
                  else f"{state:6} {sch}.{t:42} landing {ln:>9} app {an:>9}")
    print(f"{behind} table(s) behind")
    return 1 if behind else 0


if __name__ == "__main__":
    sys.exit(main())
