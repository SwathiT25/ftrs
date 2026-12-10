"""
SATP Data Ingestion Pipeline
============================
Scrapes South Asia Terrorism Portal (satp.org) content and loads it into
PostgreSQL according to the SATP_SCHEMA (satp_assessment, satp_terrorism_updates,
satp_documents, satp_second_sight_articles, satp_incidents, satp_militant_groups).

Second Sight URL scheme (observed from live site, June 2026):
  Listing : https://www.satp.org/second-sight          (may time-out; handled)
  Article  : https://www.satp.org/second-sight-volume-{V}-no-{N}
             e.g. https://www.satp.org/second-sight-volume-3-no-45

Usage
-----
  pip install requests beautifulsoup4 psycopg2-binary python-dateutil --break-system-packages

  export SATP_DB_DSN="postgresql://user:REDACTED@host:5432/satp_db"

  python satp_live.py create-tables
  python satp_live.py assessment --country afghanistan --year 2025
  python satp_live.py updates --date 2026-06-15
  python satp_live.py second-sight
  python satp_live.py second-sight --volume 3 --start-number 1 --end-number 49
  python satp_live.py second-sight --volume 3 --number 45
  python satp_live.py second-sight --limit 5
  python satp_live.py incidents --country bangladesh --year 2024 --month 6
  python satp_live.py documents --country afghanistan
  python satp_live.py documents --all
"""

import argparse
import copy
import json
import logging
import os
import re
import sys
import time
import hashlib
from datetime import date, datetime, timedelta, timezone
from typing import Optional, Tuple
from urllib.parse import urljoin

import psycopg2
import psycopg2.extras
import requests
from bs4 import BeautifulSoup
from dateutil.relativedelta import relativedelta
from dateutil import parser as dateutil_parser

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

BASE_URL = "https://www.satp.org"
ASSESSMENT_URL_TMPL   = BASE_URL + "/terrorism-assessment/{country}-{year}"
UPDATE_URL_TMPL       = BASE_URL + "/terrorism-update/{date_str}"
MILITANT_GROUPS_URL_TMPL = BASE_URL + "/terrorist-groups/{country}"
INCIDENTS_URL_TMPL    = BASE_URL + "/terrorist-activity/{country}-{month_abbr}-{year}"
SECOND_SIGHT_URL      = BASE_URL + "/second-sight"
DOCUMENTS_URL_TMPL    = BASE_URL + "/documents/{country}"
SECOND_SIGHT_ARTICLE_URL_TMPL = BASE_URL + "/second-sight-volume-{volume}-no-{number}"

MONTH_ABBREVIATIONS = {
    1: "Jan", 2: "Feb", 3: "Mar", 4: "Apr", 5: "May", 6: "Jun",
    7: "Jul", 8: "Aug", 9: "Sep", 10: "Oct", 11: "Nov", 12: "Dec",
}

MILITANT_GROUP_STATUS_COLUMNS = [
    "Proscribed Terrorist/Extremist Groups",
    "Active Terrorist/Insurgent Groups",
    "Inactive Terrorist/Insurgent Groups",
    "In Peace Talks/Ceasefire (Groups/Conglomerates)",
]

SATP_COUNTRIES = [
    "afghanistan", "bangladesh", "bhutan", "india", "maldives",
    "nepal", "pakistan", "sri-lanka",
    "arunachal-pradesh", "assam", "jammu-kashmir", "manipur",
    "meghalaya", "mizoram", "nagaland", "punjab", "tripura",
    "maoist-insurgency",
]

TIMELINE_COUNTRIES = [
    "afghanistan",
    "bangladesh",
    "bhutan",
    "india",
    "maldives",
    "nepal",
    "pakistan",
    "sri-lanka"
]

COUNTRY_DISPLAY_NAMES = {
    "arunachal-pradesh": "India - Arunachal Pradesh",
    "assam":             "India - Assam",
    "jammu-kashmir":     "India - Jammu & Kashmir",
    "manipur":           "India - Manipur",
    "meghalaya":         "India - Meghalaya",
    "mizoram":           "India - Mizoram",
    "nagaland":          "India - Nagaland",
    "punjab":            "India - Punjab",
    "tripura":           "India - Tripura",
    "maoist-insurgency": "India - Maoist Insurgency",
}

SATP_URL_SLUGS = {
    # Countries
    "afghanistan": "afghanistan",
    "bangladesh": "bangladesh",
    "bhutan": "bhutan",
    "india": "india",
    "maldives": "maldives",
    "nepal": "nepal",
    "pakistan": "pakistan",
    "sri-lanka": "srilanka",

    # Indian regions
    "arunachal-pradesh": "india-insurgencynortheast-arunachalpradesh",
    "assam": "india-insurgencynortheast-assam",
    "jammu-kashmir": "india-insurgencynortheast-jammukashmir",
    "manipur": "india-insurgencynortheast-manipur",
    "meghalaya": "india-insurgencynortheast-meghalaya",
    "mizoram": "india-insurgencynortheast-mizoram",
    "nagaland": "india-insurgencynortheast-nagaland",
    "tripura": "india-insurgencynortheast-tripura",

    "punjab": "india-punjab",
    "maoist-insurgency": "india-maoistinsurgency",
}

#helper for derving the correct links for different regions
def get_satp_url_slug(country: str) -> str:
    """
    Returns the SATP URL slug for a country/region.
    Falls back to the normal slug if no mapping exists.
    """
    key = country.lower().strip().replace(" ", "-")

    return SATP_URL_SLUGS.get(key, key)

INCIDENTS_START_YEAR = 2000

DB_DSN = os.environ.get("SATP_DB_DSN", "postgresql://localhost:5432/satp_db")

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

REQUEST_TIMEOUT       = 45
REQUEST_DELAY_SECONDS = 2.0
MAX_RETRIES           = 3

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("satp_pipeline")


# --------------------------------------------------------------------------
# DB layer
# --------------------------------------------------------------------------

DDL = """
CREATE TABLE IF NOT EXISTS satp_assessment (
    assessment_id BIGSERIAL PRIMARY KEY,
    country        VARCHAR(100) NOT NULL,
    year           INTEGER NOT NULL,
    url            TEXT UNIQUE NOT NULL,
    content        TEXT,
    has_table      BOOLEAN DEFAULT FALSE,
    table_content  JSONB,
    scraped_at     TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS satp_terrorism_updates (
    update_id   BIGSERIAL PRIMARY KEY,
    update_date DATE NOT NULL,
    country     VARCHAR(100) NOT NULL,
    headline    TEXT,
    summary     TEXT,
    url         TEXT NOT NULL,
    scraped_at  TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS satp_documents (
    document_id    BIGSERIAL PRIMARY KEY,
    country        VARCHAR(100) NOT NULL,
    document_title TEXT,
    document_url   TEXT UNIQUE,
    pdf_url        TEXT,
    text_content   TEXT,
    scraped_at     TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS satp_second_sight_articles (
    article_id   BIGSERIAL PRIMARY KEY,
    volume       VARCHAR(50),
    title        TEXT,
    article_date DATE,
    url          TEXT UNIQUE NOT NULL,
    article      TEXT,
    scraped_at   TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS satp_incidents (
    incident_id   BIGSERIAL PRIMARY KEY,
    incident_date DATE,
    country       VARCHAR(100),
    description   TEXT,
    description_hash TEXT,
    source_url    TEXT,
    scraped_at    TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS satp_militant_groups (
    id          BIGSERIAL PRIMARY KEY,
    country     VARCHAR(100) NOT NULL,
    group_name  TEXT NOT NULL,
    status      VARCHAR(100),
    url         TEXT UNIQUE NOT NULL,
    content     TEXT,
    scraped_at  TIMESTAMP DEFAULT NOW()
);


CREATE TABLE IF NOT EXISTS satp_scheduler_state
(
    job_name            VARCHAR(100) PRIMARY KEY,
    last_processed_date DATE,
    updated_at          TIMESTAMP DEFAULT NOW()
);
"""


def get_conn():
    return psycopg2.connect(DB_DSN)


def create_tables():
    log.info("Creating tables if they do not exist...")
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(DDL)
            _add_documents_url_unique_constraint_if_missing(cur)
            _add_documents_text_content_column_if_missing(cur)

            _add_terrorism_updates_unique_constraint_if_missing(cur)
            _add_incidents_unique_constraint_if_missing(cur)
        conn.commit()
    migrate_tables()
    log.info("Done.")


def migrate_tables():
    """
    Extension point for future schema migrations.
    text_content column migration is handled in create_tables() via
    _add_documents_text_content_column_if_missing().
    """
    pass


