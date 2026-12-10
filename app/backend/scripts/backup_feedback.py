#!/usr/bin/env python3
"""Daily backup of all Feedback-module tables in the news Postgres DB.

Uses psycopg2 (not pg_dump) so a local client older than the server still works.

Usage:
    python backend/scripts/backup_feedback.py
    RETAIN_DAYS=14 python backend/scripts/backup_feedback.py
    ENV_FILE=... OUT_DIR=... python backend/scripts/backup_feedback.py

Cron example (every day at 02:15):
    15 2 * * * /usr/bin/python3 /home/narayan/projects/ntxx/Fotress_SNSF/backend/scripts/backup_feedback.py \
      >> /home/narayan/projects/ntxx/Fotress_SNSF/backups/feedback/backup.log 2>&1
"""

from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
import psycopg2.extras

# Keep in sync with backend/feedback_backend/migrations/*.sql
FEEDBACK_TABLES = (
    "app_feedback",
    "feedback_modules",
    "feedback_batches",
    "feedback_items",
    "feedback_item_images",
    "feedback_clarifications",
    "feedback_email_settings",
    "feedback_email_routes",
    "feedback_email_log",
    "feedback_audit_log",
    "feedback_question_groups",
    "feedback_questions",
    "feedback_question_answers",
)

_ENV_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def die(msg: str) -> None:
    log(f"ERROR: {msg}")
    sys.exit(1)


def read_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=value lines without shell-sourcing (values may contain spaces)."""
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _ENV_LINE.match(line)
        if not m:
            continue
        key, value = m.group(1), m.group(2)
        if (value.startswith('"') and value.endswith('"')) or (
            value.startswith("'") and value.endswith("'")
        ):
            value = value[1:-1]
        out[key] = value
    return out


def resolve_paths() -> tuple[Path, Path, int]:
    script_dir = Path(__file__).resolve().parent
    backend_dir = script_dir.parent
    repo_root = backend_dir.parent
    env_file = Path(os.environ.get("ENV_FILE", backend_dir / ".env"))
    out_dir = Path(os.environ.get("OUT_DIR", repo_root / "backups" / "feedback"))
    retain = int(os.environ.get("RETAIN_DAYS", "30"))
    return env_file, out_dir, retain


def pg_connect(env: dict[str, str]):
    host = env.get("NEWS_PG_HOST") or die("NEWS_PG_HOST missing")
    user = env.get("NEWS_PG_USER") or die("NEWS_PG_USER missing")
    password = env.get("NEWS_PG_PASSWORD") or die("NEWS_PG_PASSWORD missing")
    dbname = env.get("NEWS_PG_DBNAME") or die("NEWS_PG_DBNAME missing")
    port = int(env.get("NEWS_PG_PORT") or "5432")
    return psycopg2.connect(
        host=host, port=port, user=user, password=password, dbname=dbname
    ), {
        "host": host,
        "port": port,
        "user": user,
        "dbname": dbname,
    }


def dump_table_csv(cur, table: str, path: Path) -> int:
    """Write one table as gzipped CSV (HEADER). Returns row count."""
    # COPY ... TO STDOUT is the fastest reliable path and handles escaping.
    sql = f"COPY public.{table} TO STDOUT WITH (FORMAT csv, HEADER true, ENCODING 'UTF8')"
    with gzip.open(path, "wt", encoding="utf-8", newline="") as fh:
        cur.copy_expert(sql, fh)
    # Recount via SQL — COPY doesn't return n from copy_expert reliably across drivers.
    cur.execute(f"SELECT COUNT(*) AS n FROM public.{table}")
    return int(cur.fetchone()["n"])


def dump_schema_snapshot(cur, path: Path) -> None:
    """Record column definitions so a restore knows the dump's shape."""
    cur.execute(
        """
        SELECT c.relname AS table_name,
               a.attnum AS ordinal_position,
               a.attname AS column_name,
               pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
               a.attnotnull AS not_null,
               pg_get_expr(ad.adbin, ad.adrelid) AS column_default
        FROM pg_catalog.pg_attribute a
        JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_catalog.pg_attrdef ad
          ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
        WHERE n.nspname = 'public'
          AND c.relkind = 'r'
          AND a.attnum > 0
          AND NOT a.attisdropped
          AND c.relname = ANY(%s)
        ORDER BY c.relname, a.attnum
        """,
        (list(FEEDBACK_TABLES),),
    )
    rows = [dict(r) for r in cur.fetchall()]
    path.write_text(json.dumps(rows, indent=2, default=str) + "\n", encoding="utf-8")


def prune_old(out_dir: Path, retain_days: int) -> None:
    if retain_days <= 0:
        return
    cutoff = time.time() - retain_days * 86400
    for child in out_dir.iterdir():
        if not child.is_dir() or child.name == "latest":
            continue
        try:
            if child.stat().st_mtime < cutoff:
                shutil.rmtree(child)
                log(f"Pruned {child.name}")
        except OSError as exc:
            log(f"Could not prune {child.name}: {exc}")


def main() -> int:
    env_file, out_dir, retain_days = resolve_paths()
    if not env_file.is_file():
        die(f"env file not found: {env_file}")

    env = read_env_file(env_file)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    workdir = out_dir / stamp
    data_dir = workdir / "csv"
    data_dir.mkdir(parents=True, exist_ok=True)

    conn, meta = pg_connect(env)
    log(
        f"Backing up {len(FEEDBACK_TABLES)} feedback tables from "
        f"{meta['user']}@{meta['host']}:{meta['port']}/{meta['dbname']}"
    )
    log(f"Output: {workdir}")

    counts: dict[str, int] = {}
    try:
        with conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                # Fail fast if a table is missing
                cur.execute(
                    """
                    SELECT tablename FROM pg_tables
                    WHERE schemaname = 'public' AND tablename = ANY(%s)
                    """,
                    (list(FEEDBACK_TABLES),),
                )
                present = {r["tablename"] for r in cur.fetchall()}
                missing = [t for t in FEEDBACK_TABLES if t not in present]
                if missing:
                    die(f"tables not found: {', '.join(missing)}")

                dump_schema_snapshot(cur, workdir / "schema_columns.json")

                for table in FEEDBACK_TABLES:
                    dest = data_dir / f"{table}.csv.gz"
                    n = dump_table_csv(cur, table, dest)
                    counts[table] = n
                    size = dest.stat().st_size
                    log(f"  {table}: {n} rows ({size} bytes compressed)")
    finally:
        conn.close()

    # Also write a single TSV index of counts for quick grepping
    manifest = {
        "stamp": stamp,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "host": meta["host"],
        "port": meta["port"],
        "dbname": meta["dbname"],
        "user": meta["user"],
        "tables": counts,
        "format": "csv.gz via COPY ... TO STDOUT",
        "restore_hint": (
            "Ensure schema exists (run feedback_backend migrations), then for each file: "
            "gunzip -c csv/<table>.csv.gz | psql ... -c "
            "\"\\copy public.<table> FROM STDIN WITH (FORMAT csv, HEADER true)\""
        ),
    }
    (workdir / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )

    latest = out_dir / "latest"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(stamp)

    prune_old(out_dir, retain_days)
    log(f"Pruned backups older than {retain_days} days" if retain_days > 0 else "Retention disabled")
    log("Done.")
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
