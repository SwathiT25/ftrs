"""Step 0 probe: read-only. Prints structure and counts only; never credentials or hosts."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import db  # noqa: E402

conn = db.src_conn()
cur = conn.cursor()


def q(sql, args=None):
    cur.execute(sql, args)
    return cur.fetchall()


print("server:", q("select version()")[0][0].split(",")[0])
print("database:", q("select current_database()")[0][0], "| user is superuser:",
      q("select rolsuper from pg_roles where rolname=current_user")[0][0])
print("CREATE on database:", q("select has_database_privilege(current_user, current_database(), 'CREATE')")[0][0])
print("evg schema exists:", q("select count(*) from information_schema.schemata where schema_name=%s",
                              (db.EVG_SCHEMA,))[0][0] == 1)
print("read-only session:", q("show default_transaction_read_only")[0][0])

TABLES = ["scraped_articles", "scraped_articles_trusted", "satp_incidents", "satp_terrorism_updates",
          "satp_second_sight_articles", "gdelt_events", "gdelt_mentions"]
for t in TABLES:
    cols = q("select column_name, data_type from information_schema.columns "
             "where table_schema='raw' and table_name=%s order by ordinal_position", (t,))
    print(f"\nraw.{t}: {len(cols)} columns")
    print("  " + ", ".join(f"{c}:{d.replace('timestamp without time zone','ts').replace('timestamp with time zone','tstz').replace('character varying','varchar')}"
                           for c, d in cols))
    try:
        est = q("select reltuples::bigint from pg_class c join pg_namespace n on n.oid=c.relnamespace "
                "where n.nspname='raw' and c.relname=%s", (t,))[0][0]
        print("  approx rows:", est)
    except Exception as e:  # noqa: BLE001
        print("  rows: n/a", type(e).__name__)
