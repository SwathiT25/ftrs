"""Apply the location fallbacks to existing events (own schema only): first the GDELT tables, then the article text.
    python tools/relocate.py [--dry-run] [--samples N]"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db, gdelt_geo, text_geo
dry = "--dry-run" in sys.argv
n = int(sys.argv[sys.argv.index("--samples") + 1]) if "--samples" in sys.argv else 0
print("gdelt tables:", gdelt_geo.relocate_events(db.evg_conn(), db.src_conn(), dry_run=dry))
rr = text_geo.refine_events(db.evg_conn(), dry_run=dry, samples=n)
for s in rr.pop("samples", []):
    print("  refine", s)
print("place strings generic/ambiguous:", rr)
r = text_geo.relocate_events(db.evg_conn(), dry_run=dry, samples=n)
for s in r.pop("samples", []):
    print("  ", s)
print("article text:", r)
