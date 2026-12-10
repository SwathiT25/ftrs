"""
gdelt_ingest_daily.py
======================
Downloads and loads GDELT v2 Events/Mentions/GKG files for one IST calendar
day into raw.gdelt_events / raw.gdelt_mentions / raw.gdelt_gkg.

GDELT publishes 96 fifteen-minute-interval files per day, timestamped in UTC:
  https://data.gdeltproject.org/gdeltv2/{TS}.export.CSV.zip    (61 tab-sep cols)
  https://data.gdeltproject.org/gdeltv2/{TS}.mentions.CSV.zip  (16 tab-sep cols)
  https://data.gdeltproject.org/gdeltv2/{TS}.gkg.csv.zip       (27 tab-sep cols)

"Previous day" is an IST calendar day (00:00:00-23:59:59 IST), which is
converted to its UTC datetime range to select the correct 96 UTC-timestamped
files -- this is NOT the same as the UTC calendar day of the same name,
since IST is UTC+5:30.

Idempotent:
  - Already-downloaded filenames are tracked in raw.gdelt_processed_files
    (PRIMARY KEY on filename) and skipped on rerun.
  - gdelt_events / gdelt_gkg loads go through a per-file staging table with
    ON CONFLICT DO NOTHING on their natural primary key (globaleventid /
    gkgrecordid), so a partial rerun never double-inserts.
  - gdelt_mentions is loaded and marked in gdelt_processed_files in the same
    database transaction. If the process crashes, PostgreSQL rolls back both
    operations, so a retry cannot append a second copy of the file.

Usage:
  python gdelt_ingest_daily.py                    # yesterday, IST calendar day
  python gdelt_ingest_daily.py --date 2026-08-06   # explicit IST calendar day
  python gdelt_ingest_daily.py --date 2026-08-06 --workers 8
"""

import argparse
import io
import os
import sys
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import psycopg

from db_retry import is_transient_db_error, retry_settings, wait_before_retry
import requests
from time_utils import iso_ist, now_ist

DB = dict(
    host=os.environ.get("PGHOST", "10.10.180.241"),
    port=int(os.environ.get("PGPORT", "13355")),
    dbname=os.environ.get("PGDATABASE", "shaktidb_news"),
    user=os.environ.get("PGUSER", "REDACTED"),
    password=os.environ.get("PGPASSWORD"),
)

GDELT_BASE = "http://data.gdeltproject.org/gdeltv2"
IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc

DOWNLOAD_TIMEOUT = int(os.environ.get("GDELT_DOWNLOAD_TIMEOUT", "30"))
DOWNLOAD_RETRIES = int(os.environ.get("GDELT_DOWNLOAD_RETRIES", "3"))
# Downloads are network-bound. Loading remains transactionally serialized per
# file type, so raising this only increases overlap of remote downloads.
DEFAULT_WORKERS = int(os.environ.get("GDELT_DOWNLOAD_WORKERS", "16"))
DB_RETRY_ATTEMPTS, DB_RETRY_DELAY_SECONDS, DB_RETRY_MAX_DELAY_SECONDS = retry_settings("GDELT")

_download_local = threading.local()

EVENTS_COLUMNS = [
    "globaleventid", "day", "monthyear", "year", "fractiondate",
    "actor1code", "actor1name", "actor1countrycode", "actor1knowngroupcode",
    "actor1ethniccode", "actor1religion1code", "actor1religion2code",
    "actor1type1code", "actor1type2code", "actor1type3code",
    "actor2code", "actor2name", "actor2countrycode", "actor2knowngroupcode",
    "actor2ethniccode", "actor2religion1code", "actor2religion2code",
    "actor2type1code", "actor2type2code", "actor2type3code",
    "isrootevent", "eventcode", "eventbasecode", "eventrootcode", "quadclass",
    "goldsteinscale", "nummentions", "numsources", "numarticles", "avgtone",
    "actor1geo_type", "actor1geo_fullname", "actor1geo_countrycode",
    "actor1geo_adm1code", "actor1geo_adm2code", "actor1geo_lat", "actor1geo_long",
    "actor1geo_featureid",
    "actor2geo_type", "actor2geo_fullname", "actor2geo_countrycode",
    "actor2geo_adm1code", "actor2geo_adm2code", "actor2geo_lat", "actor2geo_long",
    "actor2geo_featureid",
    "actiongeo_type", "actiongeo_fullname", "actiongeo_countrycode",
    "actiongeo_adm1code", "actiongeo_adm2code", "actiongeo_lat", "actiongeo_long",
    "actiongeo_featureid",
    "dateadded", "sourceurl",
]

