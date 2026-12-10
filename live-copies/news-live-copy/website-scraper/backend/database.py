import os
import urllib.parse
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker

# Load environment variables from .env file
load_dotenv()

import socket

def is_postgres_reachable(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False

# Read target PostgreSQL database URL configuration dynamically
DATABASE_URL = os.environ.get("DATABASE_URL")
POSTGRES_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "news_media")

if not DATABASE_URL:
    # Harmless local placeholders, not a real target -- same convention
    # .env.example already documents ("safe if PostgreSQL isn't running, the
    # app just disables the optional sync"). A real remote host/credential
    # was hardcoded here until 2026-08-31 (already-committed leaked
    # credential, removed from source; if that database is still live,
    # rotate its password -- scrubbing it from *this* file doesn't remove it
    # from prior git history).
    POSTGRES_HOST = os.environ.get("POSTGRES_HOST", "localhost")
    POSTGRES_PORT = os.environ.get("POSTGRES_PORT", "5432")
    POSTGRES_DB = os.environ.get("POSTGRES_DB", "keywordscout_sync")
    POSTGRES_USER = os.environ.get("POSTGRES_USER", "postgres")
    POSTGRES_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "")

    # Encode password in case of special characters
    encoded_password = urllib.parse.quote_plus(POSTGRES_PASSWORD)

    # Check PostgreSQL reachability with a 2-second timeout before constructing the connection string
    if is_postgres_reachable(POSTGRES_HOST, int(POSTGRES_PORT), timeout=2.0):
        DATABASE_URL = f"postgresql://{POSTGRES_USER}:{encoded_password}@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}?options=-csearch_path%3D{POSTGRES_SCHEMA}"
        print(f"[Database] Connected to PostgreSQL: {POSTGRES_HOST}:{POSTGRES_PORT}")
    else:
        print(f"[Database Fallback] PostgreSQL database at {POSTGRES_HOST}:{POSTGRES_PORT} is unreachable. Falling back to local SQLite.")
        if os.environ.get("VERCEL") == "1" or "VERCEL" in os.environ:
            DATABASE_URL = "sqlite:////tmp/keywordscout.db"
        else:
            DATABASE_URL = "sqlite:///keywordscout.db"
else:
    # If DATABASE_URL is provided, verify it is reachable if it's a PostgreSQL string
    if DATABASE_URL.startswith("postgresql://") or DATABASE_URL.startswith("postgres://"):
        try:
            parsed = urllib.parse.urlparse(DATABASE_URL)
            host = parsed.hostname or "127.0.0.1"
            port = parsed.port or 5432
            if not is_postgres_reachable(host, port, timeout=2.0):
                print(f"[Database Fallback] Configured PostgreSQL database at {host}:{port} is unreachable. Falling back to local SQLite.")
                if os.environ.get("VERCEL") == "1" or "VERCEL" in os.environ:
                    DATABASE_URL = "sqlite:////tmp/keywordscout.db"
                else:
                    DATABASE_URL = "sqlite:///keywordscout.db"
        except Exception as e:
            print(f"[Database Warning] Error checking configured database liveness: {e}")

# Whether the active DATABASE_URL is PostgreSQL (vs. the SQLite fallback).
# Used by models.py to decide whether to schema-qualify tables — SQLite has
# no concept of a "news_media" schema, so schema-qualification only applies
# when actually running against PostgreSQL.
IS_POSTGRES = not DATABASE_URL.startswith("sqlite")