def _add_documents_url_unique_constraint_if_missing(cur):
    cur.execute("""
        SELECT 1
        FROM pg_constraint con
        JOIN pg_class rel ON rel.oid = con.conrelid
        WHERE rel.relname = 'satp_documents'
          AND con.contype = 'u'
          AND con.conkey = (
              SELECT array_agg(attnum)
              FROM pg_attribute
              WHERE attrelid = rel.oid AND attname = 'document_url'
          );
    """)
    if cur.fetchone() is None:
        log.info("Adding unique constraint on documents.document_url")
        cur.execute(
            "ALTER TABLE satp_documents ADD CONSTRAINT satp_documents_document_url_key "
            "UNIQUE (document_url);"
        )


def _add_documents_text_content_column_if_missing(cur):
    """
    Idempotent migration: add text_content column to existing documents tables
    that were created before this column was introduced.
    """
    cur.execute("""
        SELECT 1
        FROM information_schema.columns
        WHERE table_name = 'satp_documents' AND column_name = 'text_content';
    """)
    if cur.fetchone() is None:
        log.info("Adding text_content column to documents table")
        cur.execute("ALTER TABLE satp_documents ADD COLUMN text_content TEXT;")


def _drop_url_unique_constraint_if_present(cur):
    cur.execute("""
        SELECT con.conname
        FROM pg_constraint con
        JOIN pg_class rel ON rel.oid = con.conrelid
        WHERE rel.relname = 'satp_terrorism_updates'
          AND con.contype = 'u'
          AND con.conkey = (
              SELECT array_agg(attnum)
              FROM pg_attribute
              WHERE attrelid = rel.oid AND attname = 'url'
          );
    """)
    for (conname,) in cur.fetchall():
        log.info("Dropping stale unique constraint on terrorism_updates.url: %s", conname)
        cur.execute(f'ALTER TABLE satp_terrorism_updates DROP CONSTRAINT "{conname}";')

def _add_terrorism_updates_unique_constraint_if_missing(cur):
    cur.execute("""
        SELECT 1
        FROM pg_constraint con
        JOIN pg_class rel ON rel.oid = con.conrelid
        WHERE rel.relname = 'satp_terrorism_updates'
          AND con.conname = 'satp_terrorism_updates_unique';
    """)

    if cur.fetchone() is None:
        log.info(
            "Adding composite unique constraint to terrorism_updates"
        )

        cur.execute("""
            ALTER TABLE satp_terrorism_updates
            ADD CONSTRAINT satp_terrorism_updates_unique
            UNIQUE(update_date, country, headline);
        """)

def _add_incidents_unique_constraint_if_missing(cur):
    cur.execute("""
        SELECT 1
        FROM pg_constraint con
        JOIN pg_class rel ON rel.oid = con.conrelid
        WHERE rel.relname = 'satp_incidents'
          AND con.conname = 'satp_incidents_live_unique';
    """)

    if cur.fetchone() is None:
        log.info(
            "Adding composite unique constraint to incidents"
        )

        cur.execute("""
            ALTER TABLE satp_incidents
            ADD CONSTRAINT satp_incidents_live_unique
            UNIQUE(
                incident_date,
                country,
                description_hash
            );
        """)


def upsert_assessment(row: dict):
    sql = """
        INSERT INTO satp_assessment (country, year, url, content, has_table, table_content, scraped_at)
        VALUES (%(country)s, %(year)s, %(url)s, %(content)s, %(has_table)s, %(table_content)s, %(scraped_at)s)
        ON CONFLICT (url) DO UPDATE SET
            country       = EXCLUDED.country,
            year          = EXCLUDED.year,
            content       = EXCLUDED.content,
            has_table     = EXCLUDED.has_table,
            table_content = EXCLUDED.table_content,
            scraped_at    = EXCLUDED.scraped_at;
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, {
                "country": row["country"], "year": row["year"], "url": row["url"],
                "content": row["content"], "has_table": row["has_table"],
                "table_content": json.dumps(row["table_content"]) if row["table_content"] else None,
                "scraped_at": row.get("scraped_at", datetime.now(timezone.utc)),
            })
        conn.commit()


def upsert_terrorism_updates(rows: list):
    if not rows:
        return
    update_dates = sorted({r["update_date"] for r in rows})
    insert_sql = """

    INSERT INTO satp_terrorism_updates
    (
    update_date,
    country,
    headline,
    summary,
    url
    )

    VALUES
    (
    %(update_date)s,
    %(country)s,
    %(headline)s,
    %(summary)s,
    %(url)s
    )

    ON CONFLICT
    (update_date,country,headline)

    DO UPDATE

    SET

    summary=EXCLUDED.summary,

    url=EXCLUDED.url,

    scraped_at=NOW();

    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            _drop_url_unique_constraint_if_present(cur)

            psycopg2.extras.execute_batch(cur, insert_sql, rows)
        conn.commit()


def upsert_militant_groups(rows: list):
    if not rows:
        return
    sql = """
        INSERT INTO satp_militant_groups (country, group_name, status, url, content, scraped_at)
        VALUES (%(country)s, %(group_name)s, %(status)s, %(url)s, %(content)s, %(scraped_at)s)
        ON CONFLICT (url) DO UPDATE SET
            country    = EXCLUDED.country,
            group_name = EXCLUDED.group_name,
            status     = EXCLUDED.status,
            content    = EXCLUDED.content,
            scraped_at = EXCLUDED.scraped_at;
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            psycopg2.extras.execute_batch(cur, sql, [{
                "country": row["country"], "group_name": row["group_name"],
                "status": row["status"], "url": row["url"],
                "content": row["content"],
                "scraped_at": row.get("scraped_at", datetime.now(timezone.utc)),
            } for row in rows])
        conn.commit()


def upsert_second_sight_articles(rows: list):
    if not rows:
        return
    sql = """
        INSERT INTO satp_second_sight_articles (volume, title, article_date, url, article, scraped_at)
        VALUES (%(volume)s, %(title)s, %(article_date)s, %(url)s, %(article)s, %(scraped_at)s)
        ON CONFLICT (url) DO UPDATE SET
            volume       = EXCLUDED.volume,
            title        = EXCLUDED.title,
            article_date = EXCLUDED.article_date,
            article      = EXCLUDED.article,
            scraped_at   = EXCLUDED.scraped_at;
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            psycopg2.extras.execute_batch(cur, sql, [{
                "volume":       row["volume"],
                "title":        row["title"],
                "article_date": row["article_date"],
                "url":          row["url"],
                "article":      row["article"],
                "scraped_at":   row.get("scraped_at", datetime.now(timezone.utc)),
            } for row in rows])
        conn.commit()

def upsert_incidents(rows: list):
    """
    Historical incident ingestion.
    Refreshes incidents from the same source_url while preventing duplicate
    logical incidents across historical and live ingestion.
    """
    if not rows:
        return
    source_urls = sorted({r["source_url"] for r in rows})
    delete_sql = """
        DELETE FROM satp_incidents
        WHERE source_url = ANY(%s);
    """
    insert_sql = """
        INSERT INTO satp_incidents(incident_date,country,description,description_hash,source_url,scraped_at)
        VALUES
        (
            %(incident_date)s,
            %(country)s,
            %(description)s,
            %(description_hash)s,
            %(source_url)s,
            %(scraped_at)s
        )
        ON CONFLICT
        (
            incident_date,
            country,
            description_hash
        )
        DO UPDATE
        SET
            source_url = EXCLUDED.source_url,
            scraped_at = EXCLUDED.scraped_at;
    """

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(delete_sql, (source_urls,))
            psycopg2.extras.execute_batch(
                cur,
                insert_sql,
                rows,
                page_size=100,
            )
        conn.commit()


#upsert_live_incidents
def upsert_live_incidents(rows: list[dict]) -> None:
    """
    Inserts only NEW incidents.
    Historical ingestion still uses upsert_incidents().
    Live extraction uses this function.
    """

    if not rows:
        return
    sql = """
        INSERT INTO satp_incidents
        (
            incident_date,
            country,
            description,
            description_hash,
            source_url,
            scraped_at
        )
        VALUES
        (
            %(incident_date)s,
            %(country)s,
            %(description)s,
            %(description_hash)s,
            %(source_url)s,
            %(scraped_at)s
        );
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            psycopg2.extras.execute_batch(
                cur,
                sql,
                rows,
                page_size=100,
            )
        conn.commit()

#upsert live terrorism updates
def insert_live_terrorism_updates(rows):
    """
    Live extraction only.
    Inserts only NEW rows.
    Existing rows are ignored.
    """

    if not rows:
        return
    sql = """
        INSERT INTO satp_terrorism_updates
        (
            update_date,
            country,
            headline,
            summary,
            url,
            scraped_at
        )
        VALUES
        (
            %(update_date)s,
            %(country)s,
            %(headline)s,
            %(summary)s,
            %(url)s,
            NOW()
        );
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            psycopg2.extras.execute_batch(
                cur,
                sql,
                rows,
                page_size=100,
            )
        conn.commit()