MENTIONS_COLUMNS = [
    "globaleventid", "eventtimedate", "mentiontimedate", "mentiontype",
    "mentionsourcename", "mentionidentifier", "sentenceid",
    "actor1charoffset", "actor2charoffset", "actioncharoffset", "inrawtext",
    "confidence", "mentiondoclen", "mentiondoctone",
    "mentiondoctranslationinfo", "extras",
]

GKG_COLUMNS = [
    "gkgrecordid", "v2_1date", "v2sourcecollectionidentifier",
    "v2sourcecommonname", "v2documentidentifier", "v1counts", "v2_1counts",
    "v1themes", "v2enhancedthemes", "v1locations", "v2enhancedlocations",
    "v1persons", "v2enhancedpersons", "v1organizations",
    "v2enhancedorganizations", "v1_5tone", "v2_1enhanceddates", "v2gcam",
    "v2_1sharingimage", "v2_1relatedimages", "v2_1socialimageembeds",
    "v2_1socialvideoembeds", "v2_1quotations", "v2_1allnames", "v2_1amounts",
    "v2_1translationinfo", "v2extrasxml",
]

FILE_SPECS = {
    "export": ("export.CSV.zip", EVENTS_COLUMNS, "gdelt_events", "globaleventid"),
    "mentions": ("mentions.CSV.zip", MENTIONS_COLUMNS, "gdelt_mentions", None),
    "gkg": ("gkg.csv.zip", GKG_COLUMNS, "gdelt_gkg", "gkgrecordid"),
}


def log(msg):
    print(f"[{iso_ist()}] {msg}", flush=True)


def ist_day_utc_range(ist_date):
    """Return (start_utc, end_utc) datetimes spanning one IST calendar day."""
    start_ist = datetime(ist_date.year, ist_date.month, ist_date.day, 0, 0, 0, tzinfo=IST)
    end_ist = start_ist + timedelta(days=1)
    return start_ist.astimezone(UTC), end_ist.astimezone(UTC)


def ist_window_utc_range(ist_date, start_time, end_time):
    """Return a half-open UTC range for an IST time window.

    An end time earlier than the start time belongs to the following IST
    calendar day, which is required for windows such as 23:00-00:00.
    """
    start_ist = datetime.combine(ist_date, start_time, tzinfo=IST)
    end_date = ist_date + timedelta(days=1) if end_time < start_time else ist_date
    end_ist = datetime.combine(end_date, end_time, tzinfo=IST)
    if end_ist <= start_ist:
        raise ValueError("end time must be after start time")
    return start_ist.astimezone(UTC), end_ist.astimezone(UTC)


def fifteen_min_timestamps(start_utc, end_utc):
    ts = []
    t = start_utc
    while t < end_utc:
        ts.append(t.strftime("%Y%m%d%H%M%S"))
        t += timedelta(minutes=15)
    return ts


def download(ftype, timestamp):
    suffix = FILE_SPECS[ftype][0]
    filename = f"{timestamp}.{suffix}"
    url = f"{GDELT_BASE}/{filename}"
    last_exc = None
    session = getattr(_download_local, "session", None)
    if session is None:
        session = requests.Session()
        session.headers.update({"User-Agent": "gdelt-daily-ingest/1.0"})
        _download_local.session = session
    for attempt in range(1, DOWNLOAD_RETRIES + 1):
        try:
            # Reuse each worker's keep-alive connection across files.
            resp = session.get(url, timeout=DOWNLOAD_TIMEOUT)
            if resp.status_code == 404:
                return filename, None, "not_published"
            resp.raise_for_status()
            return filename, resp.content, None
        except requests.exceptions.RequestException as exc:
            last_exc = exc
    return filename, None, f"download_failed: {last_exc}"


