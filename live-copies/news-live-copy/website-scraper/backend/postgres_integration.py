import os
import re
import json
import time
import logging
import hashlib
import threading
import urllib.parse
import uuid
from datetime import datetime, timezone
from typing import Tuple, Dict, Any, Optional, List
from dotenv import load_dotenv

from sqlalchemy import create_engine, Column, Integer, BigInteger, String, Text, DateTime, text, inspect, select, Index, literal_column, func
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.dialects.postgresql import UUID, insert
from sqlalchemy.exc import OperationalError, DBAPIError

from backend.models import CrawledURL, SearchQuery

# Setup module logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("postgres_integration")

# Load environment variables
load_dotenv()

# Read target PostgreSQL database credentials from environment. Harmless
# local placeholders below, not a real target -- see the matching note in
# backend/database.py (a real remote host/credential was hardcoded here
# until 2026-08-31; already-committed leaked credential, removed from
# source -- rotate it at the source if that database is still live).
POSTGRES_HOST = os.environ.get("POSTGRES_HOST", "localhost")
POSTGRES_PORT = os.environ.get("POSTGRES_PORT", "5432")
POSTGRES_DB = os.environ.get("POSTGRES_DB", "keywordscout_sync")
POSTGRES_USER = os.environ.get("POSTGRES_USER", "postgres")
POSTGRES_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "")
POSTGRES_SCHEMA = os.environ.get("POSTGRES_SCHEMA", "news_media")

# Encode password to prevent special character connection errors
encoded_password = urllib.parse.quote_plus(POSTGRES_PASSWORD)

# Construct connection URL targeting the specific schema
POSTGRES_URL = f"postgresql://{POSTGRES_USER}:{encoded_password}@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}?options=-csearch_path%3D{POSTGRES_SCHEMA}"

# Connection engine and session maker with connection pooling and timeouts
try:
    engine = create_engine(
        POSTGRES_URL,
        pool_size=10,
        max_overflow=20,
        pool_recycle=1800,
        pool_pre_ping=True,       # Test connection liveness before each checkout
        connect_args={
            "connect_timeout": 10,          # TCP connect timeout
            "application_name": "keywordscout_sync",  # Visible in pg_stat_activity
        }
    )
    SessionPostgres = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    logger.info("[PostgreSQL] Connection engine initialized successfully.")
except Exception as init_err:
    logger.error(f"[PostgreSQL] Failed to initialize connection engine: {init_err}")
    raise init_err

Base = declarative_base()
_raw_log_table_lock = threading.Lock()
_raw_log_table_ready = False