def upsert_documents(rows: list):
    if not rows:
        return
    sql = """
        INSERT INTO satp_documents (country, document_title, document_url, pdf_url, text_content, scraped_at)
        VALUES (%(country)s, %(document_title)s, %(document_url)s, %(pdf_url)s, %(text_content)s, %(scraped_at)s)
        ON CONFLICT (document_url) DO UPDATE SET
            country        = EXCLUDED.country,
            document_title = EXCLUDED.document_title,
            pdf_url        = EXCLUDED.pdf_url,
            text_content   = EXCLUDED.text_content,
            scraped_at     = EXCLUDED.scraped_at;
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            psycopg2.extras.execute_batch(cur, sql, [{
                "country":        row["country"],
                "document_title": row["document_title"],
                "document_url":   row["document_url"],
                "pdf_url":        row["pdf_url"],
                "text_content":   row.get("text_content"),
                "scraped_at":     row.get("scraped_at", datetime.now(timezone.utc)),
            } for row in rows])
        conn.commit()


# --------------------------------------------------------------------------
# HTTP helper
# --------------------------------------------------------------------------

def fetch(url: str) -> Optional[BeautifulSoup]:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = requests.get(url, headers=REQUEST_HEADERS, timeout=REQUEST_TIMEOUT)
            if resp.status_code == 404:
                log.warning("404 Not Found: %s", url)
                return None
            resp.raise_for_status()
            return BeautifulSoup(resp.text, "html.parser")
        except requests.RequestException as e:
            log.warning("Attempt %d/%d failed for %s: %s", attempt, MAX_RETRIES, url, e)
            time.sleep(3 * attempt)
    log.error("Giving up on %s after %d attempts", url, MAX_RETRIES)
    return None


def main_content_node(soup: BeautifulSoup):
    for selector in ["div.content-area", "div#content", "div.col-md-9",
                     "div.main-content", "td.content"]:
        node = soup.select_one(selector)
        if node and node.get_text(strip=True):
            return node
    return soup.body or soup

# --------------------------------------------------------------------------
# helper for live_extraction
# --------------------------------------------------------------------------
def get_last_processed_date(job_name: str):
    sql = """
        SELECT last_processed_date
        FROM satp_scheduler_state
        WHERE job_name = %s;
    """

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (job_name,))
            row = cur.fetchone()

            if row:
                return row[0]

    return None

def set_last_processed_date(job_name: str, last_date: date):
    sql = """
    INSERT INTO satp_scheduler_state (job_name, last_processed_date)
    VALUES (%s, %s)
    ON CONFLICT (job_name)
    DO UPDATE SET
        last_processed_date = EXCLUDED.last_processed_date,
        updated_at = NOW();
    """

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (job_name, last_date))
        conn.commit()

def initialize_terrorism_checkpoint():

    last_date = get_last_processed_date(
        "terrorism_updates"
    )
    log.info(
        "Terrorism checkpoint = %s",
        last_date,
    )
    if last_date is not None:
        return last_date
    
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT MAX(update_date)
                FROM satp_terrorism_updates;
            """)
            last_date = cur.fetchone()[0]

    if last_date is None:
        last_date = date.today() - timedelta(days=1)
    set_last_processed_date(
        "terrorism_updates",
        last_date,
    )
    return last_date


