#!/usr/bin/env python3
"""Apply / roll back the alert-table schema guard (see backend/schema_guard.py for the why).

    python scripts/alert_schema_guard.py status
    python scripts/alert_schema_guard.py apply    --yes --i-have-deployed-tolerant-code [--dry-run]
    python scripts/alert_schema_guard.py rollback --yes [--dry-run]

apply     1. adds the mail-claim flag columns (additive; nothing reads them until the code does),
          2. saves a copy of each control table (``<table>_guard_backup_<yyyymmdd>``; the small tables only),
          3. renames the watermark columns the schedulers read first, so OLDER code fails on its first query.
          Each database is changed in ONE transaction; running it twice changes nothing the second time.
rollback  renames the columns back (older code works again at once). The flag columns stay (harmless); add
          --drop-flags to remove them too.
status    shows, per database, which name each column currently has. Read-only.

DANGER: after ``apply`` every process that does not know the new names stops working for alerts / digests / the S2
alert poller. Deploy the tolerant code (this repository) to EVERY deployment you want to keep BEFORE applying, and
tell the owners of the others. --i-have-deployed-tolerant-code is the explicit confirmation.

Databases are reached with the DSNs already configured for the app (S2_NEWS_DSN, S2_PG_DSN in backend/.env); no
secret is printed. ``--news-schema`` / ``--alerts-schema`` let you rehearse on a copy in a scratch schema.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import schema_guard  # noqa: E402

IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def _dsn(key: str) -> str:
    from s2grid_backend import config
    return config.s2_news_dsn() if key == "news" else config.s2_dsn()


def _split(schema_default: str, table: str, schemas: dict) -> tuple[str, str]:
    """'alerts.poller_state' -> ('<alerts schema>', 'poller_state'); 'alert_sessions' -> ('<news schema>', ...)."""
    if "." in table:
        _, t = table.split(".", 1)
        return schemas["alerts"], t
    return schemas["news"], table


def _ident(*names: str) -> None:
    for n in names:
        if not IDENT.match(n):
            raise SystemExit(f"refusing unsafe identifier {n!r}")


def _columns(cur, schema: str, table: str) -> set[str]:
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s",
                (schema, table))
    return {r[0] for r in cur.fetchall()}


def status(schemas: dict) -> int:
    for key in ("news", "gdelt"):
        with psycopg.connect(_dsn(key), options="-c default_transaction_read_only=on") as conn, conn.cursor() as cur:
            print(f"[{key}]")
            for k, table, old, new in schema_guard.RENAMES:
                if k != key:
                    continue
                schema, t = _split("", table, schemas)
                cols = _columns(cur, schema, t)
                state = ("NEW name (older code is blocked)" if new in cols else
                         "old name (older code still runs)" if old in cols else "table or column not found")
                print(f"  {schema}.{t}: {old} -> {new}: {state}")
            for k, table, col, _typ in schema_guard.FLAGS:
                if k != key:
                    continue
                schema, t = _split("", table, schemas)
                print(f"  {schema}.{t}.{col}: {'present' if col in _columns(cur, schema, t) else 'missing'}")
    return 0


def apply(schemas: dict, dry_run: bool) -> int:
    stamp = dt.date.today().strftime("%Y%m%d")
    for key in ("news", "gdelt"):
        with psycopg.connect(_dsn(key)) as conn:
            with conn.cursor() as cur:
                cur.execute("SET lock_timeout = '10s'")
                print(f"[{key}]")
                done_backup = set()
                for k, table, col, typ in schema_guard.FLAGS:
                    if k != key:
                        continue
                    schema, t = _split("", table, schemas)
                    _ident(schema, t, col)
                    if col in _columns(cur, schema, t):
                        print(f"  flag {schema}.{t}.{col}: already there")
                        continue
                    print(f"  flag {schema}.{t}.{col}: ADD {typ}")
                    cur.execute(f"ALTER TABLE {schema}.{t} ADD COLUMN {col} {typ}")
                for k, table, old, new in schema_guard.RENAMES:
                    if k != key:
                        continue
                    schema, t = _split("", table, schemas)
                    _ident(schema, t, old, new)
                    cols = _columns(cur, schema, t)
                    if new in cols:
                        print(f"  rename {schema}.{t}.{old} -> {new}: already done")
                        continue
                    if old not in cols:
                        raise SystemExit(f"{schema}.{t} has neither {old} nor {new}; refusing to continue")
                    if (schema, t) not in done_backup:
                        bt = f"{t}_guard_backup_{stamp}"
                        _ident(bt)
                        print(f"  backup {schema}.{t} -> {schema}.{bt}")
                        cur.execute(f"CREATE TABLE IF NOT EXISTS {schema}.{bt} AS TABLE {schema}.{t}")
                        done_backup.add((schema, t))
                    print(f"  rename {schema}.{t}.{old} -> {new}")
                    cur.execute(f"ALTER TABLE {schema}.{t} RENAME COLUMN {old} TO {new}")
            if dry_run:
                conn.rollback()
                print("  (dry run: rolled back, nothing changed)")
            else:
                conn.commit()
                print("  committed")
    return 0


def rollback(schemas: dict, dry_run: bool, drop_flags: bool) -> int:
    for key in ("news", "gdelt"):
        with psycopg.connect(_dsn(key)) as conn:
            with conn.cursor() as cur:
                cur.execute("SET lock_timeout = '10s'")
                print(f"[{key}]")
                for k, table, old, new in schema_guard.RENAMES:
                    if k != key:
                        continue
                    schema, t = _split("", table, schemas)
                    _ident(schema, t, old, new)
                    cols = _columns(cur, schema, t)
                    if old in cols:
                        print(f"  rename {schema}.{t}.{new} -> {old}: already done")
                        continue
                    if new not in cols:
                        raise SystemExit(f"{schema}.{t} has neither {old} nor {new}; refusing to continue")
                    print(f"  rename {schema}.{t}.{new} -> {old}")
                    cur.execute(f"ALTER TABLE {schema}.{t} RENAME COLUMN {new} TO {old}")
                if drop_flags:
                    for k, table, col, _typ in schema_guard.FLAGS:
                        if k != key:
                            continue
                        schema, t = _split("", table, schemas)
                        _ident(schema, t, col)
                        print(f"  drop flag {schema}.{t}.{col}")
                        cur.execute(f"ALTER TABLE {schema}.{t} DROP COLUMN IF EXISTS {col}")
            if dry_run:
                conn.rollback()
                print("  (dry run: rolled back, nothing changed)")
            else:
                conn.commit()
                print("  committed")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("status", "apply", "rollback"))
    ap.add_argument("--yes", action="store_true", help="really change the database")
    ap.add_argument("--i-have-deployed-tolerant-code", action="store_true", dest="deployed")
    ap.add_argument("--dry-run", action="store_true", help="do everything, then roll the transaction back")
    ap.add_argument("--drop-flags", action="store_true", help="rollback only: also drop the flag columns")
    ap.add_argument("--news-schema", default="public")
    ap.add_argument("--alerts-schema", default="alerts")
    args = ap.parse_args(argv)
    _ident(args.news_schema, args.alerts_schema)
    schemas = {"news": args.news_schema, "alerts": args.alerts_schema}
    if args.command == "status":
        return status(schemas)
    if not (args.yes or args.dry_run):
        raise SystemExit("refusing to change anything without --yes (or use --dry-run)")
    if args.command == "apply":
        if not (args.deployed or args.dry_run):
            raise SystemExit("apply blocks every process that does not know the new column names. Deploy this "
                             "repository's code everywhere first, then pass --i-have-deployed-tolerant-code.")
        return apply(schemas, args.dry_run)
    return rollback(schemas, args.dry_run, args.drop_flags)


if __name__ == "__main__":
    sys.exit(main())
