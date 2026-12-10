"""Env-var aliases: set a value once under its primary key, fill legacy keys.

Each child backend was ported from its own project and still reads its own
name for the same setting (DB_HOST, TD_DB_HOST and PG_HOST are one database).
``apply()`` copies the primary's value into every legacy key that is unset or
empty, so backend/.env only needs the primary.  An explicitly set legacy key
always wins.  No backend's config reading changes.

Stdlib only; never logs values, never raises (no import-time config
validation in child backends, CLAUDE.md "Key Quirks" #11).  Idempotent.
Call it after backend/.env is loaded into os.environ and before any child
backend is imported.
"""

import os
from collections.abc import MutableMapping

# legacy key -> primary key.  A primary is never itself a legacy key.
ALIASES: dict[str, str] = {
    # Social DB (socialmon_backend, translator_backend posts)
    "DB_HOST": "PG_HOST",
    "TD_DB_HOST": "PG_HOST",
    "DB_PORT": "PG_PORT",
    "TD_DB_PORT": "PG_PORT",
    "DB_USER": "PG_USER",
    "TD_DB_USER": "PG_USER",
    "DB_PASSWORD": "PG_PASSWORD",
    "TD_DB_PASSWORD": "PG_PASSWORD",
    "DB_NAME": "PG_DBNAME",
    "TD_DB_NAME": "PG_DBNAME",
    # News DB (translator news, summarizer gdelt filters).
    # PRIMARY_POSTGRES_DB is a different database: deliberately not aliased.
    "TD_NEWS_DB_HOST": "NEWS_PG_HOST",
    "PRIMARY_POSTGRES_HOST": "NEWS_PG_HOST",
    "TD_NEWS_DB_PORT": "NEWS_PG_PORT",
    "PRIMARY_POSTGRES_PORT": "NEWS_PG_PORT",
    "TD_NEWS_DB_USER": "NEWS_PG_USER",
    "PRIMARY_POSTGRES_USER": "NEWS_PG_USER",
    "TD_NEWS_DB_PASSWORD": "NEWS_PG_PASSWORD",
    "PRIMARY_POSTGRES_PASSWORD": "NEWS_PG_PASSWORD",
    "TD_NEWS_DB_NAME": "NEWS_PG_DBNAME",
    # Trending News (trending_backend) reads its own spelling of the same news database: NEWS_PG_DB, not NEWS_PG_DBNAME. Without this the page
    # says "PostgreSQL not configured; set NEWS_PG_DB" although NEWS_PG_HOST/PORT/USER/PASSWORD/DBNAME are all set.
    "NEWS_PG_DB": "NEWS_PG_DBNAME",
    # Trending News keyword search reads the article index through NEWS_OS_*: the same OpenSearch as RAG_OPENSEARCH_* (index full-articles).
    "NEWS_OS_URL": "RAG_OPENSEARCH_URL",
    "NEWS_OS_USER": "RAG_OPENSEARCH_USER",
    "NEWS_OS_PASSWORD": "RAG_OPENSEARCH_PASSWORD",
    "NEWS_OS_VERIFY_CERTS": "RAG_OPENSEARCH_VERIFY_TLS",
    # ADS-B (FLIGHT_TRACKING_DATABASE_URL is read nowhere; harmless)
    "FLIGHT_TRACKING_DATABASE_URL": "ADSB_DATABASE_URL",
    # LLM
    "RAG_LLM_ENDPOINT": "LLM_BASE_URL",
    "TRANSLATE_GEMMA_BASE_URL": "LLM_BASE",
    "RAG_LLM_MODEL": "LLM_MODEL",
    "RAG_PLANNER_MODEL": "LLM_MODEL",
    "RAG_INDIA_ROUTER_MODEL": "LLM_MODEL",
    "RAG_QUERY_RESOLVER_MODEL": "LLM_MODEL",
    # Embedding / rerank
    "RAG_EMBEDDING_ENDPOINT": "EMBEDDING_URL",
    "RAG_EMBEDDING_MODEL": "EMBEDDING_MODEL",
    "RAG_EMBEDDING_DIMENSION": "EMBEDDING_DIM",
    "RAG_RERANKER_ENDPOINT": "RERANK_URL",
    # OpenSearch (summarizer reads the SUMMARIZER_* names)
    "SUMMARIZER_OPENSEARCH_URL": "RAG_OPENSEARCH_URL",
    "SUMMARIZER_OPENSEARCH_USER": "RAG_OPENSEARCH_USER",
    "SUMMARIZER_OPENSEARCH_PASSWORD": "RAG_OPENSEARCH_PASSWORD",
    "SUMMARIZER_OPENSEARCH_INDEX": "RAG_OPENSEARCH_INDEX",
    "SUMMARIZER_INDEX_GRAIN": "RAG_INDEX_GRAIN",
    # SMTP (s2grid alert mailer).  ALERT_SMTP_PORT differs from SMTP_PORT: not aliased.
    "ALERT_SMTP_HOST": "SMTP_HOST",
    "ALERT_SMTP_USER": "SMTP_USER",
    "ALERT_SMTP_FROM": "SMTP_USER",
    "ALERT_SMTP_PASSWORD": "SMTP_PASSWORD",
}


def apply(environ: MutableMapping[str, str] = os.environ) -> list[str]:
    """Fill unset/empty legacy keys from their primary; return keys filled."""
    filled = []
    for legacy, primary in ALIASES.items():
        if environ.get(legacy):
            continue
        value = environ.get(primary)
        if value:
            environ[legacy] = value
            filled.append(legacy)
    return filled