def initialize_incidents_checkpoint():
    last_date = get_last_processed_date(
        "incidents"
    )
    if last_date is not None:
        return last_date

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT MAX(incident_date)
                FROM satp_incidents;
            """)
            last_date = cur.fetchone()[0]
    if last_date is None:
        last_date = date.today().replace(day=1)
    set_last_processed_date(
        "incidents",
        last_date,
    )
    return last_date
# --------------------------------------------------------------------------
# Shared boilerplate / end-marker constants
# --------------------------------------------------------------------------

SATP_BOILERPLATE_EXACT = {
    "home", "latest on satp", "current opening", "search",
    "search on satp", "search terrorism update",
    "keyword", "keyword is required.", "start date", "end date",
}

SATP_CONTENT_END_MARKERS = (
    "latest on satp",
    "fatalities in terrorist violence",
    "quick links",
    "social links",
    "second sight is a project",
    "data and assessments from second sight",
)


def _is_satp_boilerplate(text: str) -> bool:
    return re.sub(r"\s+", " ", text).strip().lower() in SATP_BOILERPLATE_EXACT


def _walk_from_anchor(anchor) -> list:
    BLOCK = ["p", "div", "li", "blockquote", "h2", "h3", "h4", "h5", "td"]
    SKIP  = {"nav", "script", "style", "form", "iframe", "header", "footer"}

    paragraphs = []
    for el in anchor.find_all_next(BLOCK + list(SKIP)):
        if el.name in SKIP:
            continue
        if el.find(BLOCK):
            continue
        txt = el.get_text(separator=" ", strip=True)
        if not txt:
            continue
        norm = re.sub(r"\s+", " ", txt).strip().lower()
        if any(norm == m or norm.startswith(m) for m in SATP_CONTENT_END_MARKERS):
            break
        if _is_satp_boilerplate(txt):
            continue
        paragraphs.append(txt)
    return list(dict.fromkeys(paragraphs))


def _content_density_fallback(soup) -> list:
    best, best_score, best_depth = None, 0, 0
    for candidate in soup.find_all(["td", "div"]):
        ps = [p for p in candidate.find_all("p") if len(p.get_text(strip=True)) > 50]
        if len(ps) < 2:
            continue
        score = sum(len(p.get_text(strip=True)) for p in ps)
        depth = len(list(candidate.parents))
        if score > best_score or (score == best_score and depth > best_depth):
            best_score, best_depth, best = score, depth, candidate

    if best is None:
        return []
    return list(dict.fromkeys(
        p.get_text(separator=" ", strip=True)
        for p in best.find_all("p")
        if len(p.get_text(strip=True)) > 30
    ))


# --------------------------------------------------------------------------
# Scraper: assessment
# --------------------------------------------------------------------------

TITLE_RE = re.compile(
    r"^\s*(?P<country>.+?)\s*:\s*Assessment\s*-\s*(?P<year>\d{4})\s*$",
    re.IGNORECASE,
)


def parse_title(title_node) -> Optional[dict]:
    raw = title_node.get_text(strip=True)
    normalized = raw.replace("\xa0", " ").replace("–", "-").replace("—", "-")
    normalized = re.sub(r"\s+", " ", normalized).strip()
    m = TITLE_RE.match(normalized)
    if not m:
        return None
    return {"country": m.group("country").strip(), "year": int(m.group("year"))}


def _own_rows(table):
    return [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]


def _own_cells(table):
    cells = []
    for tr in _own_rows(table):
        cells.extend(c for c in tr.find_all(["td", "th"]) if c.find_parent("table") is table)
    return cells


def is_real_data_table(table) -> bool:
    rows = _own_rows(table)
    if len(rows) < 3:
        return False
    max_cols = max(
        (len(r.find_all(["td", "th"], recursive=False)) for r in rows), default=0
    )
    if max_cols < 3:
        return False
    cells = _own_cells(table)
    total_cells = len(cells)
    if total_cells == 0:
        return False
    numeric_cells = sum(bool(re.search(r"\d", c.get_text())) for c in cells)
    avg_cell_length = sum(len(c.get_text(" ", strip=True)) for c in cells) / total_cells
    has_headers = any(c.name == "th" for c in cells)
    return (
        has_headers or (numeric_cells / total_cells > 0.20 and avg_cell_length < 100)
    ) and avg_cell_length < 150


def extract_tables(content_node, source_url: str) -> list:
    all_tables = content_node.find_all("table")
    data_tables = [t for t in all_tables if is_real_data_table(t)]
    table_content = []
    for idx, table in enumerate(data_tables, start=1):
        own_rows = _own_rows(table)
        headers = [
            c.get_text(strip=True)
            for tr in own_rows
            for c in tr.find_all("th", recursive=False)
        ]
        rows = []
        for tr in own_rows:
            cells = tr.find_all("td", recursive=False)
            if not cells:
                continue
            rows.append([td.get_text(strip=True) for td in cells])
        if not headers and rows:
            first_row = rows[0]
            if all(cell and not cell.replace(",", "").replace(".", "").isdigit()
                   for cell in first_row):
                headers = first_row
                rows = rows[1:]
        table_content.append({
            "table_index": idx, "source_url": source_url,
            "headings": headers, "rows": rows, "html": str(table),
        })
    return table_content, data_tables


def scrape_assessment(country: str, year: int) -> Optional[dict]:
    country_slug = get_satp_url_slug(country)
    url = ASSESSMENT_URL_TMPL.format(country=country_slug, year=year)
    log.info("Fetching assessment: %s", url)
    soup = fetch(url)
    if soup is None:
        return None
    title_node   = soup.find("h1")
    content_node = soup.select_one("div.table-responsive")

    if content_node:
        page_text = content_node.get_text(" ", strip=True).lower()

        if "no data currently available" in page_text:
            log.info(f"No assessment published yet for {country} {year}")
            return None

    if title_node is None:
        log.warning("No <h1> title found, skipping: %s", url)
        return None
    if content_node is None:
        log.warning("No div.table-responsive content found, skipping: %s", url)
        return None
    parsed_title = parse_title(title_node)
    if parsed_title is None:
        log.warning("Could not parse country/year from title %r, skipping: %s",
                    title_node.get_text(strip=True), url)
        return None
    page_country = parsed_title["country"]
    page_year    = parsed_title["year"]
    table_content, data_tables = extract_tables(content_node, url)
    has_table  = len(table_content) > 0
    content_copy = copy.copy(content_node)
    data_table_html = {str(t) for t in data_tables}
    for table in content_copy.find_all("table"):
        if str(table) in data_table_html:
            table.extract()
    paragraphs = []
    block_tags = content_copy.find_all(
        ["p", "div", "li", "blockquote", "h1", "h2", "h3", "h4", "h5", "td"]
    )
    block_tag_set = set(block_tags)
    if block_tags:
        for block in block_tags:
            if any(child in block_tag_set for child in block.find_all(
                ["p", "div", "li", "blockquote", "h1", "h2", "h3", "h4", "h5", "td"]
            )):
                continue
            txt = block.get_text(separator=" ", strip=True)
            if txt:
                paragraphs.append(txt)
    if not paragraphs:
        raw = content_copy.get_text(separator="\n", strip=True)
        paragraphs = [line for line in raw.splitlines() if line.strip()]
    content_text = "\n\n".join(dict.fromkeys(paragraphs))
    log.info("Assessment parsed: %s %s — %d tables, %d chars",
             page_country, page_year, len(table_content), len(content_text))
    return {
        "country": page_country, "year": page_year, "url": url,
        "content": content_text, "has_table": has_table,
        "table_content": table_content if table_content else None,
        "scraped_at": datetime.now(timezone.utc),
    }


def ingest_assessment_range(country: str, start_year: int, end_year: int):
    for year in range(start_year, end_year + 1):
        row = scrape_assessment(country, year)
        if row:
            upsert_assessment(row)
            log.info("Saved assessment %s-%s (%d chars, has_table=%s)",
                     row["country"], row["year"], len(row["content"]), row["has_table"])
        time.sleep(REQUEST_DELAY_SECONDS)


# --------------------------------------------------------------------------
# Scraper: terrorism_updates
# --------------------------------------------------------------------------

# Dates whose page could not be fetched (network / HTTP error). A failed fetch returns [] like an empty day, so without this the
# checkpoint moved past a failed date as soon as a LATER date had rows, and the failed date was never retried (08/12/2026).
_FAILED_FETCH_DATES: set = set()


def scrape_terrorism_update(d: date) -> list:
    date_str = f"{d.day}-{d.month}-{d.year}"
    url = UPDATE_URL_TMPL.format(date_str=date_str)
    log.info("Fetching terrorism update: %s", url)
    soup = fetch(url)
    if soup is None:
        _FAILED_FETCH_DATES.add(d)
        return []
    content_node = soup.select_one("div.table-responsive")

    page_text = content_node.get_text(" ", strip=True).lower()
    if "no data currently available" in page_text:
        log.info("No update published yet for %s", d)
        return None

    if content_node is None:
        log.warning("No div.table-responsive found on terrorism update page: %s", url)
        return []
    rows = []
    current_country = None
    for tr in content_node.find_all("tr"):
        tds = tr.find_all("td")
        if not tds:
            continue
        td = tds[0]
        bold_tags  = td.find_all("b")
        paragraphs = td.find_all("p")
        has_img    = td.find("img") is not None
        if has_img and bold_tags and not paragraphs:
            current_country = bold_tags[0].get_text(strip=True)
            continue
        if bold_tags and paragraphs:
            headline = bold_tags[0].get_text(strip=True)
            summary  = "\n\n".join(
                p.get_text(" ", strip=True) for p in paragraphs if p.get_text(strip=True)
            )
            if headline and summary:
                rows.append({
                    "update_date": d,
                    "country":     current_country or "Unknown",
                    "headline":    headline,
                    "summary":     summary,
                    "url":         url,
                })
    if not rows:
        log.warning("No structured update rows parsed for %s", url)
    return rows


def ingest_updates_range(start_date: date, end_date: date):
    d = start_date
    while d <= end_date:
        rows = scrape_terrorism_update(d)
        if rows:
            upsert_terrorism_updates(rows)
            log.info("Saved %d update row(s) for %s", len(rows), d.isoformat())
        time.sleep(REQUEST_DELAY_SECONDS)
        d += timedelta(days=1)


def live_terrorism_updates():
    last_date = initialize_terrorism_checkpoint()
    current_date = last_date + timedelta(days=1)
    today = date.today()
    latest_update_date = last_date
    inserted_any = False
    first_failed = None   # first date whose page could not be fetched: the checkpoint never passes it
    log.info(
        "Checking terrorism updates from %s to %s",
        current_date,
        today,
    )
    if current_date > today:
        log.info("No new terrorism updates.")
        
    while current_date <= today:
        rows = scrape_terrorism_update(current_date)
        if current_date in _FAILED_FETCH_DATES:
            _FAILED_FETCH_DATES.discard(current_date)
            if first_failed is None:
                first_failed = current_date
            log.warning("Terrorism update page for %s could not be fetched; it will be retried on the next run.", current_date)
            try:
                from audit_trail import log_event
                log_event(-1, "SATP", "terrorism_updates", "WARNING",
                          f"fetch failed for {current_date}; checkpoint will not pass it, retried on the next run")
            except Exception:
                pass
        if rows is None:
            current_date += timedelta(days=1)
            continue
        if not rows:
            current_date += timedelta(days=1)
            continue
        new_rows = []
        seen_in_batch = set()
        for row in rows:
            key = (row["update_date"], row["country"], row["headline"])
            if key in seen_in_batch:
                continue
            if terrorism_update_exists(
                row["update_date"],
                row["country"],
                row["headline"],
            ):
                continue
            seen_in_batch.add(key)
            new_rows.append(row)

        if new_rows:
            insert_live_terrorism_updates(new_rows)
            inserted_any = True
            latest_date = max(
                row["update_date"]
                for row in new_rows
            )
            if latest_date > latest_update_date:
                latest_update_date = latest_date
            log.info(
                "%d new terrorism update(s) inserted for %s.",
                len(new_rows),
                current_date,
            )

        current_date += timedelta(days=1)
    if inserted_any:
        checkpoint = latest_update_date
        if first_failed is not None and checkpoint >= first_failed:
            checkpoint = first_failed - timedelta(days=1)   # rows already saved for later dates are skipped as duplicates next time
        set_last_processed_date(
            "terrorism_updates",
            checkpoint,
        )

#helper function for live assessments
def get_latest_assessment_year(country):
    """
    Returns the latest assessment year stored for a country.
    Returns None if no assessment exists.
    """

    sql = """
        SELECT MAX(year)
        FROM satp_assessment
        WHERE
        REPLACE(REPLACE(LOWER(country),' ',''),'-','')
        =
        REPLACE(REPLACE(LOWER(%s),' ',''),'-','');
    """

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (country,))
            row = cur.fetchone()

            if row:
                return row[0]

    return None

def live_assessments():
    current_year = date.today().year
    log.info("Checking assessment updates...")

    for country in SATP_COUNTRIES:
        try:
            max_year = get_latest_assessment_year(country)
            # Should never happen after bootstrap,
            # but keeps the function safe.
            if max_year is None:
                start_year = 2000
            else:
                start_year = max_year
            log.info(
                "%s : checking %d -> %d",
                country,
                start_year,
                current_year,
            )

            for year in range(start_year, current_year + 1):
                row = scrape_assessment(country, year)
                if row is None:
                    continue
                existing = get_existing_assessment(
                    row["url"]
                )

                # New assessment
                if existing is None:
                    upsert_assessment(row)
                    log.info(
                        "%s %d : inserted",
                        country,
                        year,
                    )
                    continue
                existing_hash = assessment_hash(
                    existing["content"],
                    existing["table_content"],
                )
                new_hash = assessment_hash(
                    row["content"],
                    row["table_content"],
                )
                if existing_hash == new_hash:
                    log.info(
                        "%s %d : unchanged",
                        country,
                        year,
                    )
                    continue
                upsert_assessment(row)
                log.info(
                    "%s %d : updated",
                    country,
                    year,
                )
                time.sleep(REQUEST_DELAY_SECONDS)

        except Exception:
            log.exception(
                "Assessment sync failed for %s",
                country,
            )


# --------------------------------------------------------------------------
# Scraper: militant_groups
# --------------------------------------------------------------------------

def scrape_group_profile(url: str) -> Optional[str]:
    log.info("Scraping profile: %s", url)
    soup = fetch(url)
    if soup is None:
        log.warning("Failed to scrape profile: %s (no response)", url)
        return None
    h1 = soup.find("h1")
    if h1 is None:
        log.warning("Failed to scrape profile: %s (no <h1> found)", url)
        return None
    paragraphs = _walk_from_anchor(h1)
    if not paragraphs:
        log.warning("Failed to scrape profile: %s (no narrative text found after <h1>)", url)
        return None
    return "\n\n".join(paragraphs)


def scrape_militant_groups(country: str) -> list:
    country_slug = get_satp_url_slug(country)
    url = MILITANT_GROUPS_URL_TMPL.format(country=country_slug)
    log.info("Fetching militant groups: %s", url)
    soup = fetch(url)
    if soup is None:
        return []
    table = soup.select_one("table.table-bordered") or soup.select_one("table")
    if table is None:
        log.warning("No groups table found: %s", url)
        return []
    own_rows  = _own_rows(table)
    data_row  = None
    for tr in own_rows:
        tds = tr.find_all("td", recursive=False)
        if tds:
            data_row = tds
            break
    if not data_row:
        log.warning("Militant groups table has no <td> data row: %s", url)
        return []
    seen_urls    = set()
    page_country = country.strip().title()
    rows         = []
    for col_index, td in enumerate(data_row):
        status = (
            MILITANT_GROUP_STATUS_COLUMNS[col_index]
            if col_index < len(MILITANT_GROUP_STATUS_COLUMNS)
            else None
        )
        for link in td.find_all("a", href=True):
            group_name = link.get_text(strip=True)
            href       = link["href"].strip()
            if not group_name or not href:
                continue
            full_url = urljoin(BASE_URL + "/", href)
            if full_url in seen_urls:
                continue
            seen_urls.add(full_url)
            rows.append({
                "country": page_country, "group_name": group_name,
                "status": status, "url": full_url,
                "content": None, "scraped_at": datetime.now(timezone.utc),
            })
    log.info("Found %d militant groups for %s", len(rows), country)
    
    for row in rows:
        try:
            row["content"] = scrape_group_profile(row["url"])
        except Exception as e:
            log.warning(
                "Failed to scrape profile: %s (%s)",
                row["url"],
                e,
            )
            row["content"] = None

        try:
            upsert_militant_groups([row])
            log.info(
                "Stored militant group: %s",
                row["group_name"],
            )
        except Exception:
            log.exception(
                "Failed storing militant group: %s",
                row["group_name"],
            )
        time.sleep(REQUEST_DELAY_SECONDS)

    return


# --------------------------------------------------------------------------
# Scraper: second_sight_articles
# --------------------------------------------------------------------------

_SS_URL_RE = re.compile(r"/second-sight-volume-(\d+)-no-(\d+)$", re.IGNORECASE)

BANNER_TEXTS = {
    "second sight",
    "occasional commentaries on security & strategy",
    "south asia terrorism portal",
}

_SS_ARTICLE_END_MARKERS = (
    "second sight is a project",
    "data and assessments from second sight",
    "latest on satp",
    "fatalities in terrorist violence",
    "quick links",
    "social links",
)

_SS_META_RE = re.compile(
    r"volume\s*(?P<vol>\d+)[,\s]+no\.\s*(?P<num>\d+)[,\s]+"
    r"(?P<date>[A-Za-z]+\.?\s+\d{1,2},?\s+\d{4})",
    re.IGNORECASE,
)


def _parse_ss_date(date_text: str) -> Optional[date]:
    normalized = date_text.replace("\xa0", " ").strip().rstrip(".")
    if not normalized:
        return None
    try:
        return dateutil_parser.parse(normalized, fuzzy=True).date()
    except (ValueError, OverflowError):
        log.warning("Could not parse Second Sight date %r", date_text)
        return None


def _scrape_ss_article_page(url: str, known_title: str = None) -> Optional[dict]:
    log.info("Scraping Second Sight article: %s", url)
    soup = fetch(url)
    if soup is None:
        return None

    volume_label = None
    article_num  = None
    article_date = None

    for el in soup.find_all(["p", "font", "div", "td", "span"]):
        raw = el.get_text(" ", strip=True).replace("\xa0", " ")
        if len(raw) > 120:
            continue
        m = _SS_META_RE.search(raw)
        if m:
            article_num  = int(m.group("num"))
            volume_label = f"Volume-{m.group('vol')}, No. {article_num}"
            article_date = _parse_ss_date(m.group("date").strip())
            break

    url_m = _SS_URL_RE.search(url)
    if url_m:
        if article_num is None:
            article_num = int(url_m.group(2))
        if volume_label is None:
            volume_label = f"Volume-{url_m.group(1)}, No. {article_num}"

    SITE_CHROME = {
        "second sight",
        "occasional commentaries on security & strategy",
        "south asia terrorism portal",
    }

    title_text = known_title
    if not title_text:
        for tag in soup.find_all(["strong", "b"]):
            candidate = tag.get_text(strip=True)
            if not candidate or candidate.lower() in SITE_CHROME:
                continue
            if tag.find_parent("p"):
                title_text = candidate
                break

    if not title_text:
        slug = url.rstrip("/").split("/")[-1]
        slug_clean = re.sub(r"^second-sight-", "", slug, flags=re.IGNORECASE)
        title_text = slug_clean.replace("-", " ").title()
        log.warning("Title derived from URL slug: %r", title_text)

    SKIP_PARENTS = {"nav", "header", "footer", "script", "style"}
    body_paragraphs = []
    collecting = False

    for p in soup.find_all("p"):
        if any(p.find_parent(sp) for sp in SKIP_PARENTS):
            continue
        txt = p.get_text(separator=" ", strip=True).replace("\xa0", " ")
        if not txt:
            continue
        norm = re.sub(r"\s+", " ", txt).lower()
        if any(norm.startswith(m) for m in _SS_ARTICLE_END_MARKERS):
            break
        if norm in BANNER_TEXTS:
            continue
        if "data and assessments from second sight" in norm:
            continue
        if _SS_META_RE.search(txt.replace("\xa0", " ")):
            collecting = True
            continue
        body_paragraphs.append(txt)

    seen: set = set()
    deduped = []
    for p in body_paragraphs:
        if p not in seen:
            seen.add(p)
            deduped.append(p)
    deduped = [p for p in deduped if len(p.split()) >= 4]

    if not deduped:
        deduped = _content_density_fallback(soup)
    if not deduped:
        log.warning("No article content extracted from: %s", url)
        return None

    return {
        "volume":       volume_label or "Unknown",
        "title":        title_text or "Untitled",
        "article_date": article_date,
        "url":          url,
        "article":      "\n\n".join(deduped),
        "scraped_at":   datetime.now(timezone.utc),
    }


def _scrape_ss_listing() -> list:
    log.info("Fetching Second Sight listing page: %s", SECOND_SIGHT_URL)
    soup = fetch(SECOND_SIGHT_URL)
    if soup is None:
        log.warning("Second Sight listing page unreachable; will use direct URL generation.")
        return []
    table = soup.select_one("table.table-bordered") or soup.select_one("table")
    if table is None:
        log.warning("No listing table found on Second Sight page.")
        return []
    entries = []
    for tr in _own_rows(table):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 3:
            continue
        volume_text = cells[0].get_text(" ", strip=True)
        link        = cells[1].find("a", href=True)
        date_text   = cells[2].get_text(" ", strip=True)
        if not volume_text or link is None:
            continue
        title_text = link.get_text(strip=True)
        href       = link["href"].strip()
        if not title_text or not href:
            continue
        entries.append({
            "volume":       volume_text,
            "title":        title_text,
            "article_date": _parse_ss_date(date_text),
            "url":          urljoin(BASE_URL + "/", href),
        })
    log.info("Second Sight listing: found %d entries", len(entries))
    return entries


#helper for comparing data for live extraction
def assessment_hash(content, table_content):
    """
    Generate a deterministic hash for an assessment.
    """
    payload = json.dumps(
        {
            "content": content or "",
            "table_content": table_content or [],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(
        payload.encode("utf-8")
    ).hexdigest()


def get_existing_assessment(url):
    """
    Returns existing assessment content if present.
    """

    sql = """
        SELECT
            content,
            table_content
        FROM satp_assessment
        WHERE url=%s;
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (url,))
            row = cur.fetchone()
            if row is None:
                return None
            return {
                "content": row[0],
                "table_content": row[1],
            }