def iter_rows(zip_bytes, expected_cols):
    """Yield decoded GDELT rows without materializing a whole file in RAM."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        inner_name = zf.namelist()[0]
        with zf.open(inner_name) as raw_file:
            for raw_line in raw_file:
                line = raw_line.rstrip(b"\r\n").decode("utf-8", errors="replace")
                if not line:
                    continue
                fields = line.split("\t")
                n = len(fields)
                if n < expected_cols:
                    fields = fields + [None] * (expected_cols - n)
                elif n > expected_cols:
                    fields = fields[: expected_cols - 1] + ["\t".join(fields[expected_cols - 1:])]
                yield [None if f == "" else f for f in fields]


def load_events_or_gkg(conn, table, pk_col, columns, rows, filename, run_ts):
    cur = conn.cursor()
    stage = f"_stage_{table}"
    cur.execute(f"CREATE TEMP TABLE IF NOT EXISTS {stage} "
                f"({', '.join(c + ' TEXT' for c in columns)}, source_file TEXT, ingested_at TIMESTAMPTZ)")
    cur.execute(f"TRUNCATE {stage}")
    all_columns = columns + ["source_file", "ingested_at"]
    streamed_rows = 0
    with cur.copy(f"COPY {stage} ({', '.join(all_columns)}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(tuple(row) + (filename, run_ts))
            streamed_rows += 1
    if streamed_rows == 0:
        conn.commit()
        return 0
    cur.execute(
        f"INSERT INTO raw.{table} ({', '.join(all_columns)}) "
        f"SELECT {', '.join(all_columns)} FROM {stage} "
        f"ON CONFLICT ({pk_col}) DO NOTHING"
    )
    inserted = cur.rowcount
    conn.commit()
    return inserted


def load_mentions(conn, columns, rows, filename, run_ts):
    cur = conn.cursor()
    all_columns = columns + ["source_file", "ingested_at"]
    streamed_rows = 0
    with cur.copy(f"COPY raw.gdelt_mentions ({', '.join(all_columns)}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(tuple(row) + (filename, run_ts))
            streamed_rows += 1
    # Do not commit here. The caller commits this insert together with the
    # processed-file marker. Keeping these operations in one transaction is
    # what makes a retry after a crash idempotent for Mentions.
    return streamed_rows


def already_processed(conn, filename):
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM raw.gdelt_processed_files WHERE filename = %s", (filename,))
    return cur.fetchone() is not None


def mark_processed(conn, filename, ftype, rows_inserted):
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO raw.gdelt_processed_files (filename, ftype, rows_inserted, processed_at) "
        "VALUES (%s, %s, %s, now()) ON CONFLICT (filename) DO NOTHING",
        (filename, ftype, rows_inserted),
    )
    conn.commit()


def upsert_ingest_log(conn, target_date, ftype, status, rows_inserted):
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO raw.gdelt_ingest_log (target_date, ftype, status, rows_inserted, finished_at)
        VALUES (%s, %s, %s, %s, now())
        ON CONFLICT (target_date, ftype) DO UPDATE SET
            status = EXCLUDED.status,
            rows_inserted = raw.gdelt_ingest_log.rows_inserted + EXCLUDED.rows_inserted,
            finished_at = now()
        """,
        (target_date, ftype, status, rows_inserted),
    )
    conn.commit()


