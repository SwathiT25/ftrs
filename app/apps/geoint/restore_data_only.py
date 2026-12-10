"""Restore a GeoInt nightly backup (DuckDB EXPORT folder) into a NEW database WITHOUT the access schema.

The backup's access.* tables are the source server's accounts, sessions, password history and MFA secrets: they are never
copied into a Fortress V.2 GeoInt (people sign in through our Fortress; GeoInt creates its own access tables on start).
  python restore_data_only.py <backup folder (holds export/)> <new .duckdb path>
Run with the GeoInt backend image (same DuckDB version as the backup), no network. Refuses to overwrite an existing database.
"""
import json
import re
import sys
from pathlib import Path

import duckdb

src, dst = Path(sys.argv[1]), Path(sys.argv[2])
exp = src / "export"
if dst.exists():
    sys.exit(f"{dst} exists: refusing to overwrite")
manifest = json.loads((src / "MANIFEST.json").read_text())["tables"]


def statements(text: str) -> list[str]:
    return [s.strip() for s in re.split(r";\s*\n", text) if s.strip()]


def is_access(stmt: str) -> bool:
    return '"access"' in stmt or re.search(r"\baccess\.", stmt) is not None


schema = [s for s in statements((exp / "schema.sql").read_text()) if not is_access(s)]
loads = []
for s in statements((exp / "load.sql").read_text()):
    if is_access(s):
        continue
    m = re.search(r"FROM '([^']+)'", s)
    if m:
        s = s.replace(m.group(1), str(exp / Path(m.group(1)).name))
    loads.append(s)

con = duckdb.connect(str(dst))
for s in schema:
    con.execute(s)
for s in loads:
    con.execute(s)
con.execute("CHECKPOINT")
bad = []
for full, rows in manifest.items():
    if full.startswith("access."):
        continue
    sch, tbl = full.split(".", 1)
    got = con.execute(f'SELECT count(*) FROM "{sch}"."{tbl}"').fetchone()[0]
    if got != rows:
        bad.append(f"{full}: {got} != {rows}")
left = con.execute("SELECT count(*) FROM information_schema.schemata WHERE schema_name = 'access'").fetchone()[0]
con.close()
kept = sum(1 for t in manifest if not t.startswith("access."))
print(f"restored {kept} tables (access schema left out: {sum(1 for t in manifest if t.startswith('access.'))} tables); access schema present: {bool(left)}")
if bad:
    sys.exit("row count mismatch: " + "; ".join(bad))
print("row counts match the backup manifest")