def second_sight_article_exists(url: str) -> bool:

    sql = """
        SELECT 1
        FROM satp_second_sight_articles
        WHERE url = %s
        LIMIT 1;
    """

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (url,))
            return cur.fetchone() is not None

def incident_exists(incident_date: date, country: str,description: str) -> bool:
    """
    Returns True if the incident is already present in DB.
    Used only by the live extraction pipeline.
    """
    description_hash = hashlib.sha256(
        description.encode("utf-8")
    ).hexdigest()

    sql = """
        SELECT 1
        FROM satp_incidents
        WHERE incident_date = %s
          AND country = %s
          AND description_hash = %s
        LIMIT 1;
    """

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql,
                (
                    incident_date,
                    country,
                    description_hash,
                ),
            )

            return cur.fetchone() is not None

def document_exists(document_url):

    sql = """
        SELECT 1
        FROM satp_documents
        WHERE document_url = %s
        LIMIT 1;
    """

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (document_url,))
            return cur.fetchone() is not None

def terrorism_update_exists(update_date, country, headline):
    """
    Used only by the live extraction.
    """
    sql = """
        SELECT 1
        FROM satp_terrorism_updates
        WHERE update_date = %s
          AND country = %s
          AND headline = %s
        LIMIT 1;
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                sql,
                (
                    update_date,
                    country,
                    headline,
                ),
            )
            return cur.fetchone() is not None


def live_second_sight():
    """
    Live extraction for Second Sight.

    Every run:
        - Fetch the Second Sight listing page.
        - Compare every article URL with the database.
        - Scrape only articles that do not already exist.
    """
    log.info("Checking Second Sight articles...")
    listing = _scrape_ss_listing()
    if not listing:
        log.info("Second Sight listing unavailable.")
        return
    rows = []

    for article in listing:
        # Already present?
        if second_sight_article_exists(article["url"]):
            continue
        log.info("New Second Sight article found: %s", article["title"])

        try:
            result = _scrape_ss_article_page(
                article["url"],
                known_title=article["title"],
            )
            if result:
                rows.append(result)
        except Exception:
            log.exception(
                "Failed scraping %s",
                article["url"],
            )
        time.sleep(REQUEST_DELAY_SECONDS)

    if not rows:
        log.info("No new Second Sight articles.")
        return
    upsert_second_sight_articles(rows)
    log.info(
        "%d new Second Sight article(s) inserted.",
        len(rows),
    )


def live_incidents() -> None:
    """
    Live extraction for Incident Timeline.
    Every hour:
        - Start from the last processed checkpoint.
        - Re-scrape that month (to catch late additions).
        - Insert only new incidents.
        - Update the checkpoint only if new incidents are inserted.
    """

    last_date = initialize_incidents_checkpoint()
    current = date(
        last_date.year,
        last_date.month,
        1,
    )
    today = date.today()

    latest_incident_date = last_date
    inserted_any = False
    log.info("Checking Incident Timeline...")

    while current <= today:
        year = current.year
        month = current.month
        for country in SATP_COUNTRIES:
            try:
                rows = scrape_incidents(
                    country=country,
                    year=year,
                    month=month,
                )
                if not rows:
                    continue
                new_rows = []
                for row in rows:
                    if incident_exists(
                        incident_date=row["incident_date"],
                        country=row["country"],
                        description=row["description"],
                    ):
                        continue
                    new_rows.append(row)

                if not new_rows:
                    log.info(
                        "%s : No new incidents.",
                        country,
                    )
                    continue

                upsert_live_incidents(new_rows)
                inserted_any = True
                latest_date = max(
                    row["incident_date"]
                    for row in new_rows
                )
                if latest_date > latest_incident_date:
                    latest_incident_date = latest_date
                log.info(
                    "%s : %d new incident(s) inserted.",
                    country,
                    len(new_rows),
                )
            except Exception:
                log.exception(
                    "Incident live sync failed for %s",
                    country,
                )
            time.sleep(REQUEST_DELAY_SECONDS)
        current += relativedelta(months=1)
    if inserted_any:
        set_last_processed_date(
            "incidents",
            latest_incident_date,
        )


def live_documents():
    logging.info("Checking Documents...")

    for country in SATP_COUNTRIES:
        country_slug = get_satp_url_slug(country)
        listing_url = f"https://www.satp.org/documents/{country_slug}"
        logging.info(f"Checking {country} documents...")
        soup = fetch(listing_url)
        if soup is None:
            continue
        table = (
            soup.select_one("table.grid")
            or soup.select_one("div.table-responsive table")
        )

        if not table:
            logging.warning(f"No document table found for {country}")
            continue

        rows = table.find_all("tr")[1:]
        new_docs = 0
        for row in rows:
            cols = row.find_all("td")
            if len(cols) < 2:
                continue
            a = cols[1].find("a")
            if not a:
                continue
            title = a.get_text(strip=True)
            document_url = urljoin(BASE_URL, a["href"])
            # Already scraped?
            if document_exists(document_url):
                continue
            logging.info(f"New document found: {title}")

            try:
                pdf_url, text_content = scrape_document_detail(document_url)
            except Exception:
                log.exception("Failed %s", document_url)
                continue

            document = {
                "country": COUNTRY_DISPLAY_NAMES.get(
                    country,
                    country.replace("-", " ").title()
                ),
                "document_title": title,
                "document_url": document_url,
                "pdf_url": pdf_url,
                "text_content": text_content,
            }

            upsert_documents([document])
            new_docs += 1
            logging.info(f"Inserted: {title}")
            time.sleep(REQUEST_DELAY_SECONDS)

        if new_docs == 0:
            logging.info(f"{country}: No new documents.")
        else:
            logging.info(f"{country}: {new_docs} new document(s) inserted.")



def _build_ss_urls(volume: int, start_number: int, end_number: int) -> list:
    return [
        SECOND_SIGHT_ARTICLE_URL_TMPL.format(volume=volume, number=n)
        for n in range(start_number, end_number + 1)
    ]


def scrape_second_sight(
    volume: int        = None, number: int = None,
    start_number: int  = None, end_number: int = None,
    limit: int         = None, volume_filter: str = None,
) -> list:
    urls_to_scrape: list = []

    if volume is not None and number is not None:
        urls_to_scrape = [SECOND_SIGHT_ARTICLE_URL_TMPL.format(volume=volume, number=number)]
    elif volume is not None and (start_number is not None or end_number is not None):
        urls_to_scrape = _build_ss_urls(volume, start_number or 1, end_number or 999)
    else:
        listing_entries = _scrape_ss_listing()
        if listing_entries:
            if volume_filter:
                listing_entries = [
                    e for e in listing_entries
                    if volume_filter.strip().lower() in e["volume"].strip().lower()
                ]
            if limit is not None:
                listing_entries = listing_entries[:limit]
            urls_to_scrape = listing_entries
        else:
            default_volume = volume or 3
            urls_to_scrape = _build_ss_urls(default_volume, start_number or 1, end_number or 60)

        if limit is not None:
            urls_to_scrape = urls_to_scrape[:limit]

    stored_count = 0
    for item in urls_to_scrape:
        url = item["url"] if isinstance(item, dict) else item
        known_title = item.get("title") if isinstance(item, dict) else None
        try:
            result = _scrape_ss_article_page(
                url,
                known_title=known_title,
            )
        except Exception as e:
            log.warning(
                "Exception scraping %s: %s",
                url,
                e,
            )
            result = None

        if result:
            try:
                upsert_second_sight_articles([result])
                stored_count += 1
                log.info(
                    "Stored article: %s",
                    result["title"],
                )
            except Exception:
                log.exception(
                    "Failed storing article: %s",
                    url,
                )
        time.sleep(REQUEST_DELAY_SECONDS)
    log.info("Second Sight: stored %d article(s)",stored_count,)
    return

def ingest_second_sight(
    volume: int = None, number: int = None,
    start_number: int = None, end_number: int = None,
    limit: int = None, volume_filter: str = None,
):
    scrape_second_sight(
        volume=volume,
        number=number,
        start_number=start_number,
        end_number=end_number,
        limit=limit,
        volume_filter=volume_filter,
    )

    log.info("Finished scraping Second Sight articles.")


# --------------------------------------------------------------------------
# Scraper: documents
# --------------------------------------------------------------------------
#
# Detail page structure — two observed variants:
#
#   Variant A — PDF only (Image 1):
#     Minimal page with a "Download Document" link; little/no inline text.
#     → pdf_url populated, text_content = None.
#
#   Variant B — Full inline text (Image 2):
#     Article body lives in:  div#printContent > table > tbody > tr > td[align=justify]
#     May also have a "Download Document" link.
#     → Both pdf_url and text_content may be populated.
#
# Text extraction selector priority (first match with >100 chars wins):
#   1. div#printContent td[align=justify]   ← confirmed from DevTools
#   2. div#printContent td[align='justify'] ← alternate quote style
#   3. div#printContent                     ← whole container fallback
#   4. td[align=justify]                    ← without printContent wrapper
#   5. content-density heuristic            ← last resort
# --------------------------------------------------------------------------

# CSS selectors tried in order to locate the main text body on a document page
_DOC_TEXT_SELECTORS = [
    "div#printContent td[align=justify]",
    "div#printContent td[align='justify']",
    "div#printContent",
    "td[align=justify]",
]

# Exact normalised paragraph texts to discard as site chrome
_DOC_BOILERPLATE_EXACT = {
    "download document",
    "home",
    "latest on satp",
    "search",
    "south asia terrorism portal",
}

# Stop collecting when a paragraph starts with any of these strings
_DOC_TEXT_END_MARKERS = (
    "latest on satp",
    "fatalities in terrorist violence",
    "quick links",
    "social links",
)


def _extract_document_text(soup: BeautifulSoup, document_url: str) -> Optional[str]:
    """
    Extract inline article text from a document detail page.

    Tries the known CSS selectors first (reflecting the div#printContent
    structure visible in the DevTools screenshot), then falls back to the
    content-density heuristic used elsewhere in the pipeline.

    Returns None if no meaningful text is found.
    """
    content_node = None
    for selector in _DOC_TEXT_SELECTORS:
        node = soup.select_one(selector)
        if node and len(node.get_text(strip=True)) > 100:
            content_node = node
            log.debug("Document text matched by selector %r: %s", selector, document_url)
            break

    if content_node is None:
        log.debug("No selector matched; trying density fallback: %s", document_url)
        paragraphs = _content_density_fallback(soup)
        if paragraphs:
            return "\n\n".join(paragraphs)
        return None

    BLOCK_TAGS   = ["p", "div", "li", "blockquote", "h2", "h3", "h4", "h5"]
    SKIP_PARENTS = {"nav", "header", "footer", "script", "style"}

    paragraphs: list = []
    for el in content_node.find_all(BLOCK_TAGS):
        if any(el.find_parent(sp) for sp in SKIP_PARENTS):
            continue
        # Skip container elements that have block-level children (avoid doubling)
        if el.find(BLOCK_TAGS):
            continue
        txt  = re.sub(r"\s+", " ", el.get_text(separator=" ", strip=True).replace("\xa0", " ")).strip()
        norm = txt.lower()
        if not txt or norm in _DOC_BOILERPLATE_EXACT:
            continue
        if any(norm.startswith(m) for m in _DOC_TEXT_END_MARKERS):
            break
        paragraphs.append(txt)

    # If no block descendants, the content may be raw text directly inside the <td>
    if not paragraphs:
        raw   = content_node.get_text(separator="\n", strip=True)
        lines = [
            re.sub(r"\s+", " ", line).strip()
            for line in raw.splitlines()
            if len(re.sub(r"\s+", " ", line).strip()) > 20
        ]
        paragraphs = [l for l in lines if l.lower() not in _DOC_BOILERPLATE_EXACT]

    # Deduplicate while preserving order
    seen: set = set()
    deduped: list = []
    for p in paragraphs:
        if p not in seen:
            seen.add(p)
            deduped.append(p)

    if not deduped:
        return None

    result = "\n\n".join(deduped)
    log.info("Extracted %d chars of inline text from: %s", len(result), document_url)
    return result


def scrape_document_detail(document_url: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Scrape a document detail page and return ``(pdf_url, text_content)``.

    Logic:
      • pdf_url      — resolved absolute URL to the PDF if a "Download Document"
                       link is present, otherwise None.
      • text_content — extracted body text if the page contains inline article
                       text (Variant B), otherwise None.

    Either or both fields may be populated; both being None signals a page
    that could not be fetched or had no useful content.

    PDF hrefs like ``../../Docs/Document/618.pdf`` are resolved relative to
    ``document_url`` (not BASE_URL) since they climb out of path segments.
    """
    log.info("Scraping document detail: %s", document_url)
    soup = fetch(document_url)
    if soup is None:
        log.warning("Failed to fetch document page: %s", document_url)
        return None, None

    # --- PDF link -----------------------------------------------------------
    pdf_url: Optional[str] = None
    for a in soup.find_all("a", href=True):
        if "download document" in a.get_text(" ", strip=True).lower():
            href = a["href"].strip()
            if href:
                pdf_url = urljoin(document_url, href)
                log.info("PDF link: %s", pdf_url)
            break

    # --- Inline text --------------------------------------------------------
    text_content: Optional[str] = _extract_document_text(soup, document_url)

    # Logging summary
    if pdf_url and text_content:
        log.info("Document has PDF + inline text: %s", document_url)
    elif pdf_url:
        log.info("Document has PDF only: %s", document_url)
    elif text_content:
        log.info("Document has inline text only (no PDF): %s", document_url)
    else:
        log.warning("No PDF or text found on document page: %s", document_url)

    return pdf_url, text_content