# Connect with a robust pool size and timeout configurations suitable for web apps
if DATABASE_URL.startswith("sqlite"):
    # Pool sizing matters here, and the SQLAlchemy defaults were far too
    # small for what this app actually does concurrently. Left unset,
    # SQLAlchemy 2.x gives a file-backed SQLite engine a QueuePool with
    # pool_size=5 / max_overflow=10 -- 15 connections TOTAL -- shared by:
    # the queue worker's own long-lived session, one session per live
    # AdapterSite thread, up to KS_FAST_WORKERS (25) crawl_url_task threads,
    # the discovery pools (up to 16 threads), the incremental Postgres sync
    # thread, the scheduler, AND one per in-flight HTTP request (the request
    # thread pool alone allows 40).
    #
    # Overshooting that ceiling does not raise immediately: a checkout waits
    # `pool_timeout` first, which defaults to 30 SECONDS. Measured on this
    # codebase with all 15 connections held: GET /api/health returned 500
    # after exactly 30.1s. Because every route here is a sync `def`, each of
    # those 30s waits also occupies one of the 40 shared request threads, so
    # a saturated pool escalates into the API answering nothing at all (see
    # the /api/health comment in backend/main.py).
    #
    # A SQLite connection is cheap (a file handle plus a small page cache),
    # so the fix is simply to size the pool above real peak demand and to
    # fail fast rather than park a request thread for half a minute if it
    # ever is exhausted anyway. `timeout: 30` in connect_args is unrelated
    # and unchanged -- that is SQLite's own busy-handler for write-lock
    # contention, not the pool checkout wait.
    engine = create_engine(
        DATABASE_URL,
        pool_size=20,
        max_overflow=60,
        pool_timeout=10,
        connect_args={"check_same_thread": False, "timeout": 30}
    )

    from sqlalchemy import event
    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.close()
