#!/usr/bin/env python3
"""Create/refresh the pipeline schema (idempotent). Touches ONLY the configured schema (default `tmc`).

  --dry-run   run the whole DDL in a transaction and roll it back (default is to commit)
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import resolve_dsn, schema_name  # noqa: E402
from tmc import db, schema  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsn")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    dsn, s = resolve_dsn(a.dsn), schema_name()
    info = db.server_info(dsn)
    print(f"target: db={info['db']} user={info['usr']} schema={s} dry_run={a.dry_run}")
    with db.connect(dsn) as conn:
        schema.apply(conn, s)
        inv = schema.inventory(conn, s)
        missing = [t for t in schema.EXPECTED_TABLES if t not in inv] + \
                  [v for v in schema.EXPECTED_VIEWS if v not in inv]
        if missing:
            conn.rollback()
            print(f"FAILED: expected objects missing after DDL: {missing}")
            return 1
        if a.dry_run:
            conn.rollback()
            print("dry run: rolled back")
        else:
            conn.commit()
            print("committed")
    print(json.dumps(inv, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
