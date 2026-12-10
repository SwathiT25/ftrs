"""Create/upgrade the EVG schema. The only DDL this tool runs is inside evg_implementation_testing.

    python migrate.py            # apply sql/*.sql in order (idempotent)
    python migrate.py --check    # report only
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db  # noqa: E402

SQL_DIR = Path(__file__).resolve().parent / "sql"


def main(check_only: bool = False) -> int:
    files = sorted(SQL_DIR.glob("[0-9][0-9][0-9]_*.sql"))
    # Static guard: no migration may name another schema or issue schema/role DDL.
    for f in files:
        db.assert_evg_sql(re.sub(r"--[^\n]*", "", f.read_text()))

    conn = db.evg_conn()  # search_path is pinned to the EVG schema
    cur = conn.cursor()
    cur.execute("select count(*) from information_schema.schemata where schema_name=%s", (db.EVG_SCHEMA,))
    exists = cur.fetchone()[0] == 1
    print(f"schema {db.EVG_SCHEMA} exists: {exists}")
    if check_only:
        if exists:
            cur.execute("select count(*) from information_schema.tables where table_schema=%s", (db.EVG_SCHEMA,))
            print("tables:", cur.fetchone()[0])
        return 0
    if not exists:
        cur.execute(f"CREATE SCHEMA {db.EVG_SCHEMA}")  # the one place this name is created
        conn.commit()
        print("schema created")
    try:
        cur.execute("select version from schema_version")
        done = {r[0] for r in cur.fetchall()}
    except Exception:  # noqa: BLE001  (first run: the table is created by 001)
        conn.rollback()
        done = set()
    for f in files:
        if int(f.name[:3]) in done:
            print("already applied", f.name)
            continue
        # ALTER TABLE needs an exclusive lock for an instant: do not queue behind a long reader (which would also block everyone behind us)
        cur.execute("set lock_timeout = '10s'")
        for attempt in range(6):
            try:
                cur.execute(f.read_text())
                break
            except Exception as e:  # noqa: BLE001
                conn.rollback()
                if "lock timeout" not in str(e) or attempt == 5:
                    raise
                print(f"{f.name}: table busy, retrying ({attempt + 1}/5)")
                cur.execute("set lock_timeout = '10s'")
        cur.execute("insert into schema_version(version) values (%s) on conflict do nothing", (int(f.name[:3]),))
        conn.commit()
        print("applied", f.name)
    conn.commit()
    cur.execute("select table_name from information_schema.tables where table_schema=%s order by 1", (db.EVG_SCHEMA,))
    names = [r[0] for r in cur.fetchall()]
    print(f"{len(names)} objects:", ", ".join(names))
    return 0


if __name__ == "__main__":
    sys.exit(main("--check" in sys.argv))