else:
    engine = create_engine(
        DATABASE_URL,
        pool_size=10,
        max_overflow=20,
        pool_recycle=1800,
        pool_pre_ping=True,       # Test connection liveness before each checkout
        connect_args={
            "connect_timeout": 10,          # TCP connect timeout
            "application_name": "keywordscout",  # Visible in pg_stat_activity
        }
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def init_db():
    """
    Checks if the target database exists on the PostgreSQL server.
    If not, connects to the administrative 'postgres' database and creates it.
    Then executes SQLAlchemy metadata generation and column migrations.
    """
    if not DATABASE_URL.startswith("sqlite"):
        try:
            parsed = urllib.parse.urlparse(DATABASE_URL)
            db_name = parsed.path.lstrip('/')
            
            if db_name:
                # Connect to admin database to verify target database existence
                postgres_default_url = urllib.parse.urlunparse(
                    parsed._replace(path='/postgres')
                )
                admin_engine = create_engine(postgres_default_url, isolation_level="AUTOCOMMIT")
                try:
                    with admin_engine.connect() as admin_conn:
                        res = admin_conn.execute(text(f"SELECT 1 FROM pg_database WHERE datname='{db_name}'")).fetchone()
                        if not res:
                            admin_conn.execute(text(f"CREATE DATABASE {db_name}"))
                            print(f"[PostgreSQL] Successfully created database '{db_name}'.")
                except Exception as admin_err:
                    print(f"[PostgreSQL Warning] Fallback database check failed: {admin_err}")
                finally:
                    admin_engine.dispose()
        except Exception as e:
            print(f"[PostgreSQL Warning] Database precheck error: {e}")

        # Ensure the target schema exists
        try:
            with engine.connect() as conn:
                conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {POSTGRES_SCHEMA};"))
                conn.commit()
                print(f"[PostgreSQL] Ensured schema '{POSTGRES_SCHEMA}' exists.")
        except Exception as schema_err:
            print(f"[PostgreSQL Warning] Error ensuring schema '{POSTGRES_SCHEMA}' exists: {schema_err}")

    # Create tables and run dynamic schema migrations
    try:
        from backend.models import (User, SearchQuery, CrawledURL, SearchSchedule, KeywordProgress,
                                     PipelineRun, PipelineRunSite, Notification)
        Base.metadata.create_all(bind=engine)
        if DATABASE_URL.startswith("sqlite"):
            print("[SQLite] Successfully initialized/verified database tables.")
        else:
            print("[PostgreSQL] Successfully initialized/verified database tables.")
        
        # Run dynamic schema migrations using the inspector
        from sqlalchemy import inspect
        inspector = inspect(engine)

        # Schema-qualify inspector/ALTER TABLE calls explicitly rather than
        # relying on the connection's search_path (which is not guaranteed
        # to be honored consistently across pooled connections / external
        # tools like psql migrations run outside the app). This mirrors the
        # explicit schema= used on the ORM models themselves.
        _insp_schema = POSTGRES_SCHEMA if IS_POSTGRES else None
        _qualified = (lambda t: f"{POSTGRES_SCHEMA}.{t}") if IS_POSTGRES else (lambda t: t)

        existing_tables = inspector.get_table_names(schema=_insp_schema)

        if 'crawled_urls' in existing_tables:
            columns = [col['name'] for col in inspector.get_columns('crawled_urls', schema=_insp_schema)]
            if 'matched_keywords' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN matched_keywords TEXT NULL;"))
                print("Database migration: added matched_keywords column to crawled_urls.")
            if 'content_hash' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN content_hash VARCHAR(255) NULL;"))
                print("Database migration: added content_hash column to crawled_urls.")
            if 'description' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN description TEXT NULL;"))
                print("Database migration: added description column to crawled_urls.")
            if 'full_content' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN full_content TEXT NULL;"))
                print("Database migration: added full_content column to crawled_urls.")
            if 'raw_html' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN raw_html TEXT NULL;"))
                print("Database migration: added raw_html column to crawled_urls.")
            if 'author' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN author VARCHAR(255) NULL;"))
                print("Database migration: added author column to crawled_urls.")
            if 'image_url' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN image_url TEXT NULL;"))
                print("Database migration: added image_url column to crawled_urls.")
            if 'image_links' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN image_links TEXT NULL;"))
                print("Database migration: added image_links column to crawled_urls.")
            if 'video_links' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN video_links TEXT NULL;"))
                print("Database migration: added video_links column to crawled_urls.")
            if 'simhash' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN simhash VARCHAR(16) NULL;"))
                print("Database migration: added simhash column to crawled_urls.")
            if 'result_source' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN result_source VARCHAR(20) DEFAULT 'NEWLY_SCRAPED';"))
                    # Backfill existing rows written under the old scheme, where is_duplicate=True
                    # was overloaded to mean two different things. Rows previously reused from the
                    # DB carried a distinct error_message; use it to tell them apart from genuine
                    # content-level duplicates, and only clear is_duplicate on the former (their
                    # "duplicate" flag was never a real duplicate — it was a data-source label).
                    conn.execute(text(f"""
                        UPDATE {_qualified('crawled_urls')}
                        SET result_source = 'ALREADY_IN_DB', is_duplicate = FALSE
                        WHERE is_duplicate = TRUE
                          AND error_message = 'This article already exists in the database.'
                    """))
                print("Database migration: added result_source column to crawled_urls (with backfill for pre-existing rows).")

            # crawled_urls had no index on status/discovered_at, so the Trusted
            # Sources dashboard's COUNT-by-status queries (stats/overview) did a
            # full table scan over a large-row table (full_content/raw_html blobs
            # inflate page reads even for a plain COUNT) -- confirmed live at ~18s
            # against a 179k-row table. A single-column index on status alone
            # covers the plain "status='matched'" count (confirmed via EXPLAIN
            # QUERY PLAN -> COVERING INDEX, ~10ms), but the 30-day-window count
            # filters on BOTH status and discovered_at -- with only single-column
            # indexes, SQLite must pick one and then fetch the full table row
            # (touching the huge TEXT blob columns) to check the other condition,
            # which is what actually cost ~17s live. A composite (status,
            # discovered_at) index makes that query covering too.
            # CREATE INDEX IF NOT EXISTS is idempotent and portable across
            # SQLite/PostgreSQL.
            existing_indexes = {ix['name'] for ix in inspector.get_indexes('crawled_urls', schema=_insp_schema)}
            if 'ix_crawled_urls_status' not in existing_indexes:
                with engine.begin() as conn:
                    conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_crawled_urls_status ON {_qualified('crawled_urls')} (status);"))
                print("Database migration: added index on crawled_urls.status.")
            if 'ix_crawled_urls_status_discovered_at' not in existing_indexes:
                with engine.begin() as conn:
                    conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_crawled_urls_status_discovered_at ON {_qualified('crawled_urls')} (status, discovered_at);"))
                print("Database migration: added composite index on crawled_urls(status, discovered_at).")

        if 'search_queries' in existing_tables:
            columns = [col['name'] for col in inspector.get_columns('search_queries', schema=_insp_schema)]
            if 'ignore_robots' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('search_queries')} ADD COLUMN ignore_robots BOOLEAN DEFAULT FALSE;"))
                print("Database migration: added ignore_robots column to search_queries.")
            if 'proxy_url' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('search_queries')} ADD COLUMN proxy_url TEXT NULL;"))
                print("Database migration: added proxy_url column to search_queries.")
            if 'status_message' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('search_queries')} ADD COLUMN status_message TEXT NULL;"))
                print("Database migration: added status_message column to search_queries.")
            if 'scraped_news' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('search_queries')} ADD COLUMN scraped_news INTEGER DEFAULT 0;"))
                print("Database migration: added scraped_news column to search_queries.")
            if 'last_synced_crawled_url_id' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('search_queries')} ADD COLUMN last_synced_crawled_url_id INTEGER DEFAULT 0;"))
                print("Database migration: added last_synced_crawled_url_id column to search_queries.")
            if 'last_synced_at' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('search_queries')} ADD COLUMN last_synced_at TIMESTAMPTZ NULL;"))
                print("Database migration: added last_synced_at column to search_queries.")
            if 'adapter_cursor' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('search_queries')} ADD COLUMN adapter_cursor TEXT NULL;"))
                print("Database migration: added adapter_cursor column to search_queries.")
            if 'schedule_id' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('search_queries')} ADD COLUMN schedule_id INTEGER NULL;"))
                print("Database migration: added schedule_id column to search_queries.")

        if 'crawled_urls' in existing_tables:
            columns = [col['name'] for col in inspector.get_columns('crawled_urls', schema=_insp_schema)]
            if 'published_date' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN published_date TIMESTAMPTZ NULL;"))
                print("Database migration: added published_date column to crawled_urls.")
            _crawled_col_migrations = [
                ("url_hash", "VARCHAR(64) NULL"),
                ("published_at", "TIMESTAMPTZ NULL"),
                ("updated_at", "TIMESTAMPTZ NULL"),
                ("etag", "VARCHAR(255) NULL"),
                ("last_modified", "VARCHAR(255) NULL"),
                ("revision_count", "INTEGER DEFAULT 1"),
            ]
            for col_name, col_ddl in _crawled_col_migrations:
                if col_name not in columns:
                    with engine.begin() as conn:
                        conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN {col_name} {col_ddl};"))
                    print(f"Database migration: added {col_name} column to crawled_urls.")
            existing_indexes = {ix['name'] for ix in inspector.get_indexes('crawled_urls', schema=_insp_schema)}
            if 'ix_crawled_urls_url_hash' not in existing_indexes:
                with engine.begin() as conn:
                    conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_crawled_urls_url_hash ON {_qualified('crawled_urls')} (url_hash);"))
                print("Database migration: added index on crawled_urls.url_hash.")

        if 'search_schedules' in existing_tables:
            columns = [col['name'] for col in inspector.get_columns('search_schedules', schema=_insp_schema)]
            if 'engine' not in columns:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {_qualified('search_schedules')} ADD COLUMN engine VARCHAR(50) DEFAULT 'fast';"))
                print("Database migration: added engine column to search_schedules.")

        if 'pipeline_run_sites' in existing_tables:
            columns = [col['name'] for col in inspector.get_columns('pipeline_run_sites', schema=_insp_schema)]
            _prs_col_migrations = [
                ("batch_number", "INTEGER NULL"),
                ("batch_name", "VARCHAR(100) NULL"),
                ("site_timeout_sec", "INTEGER NULL"),
                ("failure_class", "VARCHAR(64) NULL"),
                ("reason_summary", "TEXT NULL"),
                ("new_articles_count", "INTEGER DEFAULT 0"),
                ("updated_articles_count", "INTEGER DEFAULT 0"),
                ("duplicate_urls_count", "INTEGER DEFAULT 0"),
            ]
            for col_name, col_ddl in _prs_col_migrations:
                if col_name not in columns:
                    with engine.begin() as conn:
                        conn.execute(text(f"ALTER TABLE {_qualified('pipeline_run_sites')} ADD COLUMN {col_name} {col_ddl};"))
                    print(f"Database migration: added {col_name} column to pipeline_run_sites.")
            prs_indexes = {ix['name'] for ix in inspector.get_indexes('pipeline_run_sites', schema=_insp_schema)}
            if 'ix_pipeline_run_sites_batch_number' not in prs_indexes:
                with engine.begin() as conn:
                    conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_pipeline_run_sites_batch_number ON {_qualified('pipeline_run_sites')} (batch_number);"))
                print("Database migration: added index on pipeline_run_sites.batch_number.")
    except Exception as db_init_err:
        print(f"[Database Error] Failed to initialize table schema and migrations: {db_init_err}")

from fastapi import Request

def get_db(request: Request = None):
    db = SessionLocal()
    if request is not None:
        request.state.db = db
    try:
        yield db
    finally:
        db.close()