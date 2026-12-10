"""Truncate the EVG test tables (own schema only) and clear the worker's working state. Keeps schema_version."""
import sys, shutil
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db
conn = db.evg_conn(); cur = conn.cursor()
cur.execute("select table_name from information_schema.tables where table_schema=%s and table_type='BASE TABLE' and table_name<>'schema_version'", (db.EVG_SCHEMA,))
names = [r[0] for r in cur.fetchall()]
sql = "TRUNCATE " + ", ".join(names) + " RESTART IDENTITY CASCADE"
db.assert_evg_sql(sql)
cur.execute(sql); conn.commit()
print("truncated", len(names), "tables")
st = Path(__file__).resolve().parent.parent / "state"
for d in ("work", "cache", "ticks"):
    shutil.rmtree(st / d, ignore_errors=True)
for f in ("progress.json", "last_dynamics.log", "last_group.log"):
    (st / f).unlink(missing_ok=True)
print("state cleared")
