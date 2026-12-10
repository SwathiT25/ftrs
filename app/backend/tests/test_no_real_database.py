"""The suite can never touch the real shared database, even with backend/.env present and the network up."""

import pytest


def test_psycopg2_connections_are_refused():
    import psycopg2
    with pytest.raises(psycopg2.OperationalError, match="may not open real database connections"):
        psycopg2.connect(host="10.10.180.241", port=13355, dbname="shaktidb_news", user="x", password="y")


def test_psycopg2_pools_are_refused():
    import psycopg2
    import psycopg2.pool
    with pytest.raises(psycopg2.OperationalError):
        psycopg2.pool.ThreadedConnectionPool(1, 2, host="10.10.180.241", port=13355, dbname="x", user="x", password="y")


def test_psycopg3_connections_are_refused():
    import psycopg
    with pytest.raises(psycopg.OperationalError, match="may not open real database connections"):
        psycopg.connect("host=10.10.180.241 port=13355 dbname=gdelt user=x password=y")


def test_a_store_that_is_not_stubbed_fails_like_an_unreachable_database():
    """What the digest and alert-session code must already survive: it gets an error, not a connection."""
    import psycopg2
    from summarizer_backend.services import digest_store
    digest_store._pool = None
    with pytest.raises(psycopg2.OperationalError):
        digest_store._get_pool()
