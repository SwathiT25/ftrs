import json
import os
import time

from collectors.collector import YARSCollector
from utils.logger import setup_logging


def main():
    logger, log_file = setup_logging()
    start_time = time.time()

    logger.info("YARS RSS Intelligence System Started")

    results = []
    per_keyword_stats = []
    keywords = [
        # Education
        "neet", "cbse", "education",

        # Defence
        "drdo", "indian army", "defence news",

        # Finance
        "finance india", "stock market", "nifty", "sensex",

        # Technology
        "artificial intelligence", "machine learning", "cybersecurity",

        # Economy
        "startup", "business", "commerce",

        # Politics
        "election protest", "political protest",

        # Public Sentiment
        "public opinion", "government policy",

        # Disasters
        "flood warning", "earthquake news",

        # Security
        "terror attack", "security incident",

        # Trends
        "viral news", "breaking event"
    ]

    try:
        collector = YARSCollector()

        logger.info("Total Keywords Loaded: %d", len(keywords))

        results, per_keyword_stats = collector.collect_keywords(
            keywords,
            limit=10,
        )

        if not results:
            logger.warning("No results returned from collector.")
            results = []

    except KeyboardInterrupt:
        logger.warning("Process interrupted by user.")

    except Exception:
        # logger.exception() records the full traceback in the log file,
        # not just the one-line str(e) the old print(f"Error: {e}") gave you -
        # that's the difference between "something failed" and being able to
        # actually see WHERE it failed after the fact.
        logger.exception("ERROR OCCURRED DURING COLLECTION")

    finally:
        duration = time.time() - start_time

        n_stale = sum(1 for k in per_keyword_stats if k["status"] == "stale_no_new_data")
        n_failed = sum(1 for k in per_keyword_stats if k["status"] == "failed")
        n_collected = sum(1 for k in per_keyword_stats if k["status"] == "collected")

        logger.info("=" * 30)
        logger.info("COLLECTION COMPLETE")
        logger.info("=" * 30)
        logger.info("Keywords Processed   : %d", len(keywords))
        logger.info("Keywords Collected   : %d (fresh data saved)", n_collected)
        logger.info("Keywords Stale       : %d (0 new posts this run - kept old output file, see below)", n_stale)
        logger.info("Keywords Failed      : %d (0 posts, no prior output file either)", n_failed)
        logger.info("Total Posts Saved    : %d", len(results))
        logger.info("Execution Time       : %.2f sec", duration)
        logger.info("=" * 30)

        if n_stale:
            stale_keywords = [k["keyword"] for k in per_keyword_stats if k["status"] == "stale_no_new_data"]
            logger.warning(
                "%d keyword(s) got 0 NEW posts this run and are still showing their OLD "
                "output file (likely rate-limited - see [WARN] lines above for each): %s",
                n_stale, ", ".join(stale_keywords),
            )

        # A structured, machine-readable twin of the log file - same run,
        # easy to diff against a previous run's summary without parsing text.
        summary_path = os.path.join("logs", "last_run_summary.json")
        os.makedirs("logs", exist_ok=True)
        with open(summary_path, "w", encoding="utf-8") as f:
            json.dump({
                "keywords_processed": len(keywords),
                "keywords_collected": n_collected,
                "keywords_stale": n_stale,
                "keywords_failed": n_failed,
                "total_posts_saved": len(results),
                "execution_time_sec": round(duration, 2),
                "per_keyword": per_keyword_stats,
                "log_file": log_file,
            }, f, indent=2, ensure_ascii=False)
        logger.info("Structured run summary: %s", summary_path)

        logger.info("YARS system shutdown complete.")
        logger.info("Full run log saved to: %s", log_file)


if __name__ == "__main__":
    main()
