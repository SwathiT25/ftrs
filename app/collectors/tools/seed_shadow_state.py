"""Copy crawler CHECKPOINT rows (not data) from production into the shadow DB, so a shadow run resumes where the live
crawler is instead of from the beginning (without it SATP walked from 01/01/2000, one day every 2 s).

Reads production READ-ONLY (default_transaction_read_only, read-only session) and prints INSERT ... ON CONFLICT DO
NOTHING statements on stdout; pipe them into the shadow DB:

  python tools/seed_shadow_state.py --targets targets.ini --section news --tables raw.satp_scheduler_state \
    | docker exec -i <shadow-pg> psql -U shadow -d shadow_news -v ON_ERROR_STOP=1

Only small state tables belong here (refuses more than --max-rows rows per table).
"""
import argparse, configparser, re, sys
import psycopg2
from psycopg2 import sql

STATE_TABLES = {"news": ["raw.satp_scheduler_state"]}   # known checkpoints; GDELT keeps its own in a file (first run = last hour)
# Tables whose EMPTINESS triggers a full historical backfill (SATP live_extraction.py bootstrap: "if table_is_empty -> ingest
# from 2000"). One sentinel row each (the newest by primary key) keeps shadow from backfilling; subtract 1 when comparing.
SENTINEL_TABLES = {"news": ["raw.satp_terrorism_updates", "raw.satp_incidents", "raw.satp_documents",
                            "raw.satp_second_sight_articles", "raw.satp_assessment", "raw.satp_militant_groups"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--targets", required=True); ap.add_argument("--section", required=True)
    ap.add_argument("--tables", nargs="*"); ap.add_argument("--max-rows", type=int, default=1000)
    ap.add_argument("--sentinels", nargs="*", help="tables to seed with ONE newest row (default: known for the section)")
    a = ap.parse_args()
    tables = a.tables or STATE_TABLES.get(a.section, [])
    sentinels = a.sentinels if a.sentinels is not None else SENTINEL_TABLES.get(a.section, [])
    cfg = configparser.ConfigParser(); cfg.read(a.targets); s = cfg[a.section]
    con = psycopg2.connect(host=s["host"], port=s["port"], dbname=s["dbname"], user=s["user"], password=s.get("password") or None,
                           connect_timeout=10, application_name="prodready_seed_shadow_readonly",
                           options="-c default_transaction_read_only=on -c statement_timeout=30000")
    con.set_session(readonly=True, autocommit=True)
    cur = con.cursor()
    for t in tables:
        if not re.fullmatch(r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*", t):
            sys.exit(f"bad table name {t!r}")
        schema, name = t.split(".")
        ident = sql.Identifier(schema, name)
        cur.execute(sql.SQL("select count(*) from {}").format(ident))
        n = cur.fetchone()[0]
        if n > a.max_rows:
            sys.exit(f"{t}: {n} rows > --max-rows {a.max_rows}; this tool copies checkpoints, not data")
        cur.execute(sql.SQL("select * from {}").format(ident))
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        print(f"-- {t}: {len(rows)} checkpoint row(s) from production (read-only)")
        for r in rows:
            stmt = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT DO NOTHING;").format(
                ident, sql.SQL(", ").join(map(sql.Identifier, cols)), sql.SQL(", ").join(sql.Placeholder() * len(cols)))
            print(cur.mogrify(stmt, r).decode())
        print(f"-- {t} done", file=sys.stderr)
    for t in sentinels:
        if not re.fullmatch(r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*", t):
            sys.exit(f"bad table name {t!r}")
        schema, name = t.split(".")
        ident = sql.Identifier(schema, name)
        cur.execute("""select a.attname from pg_index i join pg_attribute a on a.attrelid=i.indrelid and a.attnum = any(i.indkey)
                       where i.indrelid = %s::regclass and i.indisprimary order by a.attnum""", (f'"{schema}"."{name}"',))
        pk = [r[0] for r in cur.fetchall()]
        if not pk:
            sys.exit(f"{t}: no primary key, cannot pick the newest row")
        cur.execute(sql.SQL("select * from {} order by {} desc limit 1").format(ident, sql.SQL(", ").join(map(sql.Identifier, pk))))
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        print(f"-- {t}: sentinel ({len(rows)} row, newest by {pk}) so the crawler does not backfill an empty table")
        for r in rows:
            stmt = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT DO NOTHING;").format(
                ident, sql.SQL(", ").join(map(sql.Identifier, cols)), sql.SQL(", ").join(sql.Placeholder() * len(cols)))
            print(cur.mogrify(stmt, r).decode())
    con.close()


if __name__ == "__main__":
    main()
