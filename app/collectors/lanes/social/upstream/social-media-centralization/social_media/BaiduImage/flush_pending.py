"""Insert rows saved when the DB was unreachable (old pending_inserts_*.json files).

    python flush_pending.py outputs/2026-10/pending_inserts_<run_id>.json

Same as `python push_to_db.py <file>`: 24h dedup, run record, file renamed *.done.
"""
import sys

from push_to_db import main

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python flush_pending.py <pending_inserts_*.json>")
    sys.exit(main(sys.argv[1:]))