def scrape_documents(country: str) -> list:
    country_slug = get_satp_url_slug(country)
    url = DOCUMENTS_URL_TMPL.format(country=country_slug)
    log.info("Fetching documents listing: %s", url)
    soup = fetch(url)
    if soup is None:
        return []

    table = soup.select_one("table.grid") or soup.select_one("div.table-responsive table")
    if table is None:
        log.warning("No documents table found: %s", url)
        return []

    page_country = COUNTRY_DISPLAY_NAMES.get(
        country,
        country.replace("-", " ").title()
    )
    seen_urls = set()
    entries   = []

    for tr in _own_rows(table):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 2:
            continue
        link = tds[1].find("a", href=True)
        if link is None:
            continue
        title = link.get_text(strip=True)
        href  = link["href"].strip()
        if not title or not href:
            continue
        document_url = urljoin(BASE_URL + "/", href)
        if document_url in seen_urls:
            continue
        seen_urls.add(document_url)
        entries.append({"title": title, "document_url": document_url})

    log.info("Found %d documents for %s", len(entries), country)

    #rows = []
    for entry in entries:
        try:
            pdf_url, text_content = scrape_document_detail(entry["document_url"])
        except Exception as e:
            log.warning("Failed to scrape document detail: %s (%s)", entry["document_url"], e)
            pdf_url, text_content = None, None

        row = {
            "country": page_country,
            "document_title": entry["title"],
            "document_url": entry["document_url"],
            "pdf_url": pdf_url,
            "text_content": text_content,
        }

        try:
            upsert_documents([row])

            log.info(
                "Stored document: %s",
                row["document_title"],
            )

        except Exception:
            log.exception(
                "Failed to store document: %s",
                row["document_title"],
            )
        time.sleep(REQUEST_DELAY_SECONDS)

    return 


