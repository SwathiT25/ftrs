"""Shared SQL for run statuses of orphaned pipeline runs.

A row left in RUNNING with no ``finished_at`` is almost always orphaned:
the scraper process was killed (e.g. by main.py's per-script timeout) or
crashed before it could write its terminal status. Left untouched those
rows show as "Running" forever in the pipelines tables, the dashboard
status cards and the health KPIs.

Instead of hiding them, ``effective_status_sql()`` reports a RUNNING row
that started more than ``STALE_RUNNING_HOURS`` ago as ``timeout`` (``TIMEOUT``
when the table stores upper-case statuses). Every other status passes
through unchanged. The UI treats an unknown status as an error chip, and
the statistics health counts treat it as failed.

Clock caveat: the scrapers write ``started_at`` in the scraper host's local
time. Most run tables store that as a naive TIMESTAMP (Pinterest's is
timestamptz but holds the same local wall-clock), so those are compared with
the host's local "now". Reddit, Telegram and Twitter store true instants and
are compared with NOW(); pass ``local_clock=False`` for them. Getting this
wrong would shift the cutoff by the UTC offset.
"""

from datetime import datetime, timedelta

STALE_RUNNING_HOURS = 6


def effective_status_sql(local_clock: bool = True) -> str:
    """SQL expression (no alias) for a run's status, with stale RUNNING -> timeout.

    The queried table must expose ``status``, ``started_at`` and
    ``finished_at``. Built per call so the cutoff literal is fresh.
    """

    if local_clock:
        cutoff = (
            datetime.now() - timedelta(hours=STALE_RUNNING_HOURS)
        ).strftime("'%Y-%m-%d %H:%M:%S'")
    else:
        cutoff = f"NOW() - INTERVAL '{STALE_RUNNING_HOURS} hours'"

    return (
        "(CASE WHEN UPPER(COALESCE(status, '')) = 'RUNNING' "
        "AND finished_at IS NULL "
        f"AND started_at < {cutoff} "
        "THEN (CASE WHEN status = UPPER(status) THEN 'TIMEOUT' ELSE 'timeout' END) "
        "ELSE status END)"
    )
