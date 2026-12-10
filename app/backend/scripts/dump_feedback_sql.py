#!/usr/bin/env python3
"""Dump all feedback-module tables to plain .sql for local restore.

Generates standalone CREATE TABLE statements (no dependency on app_users /
migration DO blocks), then TRUNCATE + INSERT data.

Usage:
    python backend/scripts/dump_feedback_sql.py
"""

from __future__ import annotations

import json
import os
import re
import zipfile
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import psycopg2
import psycopg2.extras

# FK-safe create/load order (parents before children)
TABLES = (
    "feedback_modules",
    "feedback_question_groups",
    "feedback_email_settings",
    "app_feedback",
    "feedback_batches",
    "feedback_questions",
    "feedback_email_routes",
    "feedback_items",
    "feedback_item_images",
    "feedback_clarifications",
    "feedback_question_answers",
    "feedback_email_log",
    "feedback_audit_log",
)

_ENV_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


def read_env(path: Path) -> dict[str, str]:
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


def sql_literal(val) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, int) and not isinstance(val, bool):
        return str(val)
    if isinstance(val, float):
        return "NULL" if val != val else repr(val)
    if isinstance(val, Decimal):
        return format(val, "f")
    if isinstance(val, datetime):
        return "'" + val.isoformat().replace("'", "''") + "'::timestamptz"
    if isinstance(val, date):
        return "'" + val.isoformat() + "'::date"
    if isinstance(val, time):
        return "'" + val.isoformat() + "'::time"
    if isinstance(val, UUID):
        return "'" + str(val) + "'::uuid"
    if isinstance(val, (bytes, memoryview)):
        return "'\\x" + bytes(val).hex() + "'::bytea"
    if isinstance(val, list):
        return "ARRAY[" + ", ".join(sql_literal(x) for x in val) + "]"
    if isinstance(val, dict):
        s = json.dumps(val, ensure_ascii=False)
        return "'" + s.replace("'", "''") + "'::jsonb"
    return "'" + str(val).replace("'", "''") + "'"


def table_columns(cur, table: str) -> list[str]:
    cur.execute(
        """
        SELECT a.attname AS column_name
        FROM pg_catalog.pg_attribute a
        JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname = %s
          AND a.attnum > 0
          AND NOT a.attisdropped
        ORDER BY a.attnum
        """,
        (table,),
    )
    return [r["column_name"] for r in cur.fetchall()]


