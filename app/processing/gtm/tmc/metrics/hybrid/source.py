"""Read-only inspection of the shared filtered_ecv2_prod.filtered_table.

This project does NOT run extraction or classification itself: Gdelt/EC_Production_Pipeline
already pulls raw GDELT (raw.events/mentions/gkg), classifies it (GDELT_EC_Filter's Config C --
cosine similarity over CAMEO roots 01-12 onto the extended 21-39 taxonomy, roots 13-20 passed
through unrelabelled) and writes filtered_ecv2_prod.filtered_table on a 30-minute incremental
cycle. Duplicating that here would mean re-running an embedding classifier for no gain. What
lives here is the read side -- checking the source is present and finding the build horizon.
"""

from datetime import timedelta

from tmc.metrics.hybrid.hsettings import FILTERED_SRC, SET1_SCHEMA, get_logger
from tmc.metrics.hybrid.hconn import fetch_one, table_exists

log = get_logger("ingest")

# The source's DATEADDED is a bigint YYYYMMDDHHMMSS (GDELT's coding timestamp); every
# timestamp in this project derives from it, never from the Day column (which is the date the
# ARTICLE claims the event happened and reaches back years, so it cannot anchor a rolling
# window).
DATEADDED_FMT = "YYYYMMDDHH24MISS"


class SourceUnavailable(RuntimeError):
    """The read-only source table is missing."""


def check_sources(dsn):
    """Verify the source table this build reads exists. Raises with a clear message if not."""
    if not table_exists(dsn, FILTERED_SRC):
        raise SourceUnavailable(
            f"missing read-only source table: {FILTERED_SRC} -- the hybrid build reads "
            "EC_Production_Pipeline's classified output; run its backfill "
            "(Gdelt/EC_Production_Pipeline/run_ec_pipeline_v2.py) first, or point .env / "
            "$HYBRID_FILTERED_SRC at a server that has it."
        )
    log.info("source present: %s", FILTERED_SRC)
    return True


def source_horizon(dsn):
    """The newest DATEADDED in the source table -- the build's 'now'.

    Everything downstream (observation_hours, censoring, the current window, the growth fit)
    is measured back from this instant rather than wall-clock now(), so a build is
    reproducible and does not drift while it runs.
    """
    row = fetch_one(dsn, f"""
        SELECT max(to_timestamp(dateadded::text, '{DATEADDED_FMT}')) AS horizon,
               min(to_timestamp(dateadded::text, '{DATEADDED_FMT}')) AS earliest
          FROM {FILTERED_SRC}
    """)
    if not row or not row["horizon"]:
        raise SourceUnavailable(f"{FILTERED_SRC} has no usable dateadded values")
    log.info("source window: %s -> %s (horizon)", row["earliest"], row["horizon"])
    return row["horizon"], row["earliest"]


def resolve_window(dsn, days=None):
    """(horizon, window_start) for a build of the last `days` days. days=None = full history."""
    horizon, earliest = source_horizon(dsn)
    if days is None:
        return horizon, earliest, None
    cutoff = horizon - timedelta(days=days)
    start = max(cutoff, earliest)
    log.info("build window: last %s days, %s -> %s", days, start, horizon)
    return horizon, start, cutoff


def set1_baseline_available(dsn):
    """Whether the Set 1 (spec v1.2) built baseline is readable, for --compare."""
    return table_exists(dsn, f"{SET1_SCHEMA}.geo_metrics")


def source_counts(dsn):
    """Row count for the build log. Cheap enough on a reltuples estimate for a large table."""
    row = fetch_one(dsn, f"""
        SELECT reltuples::bigint AS filtered_table
          FROM pg_class WHERE oid = '{FILTERED_SRC}'::regclass
    """)
    return dict(row) if row else {}
