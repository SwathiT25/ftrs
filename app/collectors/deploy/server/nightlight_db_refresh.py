"""Keep V.2's Night Light database a fresh, SAFE copy of production's (the dbsync service in nightlight.nas.yml).

Production's Night Light owns nightlight.duckdb on the NAS and writes it every night. V.2 must never open that file itself:
DuckDB locks the file it opens, so a second opener could block production's writer. Instead, every EVERY_S seconds:
  1. skip if production is mid-write (a .wal beside the file, or the file changed in the last QUIET_S seconds),
     or if our own copy is mid-write (a .wal beside ours), or if nothing changed since the last copy;
  2. copy the NAS file to a temp file beside ours, then re-check the source did not change during the copy;
  3. open the temp copy read-only and count every table (a torn copy fails here);
  4. keep the previous copy as nightlight.prev.duckdb and move the new one into place (atomic rename).
The NAS is mounted read-only, so nothing here can touch production's file. Only reads; never connects to any server.
Env: SRC (NAS file), DST (our file), EVERY_S (default 21600 = 6 h), QUIET_S (default 300), ONCE=1 for a single run.
"""
import json
import os
import shutil
import sys
import time

import duckdb

SRC = os.environ["SRC"]
DST = os.environ["DST"]
EVERY_S = int(os.environ.get("EVERY_S", "21600"))
QUIET_S = int(os.environ.get("QUIET_S", "300"))
STAMP = DST + ".src-stamp.json"


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def sig(path: str) -> dict:
    st = os.stat(path)
    return {"size": st.st_size, "mtime": st.st_mtime}


def counts(path: str) -> dict:
    con = duckdb.connect(path, read_only=True)
    try:
        tables = con.execute(
            "select table_schema, table_name from information_schema.tables where table_type = 'BASE TABLE'").fetchall()
        return {f"{s}.{t}": con.execute(f'select count(*) from "{s}"."{t}"').fetchone()[0] for s, t in tables}
    finally:
        con.close()


def once() -> str:
    if os.path.exists(SRC + ".wal"):
        return "skip: production is writing (WAL present)"
    before = sig(SRC)
    if time.time() - before["mtime"] < QUIET_S:
        return f"skip: production changed it less than {QUIET_S}s ago"
    if os.path.exists(DST + ".wal"):
        return "skip: our backend is writing its copy (WAL present)"
    try:
        if json.load(open(STAMP)) == before and os.path.exists(DST):
            return "skip: no change since the last copy"
    except (OSError, ValueError):
        pass
    tmp = DST + ".incoming"
    shutil.copyfile(SRC, tmp)
    if sig(SRC) != before or os.path.exists(SRC + ".wal"):
        os.remove(tmp)
        return "skip: production wrote during the copy; next round"
    try:
        n = counts(tmp)
    except Exception as exc:
        os.remove(tmp)
        return f"FAIL: the copy does not open ({type(exc).__name__}: {exc}); ours kept"
    if os.path.exists(DST):
        shutil.copyfile(DST, DST.replace(".duckdb", ".prev.duckdb"))
    os.replace(tmp, DST)
    with open(STAMP, "w") as f:
        json.dump(before, f)
    return f"copied {before['size']} bytes, {len(n)} tables, {sum(n.values())} rows"


if __name__ == "__main__":
    while True:
        try:
            log(once())
        except Exception as exc:
            log(f"FAIL: {type(exc).__name__}: {exc}")
        if os.environ.get("ONCE") == "1":
            sys.exit(0)
        time.sleep(EVERY_S)
