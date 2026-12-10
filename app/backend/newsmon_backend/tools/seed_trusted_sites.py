#!/usr/bin/env python3
"""Copy the scraper's website list (config/urls.json) into the news database, once.

    NEWS_DB_URL=postgresql://... python tools/seed_trusted_sites.py /path/to/urls.json            # dry run: shows what would happen
    NEWS_DB_URL=postgresql://... python tools/seed_trusted_sites.py /path/to/urls.json --apply    # creates the tables and copies the sites

Use the urls.json from the machine where the scraper actually runs. A website whose domain is already in the
table is skipped, so running it again is safe. A dry run writes nothing at all.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from newsmon_backend import sites_store  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("urls_json", help="path to the scraper's config/urls.json")
    ap.add_argument("--apply", action="store_true", help="write to the database (default is a dry run)")
    args = ap.parse_args()
    if not os.getenv("NEWS_DB_URL"):
        print("Set NEWS_DB_URL first.", file=sys.stderr)
        return 2
    data = json.loads(Path(args.urls_json).read_text(encoding="utf-8"))
    entries, groups = data.get("urls", []), data.get("groups", {})
    result = sites_store.seed(entries, groups, apply=args.apply)
    print(f"{'APPLIED' if args.apply else 'DRY RUN (nothing written)'}: {result['entries']} websites in the file, {result['groups']} groups")
    print(f"  to add: {result['inserted']}   already in the database: {result['skipped_existing']}   unusable: {len(result['invalid'])}")
    for bad in result["invalid"]:
        print(f"  unusable: {bad['url']!r} - {bad['why']}")
    if not args.apply:
        print("Run again with --apply to copy them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
