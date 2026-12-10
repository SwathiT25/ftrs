"""Settings for the vendored Gdelt-Hybrid-Metrics modules (copied from ../Gdelt-Hybrid-Metrics, imports rewritten; that
project is never imported at runtime).

Differences from the original config/settings.py:
  * schema `tmc` (the only schema this pipeline writes); every table is m_<name>.
  * BUILD TABLES: the vendored stages always write m_<name>__build (and indexes ending __build). tmc.metrics.build
    validates them, then swaps them in atomically (tmc.metrics.swap), so readers never see an empty or half-built
    table -- the shadow-table + rename pattern of Gdelt/build_filtered_metrics.py.
  * source: tmc.m_mention_src, the mention-grain table built by tmc.metrics.mention_src from raw.gdelt_* restricted
    to taxonomy-labelled events (the role filtered_ecv2_prod.filtered_table plays for the original project).
"""

import logging

from config.settings import STATEMENT_TIMEOUT_MS as _TMC_TIMEOUT, schema_name

HYBRID_SCHEMA = schema_name()
BUILD_SUFFIX = "__build"
NAMES = {
    "story_base": "m_story_base",
    "geo_hour": "m_geo_hour",
    "event_metrics": "m_event_metrics",
    "geo_metrics": "m_geo_metrics",
    "situation": "m_situation_metrics",
    "build_log": "m_build_log",
}
SWAPPED = ("story_base", "geo_hour", "event_metrics", "geo_metrics", "situation")   # build_log is append-only, never swapped
TABLES = {k: (v + BUILD_SUFFIX if k in SWAPPED else v) for k, v in NAMES.items()}

FILTERED_SRC = f"{HYBRID_SCHEMA}.m_mention_src"
DOMAIN_RE = r"^https?://([^/]+)"
SET1_SCHEMA = "metrics"          # only used by the original --compare; not built here
STATEMENT_TIMEOUT_MS = _TMC_TIMEOUT


def qualified(table_key):
    """tmc.<build table> for one of the TABLES keys."""
    return f"{HYBRID_SCHEMA}.{TABLES[table_key]}"


def final_name(table_key):
    return f"{HYBRID_SCHEMA}.{NAMES[table_key]}"


def get_logger(name="metrics"):
    return logging.getLogger(f"tmc.metrics.{name}")
