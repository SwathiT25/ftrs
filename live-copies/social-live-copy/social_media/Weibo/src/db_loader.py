"""Loads and validates keywords from the monitor_targets table (shared with
other platforms, e.g. twitter/chirpwire), as a drop-in replacement for
config_loader.load_keywords() — same output shape, same ConfigError
contract, so main.py's existing error handling covers both unchanged.
"""

import os
from datetime import datetime

import psycopg2

from .config_loader import ConfigError

PLATFORM = "weibo"
TARGET_TYPE = "keyword"


def get_connection():
    try:
        return psycopg2.connect(
            dbname=os.environ["DB_NAME"],
            user=os.environ["DB_USER"],
            password=os.environ["DB_PASSWORD"],
            host=os.environ["DB_HOST"],
            port=os.environ["DB_PORT"],
        )
    except KeyError as e:
        raise ConfigError(f"Missing DB connection setting in .env: {e}") from e
    except psycopg2.OperationalError as e:
        raise ConfigError(f"Could not connect to the database: {e}") from e


def load_keywords_from_db(conn=None):
    """Returns the same shape as config_loader.load_keywords(): a list of
    {"id", "keyword", "enabled", "startDate", "endDate"} dicts, one per
    monitor_targets row where platform='weibo' and target_type='keyword'.

    conn is normally omitted (a connection is opened and closed internally);
    tests can pass one in directly. Raises ConfigError on a connection
    failure, a query failure, or an invalid row (bad date format/ordering) —
    the same exception type the JSON loader raises, and for the same reason:
    fail loudly, before any actor call, rather than passing a bad value
    through silently.
    """
    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()
    try:
        conn.set_session(readonly=True)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, value, enabled, extra
                    FROM monitor_targets
                    WHERE platform = %s AND target_type = %s
                    ORDER BY sort_order
                    """,
                    (PLATFORM, TARGET_TYPE),
                )
                rows = cur.fetchall()
        except psycopg2.Error as e:
            raise ConfigError(f"Querying monitor_targets failed: {e}") from e
    finally:
        if owns_conn:
            conn.close()

    entries = []
    for row_id, value, enabled, extra in rows:
        extra = extra or {}
        start_date = _parse_date(extra.get("startDate"), "startDate", row_id)
        end_date = _parse_date(extra.get("endDate"), "endDate", row_id)
        if start_date and end_date and start_date > end_date:
            raise ConfigError(
                f"monitor_targets row id={row_id!r} has startDate={start_date!r} "
                f"after endDate={end_date!r}; startDate must not be after endDate"
            )

        entries.append(
            {
                "id": row_id,
                "keyword": value,
                "enabled": bool(enabled),  # the column is a real boolean; no typo risk here
                "startDate": start_date,
                "endDate": end_date,
            }
        )

    return entries


def _parse_date(value, field_name, row_id):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(
            f"monitor_targets row id={row_id!r} has invalid {field_name}={value!r} "
            f"(type {type(value).__name__}); must be a 'YYYY-MM-DD' string"
        )
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError as e:
        raise ConfigError(
            f"monitor_targets row id={row_id!r} has invalid {field_name}={value!r}; "
            "must be in 'YYYY-MM-DD' format"
        ) from e
    return value