def ingest_documents(country):
    scrape_documents(country)

    logging.info(
        "Finished scraping documents for %s",
        country,
    )

def ingest_all_documents():
    total = len(SATP_COUNTRIES)
    log.info("Starting full documents scrape: %d countries", total)
    for idx, country in enumerate(SATP_COUNTRIES, start=1):
        log.info("[%d/%d] %s", idx, total, country)
        ingest_documents(country)


# --------------------------------------------------------------------------
# Scraper: incidents
# --------------------------------------------------------------------------

MONTH_NAME_TO_NUMBER = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}

INCIDENT_DATE_RE = re.compile(r"^\s*(?P<month_name>[A-Za-z]+)\s*-\s*(?P<day>\d{1,2})\s*$")


def parse_incident_date(date_text: str, year: int, fallback_month: int) -> Optional[date]:
    normalized = date_text.replace("\xa0", " ").strip()
    m = INCIDENT_DATE_RE.match(normalized)
    if not m:
        return None
    month_num = MONTH_NAME_TO_NUMBER.get(m.group("month_name").strip().lower(), fallback_month)
    try:
        return date(year, month_num, int(m.group("day")))
    except ValueError:
        log.warning("Invalid incident date %r for %s-%s", date_text, year, month_num)
        return None


def _extract_incident_description(incidents_cell) -> str:
    full_text_node = incidents_cell.find(
        lambda tag: tag.name in ("span", "div") and tag.get("class")
        and any(kw in " ".join(tag.get("class")).lower() for kw in ("more", "full", "expand"))
        and "less" not in " ".join(tag.get("class")).lower()
    )
    if full_text_node is not None:
        txt = full_text_node.get_text(" ", strip=True)
        if txt:
            return re.sub(r"\s+", " ", txt).strip()
    raw_text = re.sub(r"\s+", " ", incidents_cell.get_text(" ", strip=True)).strip()
    read_more_idx = raw_text.lower().find("read more")
    if read_more_idx == -1:
        return raw_text
    after_more    = re.sub(r"^read more\.*\s*", "", raw_text[read_more_idx:], flags=re.IGNORECASE)
    read_less_idx = after_more.lower().find("read less")
    full_segment  = (after_more[:read_less_idx] if read_less_idx != -1 else after_more).strip()
    return full_segment if full_segment else raw_text


