"""Database helpers: connection from env vars (nothing hard-coded) and retry on network drops."""
import logging
import os
import time

import psycopg2

log = logging.getLogger("ner.db")
RETRYABLE = (psycopg2.OperationalError, psycopg2.InterfaceError)


def connect():
    """Env: PGHOST PGPORT PGDATABASE PGUSER PGPASSWORD (and optionally PGSSLMODE)."""
    return psycopg2.connect(
        host=os.environ["PGHOST"], port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ["PGDATABASE"], user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"], connect_timeout=15,
        application_name="ner_pipeline")


def with_retry(fn, tries=60, wait=30, stop=lambda: False):
    """Call fn(); on connection errors wait and retry (fn must open its own connection state)."""
    last = None
    for _ in range(tries):
        if stop():
            raise KeyboardInterrupt
        try:
            return fn()
        except RETRYABLE as e:
            last = e
            log.warning("database unreachable, retrying in %ss: %s", wait, str(e).strip()[:120])
            time.sleep(wait)
    raise RuntimeError(f"gave up after {tries} tries: {last}")