def table_sequences(cur, table: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for col in table_columns(cur, table):
        cur.execute(
            "SELECT pg_get_serial_sequence(%s, %s) AS seq",
            (f"public.{table}", col),
        )
        seq = cur.fetchone()["seq"]
        if seq:
            found.append((col, seq))
    return found


def emit_create_table(cur, table: str) -> list[str]:
    """Build CREATE TABLE from live catalog. Skip FKs to app_users."""
    cur.execute(
        """
        SELECT
            a.attname AS column_name,
            pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
            a.attnotnull AS not_null,
            pg_get_expr(ad.adbin, ad.adrelid) AS column_default,
            CASE WHEN a.attidentity = 'a' THEN 'ALWAYS'
                 WHEN a.attidentity = 'd' THEN 'BY DEFAULT'
                 ELSE NULL END AS identity,
            EXISTS (
              SELECT 1
              FROM pg_depend d
              JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S'
              WHERE d.refobjid = a.attrelid
                AND d.refobjsubid = a.attnum
                AND d.deptype = 'a'   -- auto serial ownership
            ) AS is_serial
        FROM pg_catalog.pg_attribute a
        JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_catalog.pg_attrdef ad
          ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
        WHERE n.nspname = 'public'
          AND c.relname = %s
          AND a.attnum > 0
          AND NOT a.attisdropped
        ORDER BY a.attnum
        """,
        (table,),
    )
    cols = cur.fetchall()

    col_defs = []
    for c in cols:
        name = c["column_name"]
        typ = c["data_type"]
        default = c["column_default"]
        pieces = [f'    "{name}"']

        # Prefer BIGSERIAL/SERIAL when owned by a sequence and type is int/bigint
        if c["is_serial"] and typ in ("integer", "bigint", "smallint"):
            serial = {
                "smallint": "SMALLSERIAL",
                "integer": "SERIAL",
                "bigint": "BIGSERIAL",
            }[typ]
            pieces.append(serial)
            # serial implies NOT NULL + default; still emit NOT NULL for clarity
            if c["not_null"]:
                pieces.append("NOT NULL")
        elif c["identity"]:
            pieces.append(typ)
            pieces.append(f"GENERATED {c['identity']} AS IDENTITY")
            if c["not_null"]:
                pieces.append("NOT NULL")
        else:
            pieces.append(typ)
            if c["not_null"]:
                pieces.append("NOT NULL")
            if default is not None and not c["is_serial"]:
                # skip nextval defaults already covered by SERIAL
                if "nextval(" not in default:
                    pieces.append(f"DEFAULT {default}")

        col_defs.append(" ".join(pieces))

    # Primary key
    cur.execute(
        """
        SELECT a.attname
        FROM pg_index i
        JOIN pg_class c ON c.oid = i.indrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey)
        WHERE n.nspname = 'public'
          AND c.relname = %s
          AND i.indisprimary
        ORDER BY array_position(i.indkey, a.attnum)
        """,
        (table,),
    )
    pk = [r["attname"] for r in cur.fetchall()]
    if pk:
        col_defs.append(
            "    PRIMARY KEY (" + ", ".join(f'"{p}"' for p in pk) + ")"
        )

    # CHECK constraints (table-level / column checks), skip NOT NULL
    cur.execute(
        """
        SELECT con.conname, pg_get_constraintdef(con.oid) AS def
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname = %s
          AND con.contype = 'c'
        ORDER BY con.conname
        """,
        (table,),
    )
    for r in cur.fetchall():
        # pg_get_constraintdef returns "CHECK (...)"
        col_defs.append(f"    CONSTRAINT \"{r['conname']}\" {r['def']}")

    # UNIQUE constraints (not the PK)
    cur.execute(
        """
        SELECT con.conname, pg_get_constraintdef(con.oid) AS def
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname = %s
          AND con.contype = 'u'
        ORDER BY con.conname
        """,
        (table,),
    )
    for r in cur.fetchall():
        col_defs.append(f"    CONSTRAINT \"{r['conname']}\" {r['def']}")

    lines = [
        f'CREATE TABLE IF NOT EXISTS public."{table}" (',
        ",\n".join(col_defs),
        ");",
        "",
    ]
    return lines


def _feedback_foreign_keys(cur) -> list[dict]:
    cur.execute(
        """
        SELECT
            con.conname,
            rel.relname AS table_name,
            pg_get_constraintdef(con.oid) AS def
        FROM pg_constraint con
        JOIN pg_class rel ON rel.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = rel.relnamespace
        JOIN pg_class frel ON frel.oid = con.confrelid
        JOIN pg_namespace fn ON fn.oid = frel.relnamespace
        WHERE n.nspname = 'public'
          AND fn.nspname = 'public'
          AND con.contype = 'f'
          AND rel.relname = ANY(%s)
          AND frel.relname = ANY(%s)
        ORDER BY rel.relname, con.conname
        """,
        (list(TABLES), list(TABLES)),
    )
    return [dict(r) for r in cur.fetchall()]


def emit_drop_feedback_foreign_keys(cur) -> list[str]:
    lines = [
        "-- Drop feedback-internal FKs (so data load needs no superuser / replication_role)"
    ]
    for r in _feedback_foreign_keys(cur):
        lines.append(
            f'ALTER TABLE public."{r["table_name"]}" '
            f'DROP CONSTRAINT IF EXISTS "{r["conname"]}";'
        )
    lines.append("")
    return lines


def emit_add_feedback_foreign_keys(cur) -> list[str]:
    lines = ["-- Re-add foreign keys within feedback tables only (app_users FKs omitted)"]
    for r in _feedback_foreign_keys(cur):
        lines.append(
            f'ALTER TABLE public."{r["table_name"]}" '
            f'DROP CONSTRAINT IF EXISTS "{r["conname"]}";'
        )
        lines.append(
            f'ALTER TABLE public."{r["table_name"]}" '
            f'ADD CONSTRAINT "{r["conname"]}" {r["def"]};'
        )
    lines.append("")
    return lines


def emit_indexes(cur) -> list[str]:
    """Non-constraint indexes on feedback tables."""
    cur.execute(
        """
        SELECT indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = 'public'
          AND tablename = ANY(%s)
          AND indexname NOT IN (
            SELECT con.conname
            FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relname = ANY(%s)
          )
        ORDER BY tablename, indexname
        """,
        (list(TABLES), list(TABLES)),
    )
    lines = ["-- Indexes"]
    for r in cur.fetchall():
        # Make idempotent
        ddl = r["indexdef"]
        if ddl.startswith("CREATE UNIQUE INDEX "):
            ddl = ddl.replace("CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ", 1)
        elif ddl.startswith("CREATE INDEX "):
            ddl = ddl.replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1)
        lines.append(ddl + ";")
    lines.append("")
    return lines