def scrape_incidents(country: str, year: int, month: int) -> list:
    country_slug = get_satp_url_slug(country)
    month_abbr   = MONTH_ABBREVIATIONS.get(month)
    if month_abbr is None:
        log.warning("Invalid month %r, expected 1-12", month)
        return []
    url = INCIDENTS_URL_TMPL.format(country=country_slug, month_abbr=month_abbr, year=year)
    log.info("Fetching incidents: %s", url)
    soup = fetch(url)
    if soup is None:
        return []
    incidents_table = None
    for table in soup.find_all("table"):
        header_text = table.get_text(" ", strip=True).lower()
        if "date" in header_text and "incident" in header_text:
            incidents_table = table
            break
    if incidents_table is None:
        log.warning("No incidents table found: %s", url)
        return []
    rows = []
    for tr in _own_rows(incidents_table):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 2:
            continue
        incident_date = parse_incident_date(cells[0].get_text(" ", strip=True), year, month)
        if incident_date is None:
            continue
        description = _extract_incident_description(cells[1])
        
        if not description:
            continue
        country_display = COUNTRY_DISPLAY_NAMES.get(
            country,
            country.replace("-", " ").title()
        )
        description_hash = hashlib.sha256(
            description.encode("utf-8")
        ).hexdigest()
        rows.append({
            "incident_date": incident_date, "country": country_display,
            "description":   description,   "source_url": url,
            "description_hash": description_hash,
            "scraped_at":    datetime.now(timezone.utc),
        })
    if not rows:
        log.warning("No structured incident rows parsed for %s", url)
    return rows


def ingest_incidents_range(country: str, start_year: int, end_year: int,
                            start_month: int = 1, end_month: int = 12):
    for year in range(start_year, end_year + 1):
        month_from = start_month if year == start_year else 1
        month_to   = end_month   if year == end_year   else 12
        for month in range(month_from, month_to + 1):
            rows = scrape_incidents(country, year, month)
            if rows:
                upsert_incidents(rows)
                log.info("Saved %d incident row(s) for %s-%02d", len(rows), year, month)
            time.sleep(REQUEST_DELAY_SECONDS)


def ingest_all_incidents():
    end_year = datetime.now(timezone.utc).year
    total = len(SATP_COUNTRIES)
    log.info("Starting full incidents scrape: %d countries × %d years",
             total, end_year - INCIDENTS_START_YEAR + 1)
    for idx, country in enumerate(SATP_COUNTRIES, start=1):
        log.info("[%d/%d] %s (%d–%d)", idx, total, country, INCIDENTS_START_YEAR, end_year)
        ingest_incidents_range(country, INCIDENTS_START_YEAR, end_year)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_args():
    p = argparse.ArgumentParser(description="SATP data ingestion pipeline")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("create-tables", help="Create DB tables if not present")

    p_assess = sub.add_parser("assessment", help="Ingest terrorism-assessment pages")
    p_assess.add_argument("--country", required=True)
    p_assess.add_argument("--year",       type=int)
    p_assess.add_argument("--start-year", type=int)
    p_assess.add_argument("--end-year",   type=int)

    p_upd = sub.add_parser("updates", help="Ingest terrorism-update pages")
    p_upd.add_argument("--date")
    p_upd.add_argument("--start-date")
    p_upd.add_argument("--end-date")

    sub.add_parser("militant-groups", help="Ingest militant groups").add_argument(
        "--country", required=True
    )

    p_doc = sub.add_parser(
        "documents",
        help="Ingest SATP documents (papers, reports, etc.)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="""
Ingest SATP documents from a country's documents listing page.

Each detail page is scraped for:
  pdf_url      — downloadable PDF link (when present)
  text_content — inline article text (when present, e.g. Acts & Ordinances)

Both fields are stored; either or both may be populated.

Examples
--------
  %(prog)s --country afghanistan
  %(prog)s --all
""",
    )
    p_doc.add_argument("--country", default=None)
    p_doc.add_argument("--all", action="store_true",
                        help="Scrape every country in SATP_COUNTRIES")

    p_ss = sub.add_parser("second-sight", help="Ingest SATP Second Sight articles",
                           formatter_class=argparse.RawDescriptionHelpFormatter)
    p_ss.add_argument("--volume",       type=int, default=None)
    p_ss.add_argument("--number",       type=int, default=None)
    p_ss.add_argument("--start-number", type=int, default=None)
    p_ss.add_argument("--end-number",   type=int, default=None)
    p_ss.add_argument("--limit",        type=int, default=None)
    p_ss.add_argument("--volume-filter", default=None)

    p_inc = sub.add_parser("incidents", help="Ingest SATP incident timelines",
                            formatter_class=argparse.RawDescriptionHelpFormatter)
    p_inc.add_argument("--country",     default=None)
    p_inc.add_argument("--year",        type=int)
    p_inc.add_argument("--month",       type=int, metavar="1-12")
    p_inc.add_argument("--start-year",  type=int)
    p_inc.add_argument("--end-year",    type=int)
    p_inc.add_argument("--start-month", type=int, metavar="1-12")
    p_inc.add_argument("--end-month",   type=int, metavar="1-12")

    return p.parse_args()


def _validate_month(value: Optional[int], name: str) -> bool:
    if value is not None and not (1 <= value <= 12):
        print(f"error: {name} must be between 1 and 12, got {value}", file=sys.stderr)
        return False
    return True


def main():
    args = parse_args()

    if args.command == "create-tables":
        create_tables()

    elif args.command == "assessment":
        if args.year:
            row = scrape_assessment(args.country, args.year)
            if row:
                upsert_assessment(row)
        elif args.start_year and args.end_year:
            ingest_assessment_range(args.country, args.start_year, args.end_year)
        else:
            print("error: provide --year or --start-year/--end-year", file=sys.stderr)
            sys.exit(1)

    elif args.command == "updates":
        if args.date:
            d    = datetime.strptime(args.date, "%Y-%m-%d").date()
            rows = scrape_terrorism_update(d)
            if rows:
                upsert_terrorism_updates(rows)
        elif args.start_date:
            start_d = datetime.strptime(args.start_date, "%Y-%m-%d").date()
            end_d   = (
                datetime.strptime(args.end_date, "%Y-%m-%d").date()
                if args.end_date else date.today()
            )
            ingest_updates_range(start_d, end_d)
        else:
            print("error: provide --date or --start-date [--end-date]", file=sys.stderr)
            sys.exit(1)

    elif args.command == "militant-groups":
        scrape_militant_groups(args.country)

    elif args.command == "documents":
        if args.all:
            ingest_all_documents()
        elif args.country:
            ingest_documents(args.country)
        else:
            print("error: provide --country or --all", file=sys.stderr)
            sys.exit(1)

    elif args.command == "second-sight":
        ingest_second_sight(
            volume=args.volume, number=args.number,
            start_number=args.start_number, end_number=args.end_number,
            limit=args.limit, volume_filter=args.volume_filter,
        )

    elif args.command == "incidents":
        if not any([
            args.country, args.year, args.month,
            args.start_year, args.end_year, args.start_month, args.end_month,
        ]):
            ingest_all_incidents()
            return

        if not args.country:
            print("error: --country is required unless running a full scrape", file=sys.stderr)
            sys.exit(1)

        month_args = [(args.month, "--month"), (args.start_month, "--start-month"),
                      (args.end_month, "--end-month")]
        if not all(_validate_month(v, n) for v, n in month_args):
            sys.exit(1)

        if args.month and not args.year:
            print("error: --month requires --year", file=sys.stderr); sys.exit(1)
        if args.end_year and not args.start_year:
            print("error: --end-year requires --start-year", file=sys.stderr); sys.exit(1)
        if (args.start_month or args.end_month) and not (args.year or args.start_year):
            print("error: --start-month/--end-month require --year or --start-year",
                  file=sys.stderr); sys.exit(1)

        if args.year and args.month:
            rows = scrape_incidents(args.country, args.year, args.month)
            if rows:
                upsert_incidents(rows)
        elif args.year:
            ingest_incidents_range(
                args.country, args.year, args.year,
                args.start_month or 1, args.end_month or 12,
            )
        elif args.start_year:
            ingest_incidents_range(
                args.country, args.start_year, args.end_year or args.start_year,
                args.start_month or 1, args.end_month or 12,
            )
        else:
            print("error: provide --year [--month] or --start-year [--end-year]",
                  file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    main()