class WebsiteScraperLog(Base):
    """Detailed website-scraper events, separate from SATP's pipeline_logs."""
    __tablename__ = "website_scraper_logs"
    __table_args__ = (
        Index("ix_website_scraper_logs_run_time", "run_id", "logged_at"),
        Index("ix_website_scraper_logs_logged_at", "logged_at"),
        {"schema": POSTGRES_SCHEMA},
    )

    log_id = Column(BigInteger, primary_key=True, autoincrement=True)
    run_id = Column(String(36), nullable=False, index=True)
    pipeline_source = Column(String(30), nullable=False, default="WEBSITE_SCRAPER")
    pipeline_name = Column(String(64), nullable=False)
    level = Column(String(10), nullable=False)
    message = Column(Text, nullable=False)
    logged_at = Column(DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP"))


def write_pipeline_log(run_id: str, pipeline_name: str, level: str, message: str) -> None:
    """Persist one detailed event to the configured PostgreSQL schema."""
    global _raw_log_table_ready
    with _raw_log_table_lock:
        if not _raw_log_table_ready:
            WebsiteScraperLog.__table__.create(bind=engine, checkfirst=True)
            _raw_log_table_ready = True
    with engine.begin() as conn:
        conn.execute(
            WebsiteScraperLog.__table__.insert().values(
                run_id=run_id,
                pipeline_source="WEBSITE_SCRAPER",
                pipeline_name=pipeline_name,
                level=level,
                message=message,
            )
        )


# PostgreSQL ORM Model -- retargeted 2026-09-01 to write directly to Shakti's
# real production table (raw.scraped_articles_trusted) instead of the
# original staging table (news_media.scraped_news). Python-side attribute
# names (title, url, content, scraped_date, ...) are UNCHANGED on purpose --
# only the DB-side table/column names below are remapped -- so every other
# module that reads/writes ScrapedNews.title / .url / .content / .scraped_date
# (db_verify.py, this file's own export function) keeps working untouched.
# TABLE_NAME/SCHEMA come from env so this can point at a staging DB again
# later just by changing .env, with no code change.
TABLE_NAME = os.environ.get("POSTGRES_TABLE", "scraped_articles_trusted")


class ScrapedNews(Base):
    __tablename__ = TABLE_NAME
    __table_args__ = (
        Index("idx_trusted_keyword", "keyword"),
        Index("idx_trusted_published_date", "published_date"),
        Index("idx_trusted_source", "source"),
        Index("idx_trusted_status", "status"),
        Index("idx_trusted_crawl_id", "crawl_id"),
        Index("idx_trusted_scraped_at", "scraped_date"),
        {"schema": POSTGRES_SCHEMA}
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    keyword = Column(Text, nullable=False)
    title = Column("article_title", Text, key="title")
    url = Column("sourceurl", Text, key="url", unique=True)
    source = Column(Text)
    author = Column(Text)
    published_date = Column(DateTime)
    scraped_date = Column("scraped_at", DateTime, key="scraped_date", server_default=text("CURRENT_TIMESTAMP"), default=lambda: datetime.now(timezone.utc))
    language = Column(String(20))
    country = Column(String(50))
    summary = Column(Text)
    content = Column("article_content", Text, key="content")
    raw_html = Column(Text)
    sentiment = Column(String(20))
    category = Column(String(100))
    image_url = Column(Text)
    crawl_id = Column(UUID(as_uuid=True))
    status = Column(String(20))
    created_at = Column(DateTime, server_default=text("CURRENT_TIMESTAMP"), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, server_default=text("CURRENT_TIMESTAMP"), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))


# Heuristic classification helper
def classify_article(url: str, title: str, full_content: str, language_code: str) -> Dict[str, str]:
    """
    Heuristically classifies the article/web page into:
    - source_type: News, Journal, Think Tank, Government, Research Institute
    - content_type: Article, Report, Policy Brief, Journal, Event, Book, Podcast, Video
    - subject_theme: Maritime, Defence, Security, Politics, Economy, etc.
    - country_region: Countries/Regions covered
    - language: English, Urdu, Burmese, etc.
    """
    parsed_url = urllib.parse.urlparse(url)
    domain = parsed_url.netloc.lower()
    if domain.startswith("www."):
        domain = domain[4:]

    title_lower = title.lower() if title else ""
    content_lower = full_content.lower() if full_content else ""
    text_to_check = f"{title_lower} {content_lower}"
    url_lower = url.lower()

    # Heuristic A: source_type
    source_type = "News"
    if ".gov" in domain:
        source_type = "Government"
    elif ".edu" in domain or ".ac." in domain:
        source_type = "Research Institute"
    elif any(kw in domain or kw in url_lower for kw in ["journal", "springer", "ieee", "sciencedirect", "nature", "academic", "researchgate"]):
        source_type = "Journal"
    elif any(kw in domain or kw in url_lower for kw in ["thinktank", "brookings", "rand", "csis", "chathamhouse", "cfr", "rusi", "sipri", "iiss", "lowyinstitute"]):
        source_type = "Think Tank"

    # Heuristic B: content_type
    content_type = "Article"
    if url_lower.endswith(".pdf") or "pdf" in url_lower:
        if any(kw in url_lower or kw in title_lower for kw in ["policy", "brief", "memo", "advisory", "recommendation"]):
            content_type = "Policy Brief"
        else:
            content_type = "Report"
    elif any(kw in url_lower or kw in title_lower for kw in ["podcast", "audio", "listen", "soundcloud"]):
        content_type = "Podcast"
    elif any(kw in url_lower or kw in title_lower for kw in ["video", "youtube", "vimeo", "watch", "broadcast", "clip"]):
        content_type = "Video"
    elif any(kw in url_lower or kw in title_lower for kw in ["event", "webinar", "conference", "summit", "workshop", "seminar"]):
        content_type = "Event"
    elif any(kw in url_lower or kw in title_lower for kw in ["book", "monograph", "novel"]):
        content_type = "Book"
    elif source_type == "Journal":
        content_type = "Journal"

    # Heuristic C: subject_theme
    themes = []
    if any(kw in text_to_check for kw in ["sea", "port", "vessel", "ship", "maritime", "ocean", "naval", "shipping", "harbor", "strait", "submarine"]):
        themes.append("Maritime")
    if any(kw in text_to_check for kw in ["army", "weapon", "missile", "military", "defence", "defense", "soldier", "navy", "war", "combat", "arsenal", "ammunition"]):
        themes.append("Defence")
    if any(kw in text_to_check for kw in ["security", "cyber", "threat", "intelligence", "police", "attack", "terrorism", "espionage", "surveillance"]):
        themes.append("Security")
    if any(kw in text_to_check for kw in ["politics", "election", "government", "parliament", "vote", "senate", "congress", "policy", "regime", "geopolitics", "diplomatic"]):
        themes.append("Politics")
    if any(kw in text_to_check for kw in ["economy", "trade", "gdp", "finance", "fiscal", "inflation", "market", "tariff", "economic", "business", "commerce"]):
        themes.append("Economy")

    subject_theme = ", ".join(themes) if themes else "General"

    # Heuristic D: country_region
    countries = []
    country_list = [
        "India", "China", "United States", "USA", "Pakistan", "Myanmar", "Burma", "Russia", "Japan", 
        "Taiwan", "Iran", "North Korea", "South Korea", "Vietnam", "Philippines", "Indonesia", "Malaysia", 
        "Singapore", "Thailand", "Bangladesh", "Sri Lanka", "Maldives", "Australia", "Ukraine", "United Kingdom", "UK"
    ]
    for country in country_list:
        pattern = rf"\b{re.escape(country.lower())}\b"
        if re.search(pattern, text_to_check):
            countries.append(country)

    # Special case-sensitive check for US / U.S. abbreviation
    raw_text = f"{title} {full_content}" if (title or full_content) else ""
    if re.search(r"\bUS\b|\bU\.S\.\b", raw_text):
        if "United States" not in countries:
            countries.append("United States")

    regions = []
    region_list = ["Indo-Pacific", "Asia-Pacific", "South Asia", "Southeast Asia", "Middle East", "Europe", "Africa", "Americas"]
    for region in region_list:
        pattern = rf"\b{re.escape(region.lower())}\b"
        if re.search(pattern, text_to_check):
            regions.append(region)

    geo_covered = ", ".join(countries + regions) if (countries or regions) else "Global"

    # Heuristic E: language
    lang_map = {
        "en": "English",
        "ur": "Urdu",
        "my": "Burmese",
        "hi": "Hindi",
        "zh": "Chinese",
        "ru": "Russian",
        "es": "Spanish",
        "fr": "French",
        "de": "German",
        "ja": "Japanese",
        "ar": "Arabic"
    }
    language = lang_map.get(language_code.lower() if language_code else "en", "English")

    return {
        "source_type": source_type,
        "content_type": content_type,
        "subject_theme": subject_theme,
        "country_region": geo_covered,
        "language": language
    }


def analyze_sentiment(title: str, content: str) -> str:
    """
    Performs simple word-list heuristic sentiment analysis.
    """
    text_val = f"{title or ''} {content or ''}".lower()
    pos_words = {"positive", "success", "growth", "win", "alliance", "cooperation", "support", "benefit", "strengthen", "advance", "develop"}
    neg_words = {"negative", "fail", "crisis", "threat", "conflict", "warn", "clash", "tension", "dispute", "protest", "risk", "damage"}
    
    pos_count = sum(1 for word in pos_words if word in text_val)
    neg_count = sum(1 for word in neg_words if word in text_val)
    
    if pos_count > neg_count:
        return "positive"
    elif neg_count > pos_count:
        return "negative"
    return "neutral"


# Database initialization check
def init_postgres_db(verbose: bool = True):
    """
    Initializes target PostgreSQL schema, table, and indexes.
    Checks and creates schema first, then table metadata, then explicit indexes.
    """
    conn = None
    try:
        # Connect to verify availability
        conn = engine.connect()
        logger.info("[PostgreSQL] Connection pool test succeeded.")
        
        # 1. Ensure target schema exists
        conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {POSTGRES_SCHEMA};"))
        conn.commit()
        if verbose:
            print(f"[PostgreSQL] Ensured schema '{POSTGRES_SCHEMA}' exists.")
            logger.info(f"Schema '{POSTGRES_SCHEMA}' verified/created.")
            
        # 2. Create the table structure -- no-op if it already exists (e.g.
        # Shakti's real scraped_articles_trusted, 70,707+ existing rows).
        # SQLAlchemy's create_all only issues CREATE TABLE IF NOT EXISTS; it
        # never ALTERs an existing table to match this model, so it cannot
        # touch/lose any existing row or column here.
        Base.metadata.create_all(bind=engine)
        if verbose:
            print(f"[PostgreSQL] Table '{TABLE_NAME}' initialized in schema '{POSTGRES_SCHEMA}'.")
            
        # 3. Create indexes only if they do not already exist
        indexes_to_create = [
            ("idx_trusted_keyword", "keyword"),
            ("idx_trusted_published_date", "published_date"),
            ("idx_trusted_source", "source"),
            ("idx_trusted_status", "status"),
            ("idx_trusted_crawl_id", "crawl_id"),
            ("idx_trusted_scraped_at", "scraped_at")
        ]
        
        for idx_name, column in indexes_to_create:
            try:
                # Query PostgreSQL catalog to check if index exists
                query = text(f"""
                    SELECT 1 FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE c.relname = '{idx_name}' AND n.nspname = '{POSTGRES_SCHEMA}';
                """)
                res = conn.execute(query).fetchone()
                if not res:
                    conn.execute(text(f"CREATE INDEX {idx_name} ON {POSTGRES_SCHEMA}.{TABLE_NAME} ({column});"))
                    conn.commit()
                    logger.info(f"[PostgreSQL] Created index {idx_name} on {POSTGRES_SCHEMA}.{TABLE_NAME} ({column}).")
            except Exception as index_err:
                logger.warning(f"[PostgreSQL Warning] Could not verify or create index {idx_name}: {index_err}")
                
        # 4. Dynamic migration / structure check
        try:
            inspector = inspect(engine)
            table_names = inspector.get_table_names(schema=POSTGRES_SCHEMA)
            if TABLE_NAME in table_names:
                columns = [col['name'] for col in inspector.get_columns(TABLE_NAME, schema=POSTGRES_SCHEMA)]
                logger.info(f"[PostgreSQL] Migration check: table '{TABLE_NAME}' verified with columns: {columns}")
        except Exception as mig_err:
            logger.warning(f"[PostgreSQL Warning] Dynamic migration check failed: {mig_err}")
            
    except OperationalError as oe:
        logger.error(f"[PostgreSQL Connection Failure] Database is unavailable or timed out: {oe}")
        raise oe
    except Exception as e:
        logger.error(f"[PostgreSQL Error] Failed to generate table structures: {e}")
        raise e
    finally:
        if conn:
            conn.close()


def _normalize_query_keyword(raw_keyword) -> str:
    """
    Returns the clean, human-readable active search keyword(s) for a query —
    always derived from SearchQuery.keyword, NEVER from crawled article
    content (e.g. CrawledURL.matched_keywords, which reflects whatever terms
    were found/matched inside a given page and can include incidental terms
    unrelated to what the user actually searched for).

    Mirrors the keyword parsing used in queue_manager.process_search_query
    (JSON list / comma- or newline-separated / plain string) so a
    multi-keyword search still exports a clean "kw1, kw2" string instead of
    raw JSON, rather than something scraped from the page.
    """
    if not raw_keyword:
        return "Unknown"
    raw_keyword = str(raw_keyword).strip()
    if not raw_keyword or raw_keyword == "__config__":
        return "Unknown"
    try:
        parsed = json.loads(raw_keyword)
        if isinstance(parsed, list):
            cleaned = [str(k).strip() for k in parsed if str(k).strip()]
            if cleaned:
                return ", ".join(cleaned)
        else:
            cleaned = str(parsed).strip()
            if cleaned:
                return cleaned
    except Exception:
        pass
    if "," in raw_keyword or "\n" in raw_keyword:
        parts = [p.strip() for p in re.split(r'[,\n]', raw_keyword) if p.strip()]
        if parts:
            return ", ".join(parts)
    return raw_keyword


def _clean_pg_text(val: Optional[str]) -> Optional[str]:
    """
    Strips NUL (0x00) bytes from string fields before sending to PostgreSQL.
    PostgreSQL VARCHAR and TEXT fields are null-terminated C strings and cannot
    contain 0x00 bytes. This sanitizes text safely without altering valid
    multibyte UTF-8 characters.
    """
    if val is None:
        return None
    if isinstance(val, str) and "\x00" in val:
        return val.replace("\x00", "")
    return val


# PostgreSQL CRUD and Synchronizer
def export_search_to_postgres(search_id: int, db_session, since_id: int = 0) -> Tuple[int, int, int]:
    """
    Fetches matching CrawledURL entries for the search_id (optionally only
    those with id > since_id, for incremental sync), classifies and analyzes
    them, and inserts/upserts them into the configured POSTGRES_SCHEMA.POSTGRES_TABLE with native
    ON CONFLICT UPSERT (idempotent — safe to call repeatedly / overlapping
    id ranges, never creates duplicate rows).
    Returns: (upserted_count, failed_count, max_synced_id)
    """
    query_filters = [
        CrawledURL.search_id == search_id,
        CrawledURL.status == "matched",
    ]
    if since_id:
        query_filters.append(CrawledURL.id > since_id)

    records = db_session.scalars(select(CrawledURL).where(*query_filters).order_by(CrawledURL.id.asc())).all()
    logger.info(f"[Incremental Sync] Exporting {len(records)} new record(s) for search {search_id} (since_id={since_id})")

    search_query_record = db_session.scalars(select(SearchQuery).where(SearchQuery.id == search_id)).first()
    # The exported `keyword` column always reflects the active SearchQuery's
    # keyword(s) — never content extracted from the crawled article itself.
    query_keyword = _normalize_query_keyword(search_query_record.keyword if search_query_record else None)

    # Generate a stable UUID based on search_id for crawl_id
    crawl_uuid = uuid.uuid5(uuid.NAMESPACE_DNS, f"search_query_{search_id}")

    pg_db = SessionPostgres()
    upserted_count = 0
    newly_inserted_count = 0
    already_known_count = 0
    failed_count = 0
    max_synced_id = since_id

    try:
        for r in records:
            # Skip if URL is missing
            if not r.url:
                continue

            clean_title = _clean_pg_text(r.title or "Untitled")
            clean_content = _clean_pg_text(r.full_content or "")
            clean_url = _clean_pg_text(r.url)

            # Classify page heuristically
            classification = classify_article(clean_url, clean_title, clean_content, r.language)
            sentiment_val = analyze_sentiment(clean_title, clean_content)

            # Construct PostgreSQL UPSERT statement
            stmt = insert(ScrapedNews).values(
                keyword=_clean_pg_text(query_keyword) or "Unknown",
                title=clean_title,
                url=clean_url,
                source=_clean_pg_text(r.domain or "Unknown"),
                author=_clean_pg_text(r.author or "Unknown"),
                # Prefer the genuinely-extracted publish date; only fall back
                # to discovered_at (crawl-time when unverified) if the
                # dedicated column is unset -- covers rows written before
                # CrawledURL.published_date existed.
                published_date=r.published_date or r.discovered_at or datetime.now(timezone.utc),
                scraped_date=datetime.now(timezone.utc),
                language=_clean_pg_text((classification.get("language") or r.language or "English")[:20]),
                country=_clean_pg_text((classification.get("country_region") or "Unknown")[:50]),
                summary=_clean_pg_text((r.description or r.snippet or "")[:5000]),
                content=clean_content,
                sentiment=_clean_pg_text(sentiment_val),
                category=_clean_pg_text((classification.get("subject_theme") or "General")[:100]),
                image_url=_clean_pg_text(r.image_url),
                crawl_id=crawl_uuid,
                status=_clean_pg_text(r.status or "matched"),
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc)
            )

            # Define ON CONFLICT clause targeting unique 'url' constraint
            stmt = stmt.on_conflict_do_update(
                index_elements=["sourceurl"],
                set_={
                    "keyword": stmt.excluded.keyword,
                    "title": stmt.excluded.title,
                    "source": stmt.excluded.source,
                    "author": stmt.excluded.author,
                    "published_date": stmt.excluded.published_date,
                    "scraped_date": stmt.excluded.scraped_date,
                    "language": stmt.excluded.language,
                    "country": stmt.excluded.country,
                    "summary": stmt.excluded.summary,
                    "content": func.coalesce(func.nullif(stmt.excluded.content, ""), ScrapedNews.content),
                    "sentiment": stmt.excluded.sentiment,
                    "category": stmt.excluded.category,
                    "image_url": stmt.excluded.image_url,
                    "crawl_id": stmt.excluded.crawl_id,
                    "status": stmt.excluded.status,
                    "updated_at": stmt.excluded.updated_at
                }
            )
            # xmax = 0 is a genuine Postgres-only signal for "this row was
            # just inserted, not updated by the ON CONFLICT branch" -- lets
            # the sync log (and its caller-facing summary) say "N new
            # articles, M already known" instead of a bare "upserted" count
            # that reads as "N new" when it may really be almost entirely
            # re-syncs of articles this app already had. Confirmed this
            # distinction matters live (2026-08-25): a 61-site full-dump
            # first-run logged "18,808 successfully upserted" that looked
            # like 18,808 new articles; only 76 were actually new.
            stmt = stmt.returning(literal_column("(xmax = 0)").label("inserted"))

            # Robust single-record execution with retry attempts on connection drops
            max_retries = 3
            success = False
            for attempt in range(1, max_retries + 1):
                try:
                    result = pg_db.execute(stmt)
                    row = result.first()
                    was_new = bool(row.inserted) if row is not None else None
                    pg_db.commit()
                    upserted_count += 1
                    if was_new:
                        newly_inserted_count += 1
                    else:
                        already_known_count += 1
                    if r.id > max_synced_id:
                        max_synced_id = r.id
                    success = True

                    # NOTE: SQLite full_content and raw_html are preserved per production safety rules
                    # (do not clear or nullify SQLite article text)

                    logger.info(
                        f"[PostgreSQL Sync] {'New article' if was_new else 'Already known (refreshed)'}: {r.url}"
                    )
                    break
                except (OperationalError, DBAPIError) as conn_err:
                    pg_db.rollback()
                    logger.warning(f"[PostgreSQL Sync Warning] Connection issue on attempt {attempt} for URL {r.url}: {conn_err}")
                    if attempt == max_retries:
                        logger.error(f"[PostgreSQL Sync Error] Failed to sync article after {max_retries} attempts: {r.url}")
                        failed_count += 1
                        # If error is a DataError (bad text/bytes), don't crash whole sync batch
                        if "DataError" in type(conn_err).__name__ or (hasattr(conn_err, "orig") and "DataError" in type(conn_err.orig).__name__):
                            break
                        raise conn_err
                    time.sleep(1) # Backoff before retry
                except Exception as db_err:
                    pg_db.rollback()
                    logger.error(f"[PostgreSQL Sync Error] Non-retryable database transaction failure for URL {r.url}: {db_err}")
                    failed_count += 1
                    break # Do not retry on programming errors

        # Preserve SQLite records without modifying full_content or raw_html

        logger.info(
            f"[PostgreSQL Sync Completed] Synced search {search_id}. "
            f"{newly_inserted_count} new article(s), {already_known_count} already known (refreshed), "
            f"{failed_count} failed. (Total upsert operations: {upserted_count} -- "
            f"this is NOT the same as new articles found; most of a full-dump run's matches are "
            f"typically re-crawls of already-known content.)"
        )
        return upserted_count, failed_count, max_synced_id
        
    except Exception as e:
        pg_db.rollback()
        logger.error(f"[PostgreSQL Sync Exception] Sync failed for search {search_id}: {e}")
        raise e
    finally:
        pg_db.close()