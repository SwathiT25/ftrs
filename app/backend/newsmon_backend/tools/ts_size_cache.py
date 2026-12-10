#!/usr/bin/env python3
"""Per-website data size for the Trusted Source table (read-only).

Reads the scraper's Postgres articles table, adds up the stored text per website and writes a small JSON
cache that the monitoring backend shows in the "Size of data" column. It never writes to the database and
never prints passwords.

  python ts_size_cache.py --discover     # list tables/columns it would use (nothing is calculated)
  python ts_size_cache.py                # calculate and write backend/data/ts_size_cache.json

Run it with a Python that has psycopg2 (e.g. ~/anjali/Translation/.venv/bin/python).
Settings come from the scraper's .env (POSTGRES_HOST/PORT/DB/USER/PASSWORD/SCHEMA/TABLE) unless overridden.
"""
import argparse, json, os, sys, tempfile
from datetime import datetime, timezone

DOMAIN_COLS = ("domain", "source_domain", "site_domain", "hostname", "host", "site", "website", "source_site")
URL_COLS = ("sourceurl", "url", "source_url", "article_url", "link", "page_url", "canonical_url")
TEXT_TYPES = ("text", "character varying", "character", "json", "jsonb")
HERE = os.path.dirname(os.path.abspath(__file__))


def read_env(path):
    env = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def ident(name):
    return '"' + name.replace('"', '""') + '"'


def connect(env):
    import psycopg2
    return psycopg2.connect(
        host=env["POSTGRES_HOST"], port=env.get("POSTGRES_PORT") or 5432, dbname=env["POSTGRES_DB"],
        user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"], connect_timeout=10,
        options="-c statement_timeout=180000 -c max_parallel_workers_per_gather=0 "
                "-c default_transaction_read_only=on -c application_name=monitoring_size_cache")


def columns(cur, schema, table):
    cur.execute("select column_name, data_type from information_schema.columns "
                "where table_schema=%s and table_name=%s order by ordinal_position", (schema, table))
    return cur.fetchall()


def pick(cols, wanted):
    names = {c[0].lower(): c[0] for c in cols}
    return next((names[w] for w in wanted if w in names), None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", default=os.getenv("TS_SCRAPER_ENV_FILE", "/home/sherya/anjali/website-scraper/.env"))
    ap.add_argument("--out", default=os.getenv("TS_SIZE_CACHE") or os.path.join(HERE, "..", "backend", "data", "ts_size_cache.json"))
    ap.add_argument("--schema"); ap.add_argument("--table")
    ap.add_argument("--domain-col"); ap.add_argument("--url-col")
    ap.add_argument("--text-cols", help="comma separated; default = every text/varchar/json column")
    ap.add_argument("--discover", action="store_true")
    a = ap.parse_args()

    env = read_env(a.env_file)
    schema = a.schema or env.get("POSTGRES_SCHEMA") or "public"
    table = a.table or env.get("POSTGRES_TABLE")
    if not table:
        sys.exit("No table: set POSTGRES_TABLE in the scraper .env or pass --table")
    conn = connect(env)
    cur = conn.cursor()
    cols = columns(cur, schema, table)
    if not cols:
        sys.exit(f"Table {schema}.{table} not found or has no columns")
    dom_col = a.domain_col or pick(cols, DOMAIN_COLS)
    url_col = a.url_col or pick(cols, URL_COLS)
    key_col = dom_col or url_col
    text_cols = [c.strip() for c in a.text_cols.split(",")] if a.text_cols else [c for c, t in cols if t in TEXT_TYPES]
    cur.execute("select reltuples::bigint, pg_size_pretty(pg_total_relation_size(c.oid)) from pg_class c "
                "join pg_namespace n on n.oid=c.relnamespace where n.nspname=%s and c.relname=%s", (schema, table))
    est = cur.fetchone()
    print(f"table: {schema}.{table}  rows~{est[0]}  size={est[1]}")
    print("columns:", ", ".join(f"{c}:{t}" for c, t in cols))
    print(f"website column: {key_col}  | size counted from: {', '.join(text_cols) or '(none)'}")
    if a.discover:
        return
    if not key_col or not text_cols:
        sys.exit("Cannot tell which column holds the website or the text. Run --discover and pass --domain-col / --text-cols.")

    dom = (f"lower(regexp_replace({ident(key_col)}::text, '^(https?://)?(www\\.)?([^/:?#]+).*$', '\\3'))")
    size = " + ".join(f"coalesce(octet_length({ident(c)}::text), 0)" for c in text_cols)
    sql = f"SELECT {dom} AS d, count(*) AS n, sum({size}) AS b FROM {ident(schema)}.{ident(table)} GROUP BY 1"
    cur.execute(sql)
    by_domain = {d: {"bytes": int(b or 0), "articles": int(n)} for d, n, b in cur.fetchall() if d}
    out = {"label": f"stored article text in database ({schema}.{table})",
           "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "columns_used": text_cols, "by_domain": by_domain}
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(a.out)), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(out, fh)
    os.replace(tmp, a.out)
    total = sum(v["bytes"] for v in by_domain.values())
    print(f"wrote {a.out}: {len(by_domain)} websites, {total/1048576:.1f} MB total")
    for d, v in sorted(by_domain.items(), key=lambda kv: -kv[1]["bytes"])[:5]:
        print(f"  {d}: {v['bytes']/1048576:.1f} MB, {v['articles']} articles")


if __name__ == "__main__":
    main()
