#!/usr/bin/env python3
"""
ONE-OFF backfill: geopolitical / defence YouTube pull for the past week
======================================================================
Drives the vendored YOUTUBE1/scripts/keywordScraper_v4.py unmodified, but:

  * swaps in a curated keyword list (Nepal floods -- emphasis --, the reported
    US strike on Iran's Larak Island / Strait of Hormuz, Burma/Myanmar, PoJK
    protests, plus general latest geopolitics/defence) instead of
    config/youtube_keywords.json + the rotating 70-keyword batch,
  * widens the recency window from 1 day to 7 days (ranking still puts the
    newest -- today / yesterday / the day before -- at the top),
  * ignores + does not touch the production dedup cache
    (processed_keyword_videos.json) and batch-rotation state, so this run is
    independent of the scheduled main.py pipeline,
  * pulls more per keyword (20 search results, up to 10 videos commented).

Everything else is the real pipeline: it upserts into youtube_videos /
youtube_comments in shaktidb_social (10.10.116.215:13366) via the script's own
ON CONFLICT DO NOTHING / DO UPDATE, and writes the usual dated JSONL to
YOUTUBE1/output/.

With --embed it then runs embed_and_index.py (embed_ingest -> update_faiss_index)
so the new rows get their vector(1024) embedding and land in the FAISS index the
chatbot searches.

USAGE
-----
    python YOUTUBE1/scripts/oneoff_geopolitical_backfill.py            # scrape + ingest only
    python YOUTUBE1/scripts/oneoff_geopolitical_backfill.py --embed    # then embed + index
    python YOUTUBE1/scripts/oneoff_geopolitical_backfill.py --embed-only

Run from the social_media root with the project venv:
    .venv/bin/python YOUTUBE1/scripts/oneoff_geopolitical_backfill.py --embed
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

SOCIAL_MEDIA_ROOT = Path(__file__).resolve().parents[2]   # .../social_media
if str(SOCIAL_MEDIA_ROOT) not in sys.path:
    sys.path.insert(0, str(SOCIAL_MEDIA_ROOT))


# ---------------------------------------------------------------------------
# Curated keyword list for this one-off. Deliberately broad phrasings so the
# YouTube search-results scrape has recall; the script's own relevance filter
# (title/description must contain the discovery keyword) trims the noise, and
# freshness-dominant ranking keeps the last ~3 days on top.
# ---------------------------------------------------------------------------
KEYWORDS = [
    # --- Nepal floods (primary focus: today / yesterday / day-before + past week)
    "Nepal floods",
    "Nepal floods today",
    "Nepal floods latest news",
    "Nepal flood news",
    "Nepal flooding 2026",
    "Nepal monsoon floods",
    "Nepal flood death toll",
    "Nepal flood rescue",
    "Nepal flood relief",
    "Nepal flash floods",
    "Nepal landslide",
    "Nepal landslide today",
    "Kathmandu flood",
    "Nepal river flooding",
    "Koshi river flood",
    "Nepal weather disaster",
    "Nepal flood update",
    "Nepal bridge collapse flood",
    "Nepal rains flooding",
    "Nepal disaster today",

    # --- Reported US attack on Iran's Larak Island / Strait of Hormuz
    "US attack Larak Island",
    "Larak Island",
    "Larak Island Iran",
    "Larak Island strike",
    "US strike Iran Larak",
    "Strait of Hormuz attack",
    "US Iran strike",
    "US attack Iran",
    "US military strike Iran",
    "Iran US war news",

    # --- Burma / Myanmar
    "Burma news",
    "Myanmar news",
    "Myanmar news today",
    "Myanmar civil war",
    "Myanmar junta airstrike",
    "Myanmar military offensive",
    "Burma protests",
    "Myanmar latest news",
    "Rohingya news",
    "Myanmar resistance",

    # --- PoJK protests
    "PoJK protests",
    "PoJK protest news",
    "PoJK shutdown",
    "PoJK long march",
    "Muzaffarabad protest",
    "PoJK crackdown",
    "Pakistan occupied Kashmir protest",
    "Gilgit Baltistan protest",
    "PoJK awami action committee",
    "PoJK news today",

    # --- General latest geopolitics / defence
    "geopolitical news today",
    "defence news today",
    "breaking world news geopolitics",
    "South China Sea tensions",
    "Taiwan China tensions",
    "Israel Gaza war news",
    "Russia Ukraine war update",
    "India China border news",
    "Middle East war news",
    "global defence news",
]


def _run_scrape() -> None:
    import YOUTUBE1  # noqa: F401  (register package, load YOUTUBE1/.env side effects)
    from YOUTUBE1.scripts import keywordScraper_v4 as ks

    # ---- widen recency + volume for a backfill -----------------------------
    ks.LOOKBACK_DAYS = 7
    ks.LOOKBACK_HOURS = 24 * 7
    ks.DATE_FILTER_ENABLED = True
    ks.MAX_SEARCH_RESULTS_PER_KEYWORD = 20
    ks.MAX_VIDEOS_PER_KEYWORD_TO_COMMENT = 10
    ks.KEYWORDS_PER_RUN = 100_000

    # ---- feed our curated list, bypass the rotating batch + config file ----
    ks.get_current_keyword_batch = lambda: (0, list(KEYWORDS))

    # ---- stay independent of the scheduled pipeline's state files ----------
    #  - don't skip videos the production run already saw (re-pull the window)
    #  - don't overwrite processed_keyword_videos.json / batch state
    ks.load_processed_videos = lambda: {}
    ks.save_processed_videos = lambda data: None
    ks.save_batch_state = lambda start_index: None

    print(f"[oneoff] {len(KEYWORDS)} keywords | lookback {ks.LOOKBACK_DAYS}d | "
          f"{ks.MAX_SEARCH_RESULTS_PER_KEYWORD} results/kw | "
          f"{ks.MAX_VIDEOS_PER_KEYWORD_TO_COMMENT} videos/kw", flush=True)

    t0 = time.perf_counter()
    ks.main()
    print(f"[oneoff] scrape/ingest done in {(time.perf_counter() - t0) / 60:.1f} min",
          flush=True)


def _run_embed() -> int:
    """Embed pending rows then incrementally update the FAISS index, via the
    project's existing glue script (unmodified)."""
    print("[oneoff] running embed_and_index.py (embed_ingest -> update_faiss_index)",
          flush=True)
    proc = subprocess.run(
        [sys.executable, "embed_and_index.py"],
        cwd=str(SOCIAL_MEDIA_ROOT),
    )
    return proc.returncode


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--embed", action="store_true",
                    help="after scraping, embed new rows + update FAISS index")
    ap.add_argument("--embed-only", action="store_true",
                    help="skip scraping, only embed + update FAISS index")
    args = ap.parse_args()

    rc = 0
    if not args.embed_only:
        _run_scrape()
    if args.embed or args.embed_only:
        rc = _run_embed()
    sys.exit(rc)


if __name__ == "__main__":
    main()