def run(target_date, workers, start_time=None, end_time=None):
    if (start_time is None) != (end_time is None):
        raise ValueError("start_time and end_time must be supplied together")
    if start_time is None:
        start_utc, end_utc = ist_day_utc_range(target_date)
        window_label = f"IST day {target_date}"
    else:
        start_utc, end_utc = ist_window_utc_range(target_date, start_time, end_time)
        window_label = f"IST window {target_date} {start_time:%H:%M}-{end_time:%H:%M}"
    timestamps = fifteen_min_timestamps(start_utc, end_utc)
    target_date_str = target_date.strftime("%Y%m%d")

    log(f"Target {window_label} -> IST window [{iso_ist(start_utc)}, {iso_ist(end_utc)}), "
        f"{len(timestamps)} fifteen-minute slots")

    conn = psycopg.connect(**DB, connect_timeout=15)
    # TIMESTAMPTZ stores an instant, while this session setting ensures all
    # SQL-generated timestamps are rendered in the required IST representation.
    with conn.cursor() as cur:
        cur.execute("SET TIME ZONE 'Asia/Kolkata'")
    conn.commit()
    totals = {"export": 0, "mentions": 0, "gkg": 0}
    skipped = {"export": 0, "mentions": 0, "gkg": 0}
    not_published = {"export": 0, "mentions": 0, "gkg": 0}
    failed = []

    for ftype, (suffix, columns, table, pk_col) in FILE_SPECS.items():
        pending_ts = []
        for ts in timestamps:
            filename = f"{ts}.{suffix}"
            if already_processed(conn, filename):
                skipped[ftype] += 1
            else:
                pending_ts.append(ts)

        log(f"[{ftype}] {len(pending_ts)} files to download "
            f"({skipped[ftype]} already processed)")

        with ThreadPoolExecutor(max_workers=workers) as executor:
            for filename, content, error in executor.map(lambda t: download(ftype, t), pending_ts):
                if error == "not_published":
                    # A 404 can mean GDELT has not published the slot yet.
                    # Keep it out of gdelt_processed_files and fail the window
                    # so the durable hourly checkpoint retries it later.
                    not_published[ftype] += 1
                    failed.append((filename, error))
                    log(f"[{ftype}] {filename}: not yet published, will retry")
                    continue
                if error:
                    failed.append((filename, error))
                    log(f"[{ftype}] {filename}: {error}")
                    continue
                try:
                    # Serialize concurrent workers/runs for this filename and
                    # re-check the marker after the download. The initial scan
                    # above is only an optimization; this check closes the
                    # race where two pipeline processes see the same file as
                    # pending. The advisory lock is transaction-scoped.
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                        (filename,),
                    )
                    if already_processed(conn, filename):
                        conn.commit()
                        skipped[ftype] += 1
                        log(f"[{ftype}] {filename}: processed by another run while downloading, skipping")
                        continue

                    run_ts = now_ist()
                    rows = iter_rows(content, len(columns))
                    if pk_col:
                        inserted = load_events_or_gkg(conn, table, pk_col, columns, rows, filename, run_ts)
                    else:
                        inserted = load_mentions(conn, columns, rows, filename, run_ts)
                    mark_processed(conn, filename, ftype, inserted)
                    totals[ftype] += inserted
                except Exception as exc:
                    if is_transient_db_error(exc):
                        raise
                    conn.rollback()
                    failed.append((filename, f"load_failed: {type(exc).__name__}: {exc}"))
                    log(f"[{ftype}] {filename}: load_failed: {type(exc).__name__}: {exc}")

        status = "done" if not any(f[0].endswith(suffix) for f in failed) else "partial"
        upsert_ingest_log(conn, target_date_str, ftype, status, totals[ftype])

    conn.close()

    log("=" * 60)
    log(f"SUMMARY for IST day {target_date}")
    for ftype in FILE_SPECS:
        log(f"  {ftype}: inserted={totals[ftype]:,}, "
            f"already_processed={skipped[ftype]}, not_published={not_published[ftype]}")
    if failed:
        log(f"  FAILURES: {len(failed)}")
        for filename, err in failed:
            log(f"    {filename}: {err}")
    log("=" * 60)
    return totals, failed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=str, default=None,
                         help="IST calendar date YYYY-MM-DD to ingest (default: yesterday IST)")
    parser.add_argument("--start-time", type=str, default=None,
                         help="Optional IST window start HH:MM (requires --end-time)")
    parser.add_argument("--end-time", type=str, default=None,
                         help="Optional exclusive IST window end HH:MM (requires --start-time)")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                         help="Parallel download workers")
    args = parser.parse_args()

    if not 1 <= args.workers <= 64:
        parser.error("--workers must be between 1 and 64")

    if args.date:
        target_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    else:
        target_date = (datetime.now(IST) - timedelta(days=1)).date()

    if (args.start_time is None) != (args.end_time is None):
        parser.error("--start-time and --end-time must be supplied together")
    start_time = end_time = None
    if args.start_time is not None:
        try:
            start_time = datetime.strptime(args.start_time, "%H:%M").time()
            end_time = datetime.strptime(args.end_time, "%H:%M").time()
        except ValueError as exc:
            parser.error(f"window times must use HH:MM: {exc}")
        if end_time == start_time:
            parser.error("--start-time and --end-time must differ")
        if start_time.minute % 15 or end_time.minute % 15:
            parser.error("window times must align to 15-minute GDELT slots")

    for attempt in range(1, DB_RETRY_ATTEMPTS + 1):
        try:
            totals, failed = run(target_date, args.workers, start_time, end_time)
            sys.exit(1 if failed else 0)
        except psycopg.Error as exc:
            if not is_transient_db_error(exc) or attempt >= DB_RETRY_ATTEMPTS:
                raise
            delay = wait_before_retry(
                attempt, DB_RETRY_DELAY_SECONDS, DB_RETRY_MAX_DELAY_SECONDS
            )
            log(
                f"Transient PostgreSQL failure during GDELT ingest (attempt "
                f"{attempt}/{DB_RETRY_ATTEMPTS}): {type(exc).__name__}; "
                f"reconnecting and resuming in {delay}s"
            )


if __name__ == "__main__":
    main()
