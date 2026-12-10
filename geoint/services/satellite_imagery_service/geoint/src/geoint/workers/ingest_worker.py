"""Background ingestion worker task tracker."""

from __future__ import annotations

import logging
from geoint.modules.imagery.application.duckdb_ingest import _jobs

logger = logging.getLogger(__name__)


def get_active_ingest_jobs():
    """Return currently active ingestion jobs."""
    return {jid: job for jid, job in _jobs.items() if job.status == "running"}