def dump_table_inserts(cur, table: str) -> tuple[list[str], int]:
    cols = table_columns(cur, table)
    col_list = ", ".join(f'"{c}"' for c in cols)
    order = "id" if "id" in cols else cols[0]
    cur.execute(f'SELECT * FROM public."{table}" ORDER BY "{order}"')
    rows = cur.fetchall()
    lines = [f"-- ---------- {table}: {len(rows)} rows ----------"]
    if not rows:
        lines += ["-- (empty)", ""]
        return lines, 0

    # One row per INSERT — avoids huge multi-row statements (screenshots)
    # and makes psql ON_ERROR_STOP point at the exact failing row.
    for r in rows:
        vals = ", ".join(sql_literal(r[c]) for c in cols)
        lines.append(
            f'INSERT INTO public."{table}" ({col_list}) VALUES ({vals});'
        )
    lines.append("")
    return lines, len(rows)


def main() -> int:
    script_dir = Path(__file__).resolve().parent
    backend_dir = script_dir.parent
    repo_root = backend_dir.parent
    env_file = Path(os.environ.get("ENV_FILE", backend_dir / ".env"))
    env = read_env(env_file)

    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    out_dir = repo_root / "backups" / "feedback" / f"sql_dump_{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_sql = out_dir / "feedback_all_tables.sql"
    latest_sql = repo_root / "backups" / "feedback" / "feedback_all_tables.sql"
    zip_path = repo_root / "backups" / "feedback" / f"feedback_sql_dump_{stamp}.zip"

    conn = psycopg2.connect(
        host=env["NEWS_PG_HOST"],
        port=int(env.get("NEWS_PG_PORT") or "5432"),
        user=env["NEWS_PG_USER"],
        password=env["NEWS_PG_PASSWORD"],
        dbname=env["NEWS_PG_DBNAME"],
    )
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    cur.execute(
        """
        SELECT tablename FROM pg_tables
        WHERE schemaname = 'public' AND tablename = ANY(%s)
        """,
        (list(TABLES),),
    )
    present = {r["tablename"] for r in cur.fetchall()}
    missing = [t for t in TABLES if t not in present]
    if missing:
        raise SystemExit(f"missing tables: {missing}")

    parts: list[str] = []
    parts.append("-- Fotress SNSF — feedback module full SQL dump (schema + data)")
    parts.append(f"-- Created (UTC): {datetime.now(timezone.utc).isoformat()}")
    parts.append(
        f"-- Source: {env['NEWS_PG_USER']}@{env['NEWS_PG_HOST']}:"
        f"{env.get('NEWS_PG_PORT')}/{env['NEWS_PG_DBNAME']}"
    )
    parts.append("-- Tables: " + ", ".join(TABLES))
    parts.append("--")
    parts.append("-- Local restore (empty DB is fine — app_users NOT required):")
    parts.append("--   psql -h localhost -U <user> -d <dbname> -v ON_ERROR_STOP=1 \\")
    parts.append("--        -f feedback_all_tables.sql")
    parts.append("--")
    parts.append("-- This file:")
    parts.append("--   1) CREATE TABLE IF NOT EXISTS for all 13 feedback tables")
    parts.append("--   2) Load data (no session_replication_role — works as normal user)")
    parts.append("--   3) Add feedback-internal FKs + indexes + reset sequences")
    parts.append("--   4) Print row counts so you can confirm data loaded")
    parts.append("")

    parts.append("-- =============================================================================")
    parts.append("-- SCHEMA (tables only — FKs added AFTER data)")
    parts.append("-- =============================================================================")
    parts.append("")

    create_count = 0
    for table in TABLES:
        print(f"  DDL {table}", flush=True)
        parts.append(f"-- {table}")
        parts.extend(emit_create_table(cur, table))
        create_count += 1

    # If a previous restore already added FKs, drop them before truncate/load.
    parts.extend(emit_drop_feedback_foreign_keys(cur))
    parts.extend(emit_indexes(cur))

    parts.append("-- =============================================================================")
    parts.append("-- DATA")
    parts.append("-- =============================================================================")
    parts.append("")
    # Autocommit-friendly: each statement commits on its own when not in a
    # transaction block. Avoid one giant BEGIN — a mid-file error used to
    # roll back ALL inserts and leave empty tables.
    parts.append("TRUNCATE TABLE")
    parts.append("  " + ",\n  ".join(f'public."{t}"' for t in TABLES))
    parts.append("RESTART IDENTITY;")
    parts.append("")

    manifest = []
    for table in TABLES:
        lines, n = dump_table_inserts(cur, table)
        parts.extend(lines)
        manifest.append({"table": table, "rows": n})
        print(f"  DATA {table}: {n} rows", flush=True)

        # per-table data file
        cols = table_columns(cur, table)
        col_list = ", ".join(f'"{c}"' for c in cols)
        order = "id" if "id" in cols else cols[0]
        cur.execute(f'SELECT * FROM public."{table}" ORDER BY "{order}"')
        rows = cur.fetchall()
        single = [
            f"-- {table}: schema + data",
            *emit_create_table(cur, table),
            f'TRUNCATE TABLE public."{table}" RESTART IDENTITY;',
        ]
        for r in rows:
            vals = ", ".join(sql_literal(r[c]) for c in cols)
            single.append(
                f'INSERT INTO public."{table}" ({col_list}) VALUES ({vals});'
            )
        for col, _seq in table_sequences(cur, table):
            single.append(
                f"SELECT setval(pg_get_serial_sequence('public.{table}', '{col}'), "
                f"COALESCE((SELECT MAX(\"{col}\") FROM public.\"{table}\"), 1), true);"
            )
        single.append("")
        (out_dir / f"{table}.sql").write_text("\n".join(single) + "\n", encoding="utf-8")

    parts.append("-- =============================================================================")
    parts.append("-- FKs + sequences + verify")
    parts.append("-- =============================================================================")
    parts.append("")
    parts.extend(emit_add_feedback_foreign_keys(cur))

    parts.append("-- Reset sequences (resolved on the target database)")
    for table in TABLES:
        for col, _seq in table_sequences(cur, table):
            parts.append(
                f"SELECT setval(pg_get_serial_sequence('public.{table}', '{col}'), "
                f"COALESCE((SELECT MAX(\"{col}\") FROM public.\"{table}\"), 1), true);"
            )
    parts.append("")
    parts.append("-- Row-count check (should be non-zero for most tables)")
    parts.append("SELECT 'app_feedback' AS table_name, COUNT(*) AS rows FROM public.app_feedback")
    for table in TABLES:
        if table == "app_feedback":
            continue
        parts.append(
            f"UNION ALL SELECT '{table}', COUNT(*) FROM public.\"{table}\""
        )
    parts.append("ORDER BY 1;")
    parts.append("")

    text = "\n".join(parts) + "\n"
    out_sql.write_text(text, encoding="utf-8")
    latest_sql.write_text(text, encoding="utf-8")

    # Sanity: count CREATE TABLE in output
    creates = text.count("CREATE TABLE IF NOT EXISTS")
    (out_dir / "manifest.json").write_text(
        json.dumps(
            {
                "stamp": stamp,
                "create_table_statements": creates,
                "tables_expected": len(TABLES),
                "file": str(out_sql),
                "latest": str(latest_sql),
                "tables": manifest,
                "total_rows": sum(m["rows"] for m in manifest),
                "bytes": out_sql.stat().st_size,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(out_dir.iterdir()):
            zf.write(p, arcname=f"feedback_sql_dump_{stamp}/{p.name}")
        zf.write(latest_sql, arcname="feedback_all_tables.sql")

    conn.close()
    print(f"CREATE_TABLE_COUNT={creates} (expected {len(TABLES)})")
    print(f"SQL={out_sql}")
    print(f"LATEST={latest_sql}")
    print(f"ZIP={zip_path}")
    print(f"SIZE={out_sql.stat().st_size} bytes")
    if creates < len(TABLES):
        raise SystemExit("dump missing CREATE TABLE statements")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
