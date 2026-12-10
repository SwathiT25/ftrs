#!/usr/bin/env python3
"""Run the xmin freshness pass for one or all source tables and print the report (the baseline pass and the audit use --full).

  .venv/bin/python scripts/freshness.py [--table scraped_articles_trusted|scraped_articles] [--full]
Writes observations and window digests into the configured schema (staging: TMC_SCHEMA=tmc_stage). The production schema needs
--production and TMC_ALLOW_PRODUCTION_MIGRATION=1: it writes tmc.article_content_version / source_row_digest.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import resolve_dsn, schema_name  # noqa: E402
from tmc import db  # noqa: E402
from tmc.ingest import freshness  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--table", choices=list(freshness.DEFAULT_SPECS), default=None)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--production", action="store_true")
    a = ap.parse_args()
    dsn, s = resolve_dsn(), schema_name()
    if s == "tmc" and not (a.production and os.environ.get("TMC_ALLOW_PRODUCTION_MIGRATION") == "1"):
        raise SystemExit("refusing to write to the production schema 'tmc' without --production and TMC_ALLOW_PRODUCTION_MIGRATION=1")
    out = {}
    with db.connect(dsn) as conn:
        for t in ([a.table] if a.table else list(freshness.DEFAULT_SPECS)):
            out[t] = freshness.reconcile(conn, s, t, full=a.full, source="freshness_cli")
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
