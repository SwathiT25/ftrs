"""Translate the non-English text the UI shows (own schema only):
    python tools/translate.py [--limit N] [--dry-run]              headlines, summaries, titles, actors (Gemma)
    python tools/translate.py --from-source [--dry-run]            take the titles and bodies already translated at the source (raw.*_translated); no model call
    python tools/translate.py --articles [--limit N] [--dry-run]   the full bodies of non-English articles (for the article popup); N articles per call, repeat until none are pending
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db, translate
if "--from-source" in sys.argv:
    # the translations already made at the source (raw.trustedsource_translated / raw.gdelt_translated) for the articles of the current events: no model call
    print(translate.import_source_translations(db.evg_conn(), db.src_conn(), dry_run="--dry-run" in sys.argv))
    sys.exit(0)
if "--articles" in sys.argv:
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 12
    while True:
        st = translate.translate_articles(db.evg_conn(), db.src_conn(), limit=limit, dry_run="--dry-run" in sys.argv)
        print(st, flush=True)
        if "--dry-run" in sys.argv or not st.get("articles_pending") or st.get("skipped") or not st.get("translated"):
            break
else:
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 600
    print(translate.translate_pending(db.evg_conn(), limit=limit, dry_run="--dry-run" in sys.argv))
