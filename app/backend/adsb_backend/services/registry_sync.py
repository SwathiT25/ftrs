#!/usr/bin/env python3
"""
backend/services/registry_sync.py
=====================================================
Aircraft Registry Ingestion & Sync Engine.
Fetches FAA, ADSB.lol (tar1090-db), and OpenSky aircraft datasets,
merges metadata (FAA > OpenSky > ADSB.lol priority), and updates
`flight_tracking_adsb.classification_master_aircraft_registry`.

Logs all execution metadata to `flight_tracking_adsb.registry_sync_log`.
"""

import asyncio
import gzip
import io
import logging
import os
import sys
import time
import zipfile
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any

import numpy as np
import pandas as pd
import requests
import asyncpg

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("registry_sync")

# =====================================================
# CONFIG & SOURCE URLS
# =====================================================
FAA_URL      = "https://registry.faa.gov/database/ReleasableAircraft.zip"
TAR1090_URL  = "https://github.com/wiedehopf/tar1090-db/raw/refs/heads/csv/aircraft.csv.gz"
OPENSKY_URL  = "https://opensky-network.org/datasets/metadata/aircraftDatabase.csv"

REQUEST_TIMEOUT = 120
# No credential default. This previously inlined the live fortress_ntxx_db
# password, which put a working production secret in source (and would have put
# it in git history on the first push). Configuration comes from backend/.env --
# ADSB_DATABASE_URL / DATABASE_URL, or the FORTRESS_PG_* split fields that
# main_v3.py's _resolve_database_url() assembles.
DATABASE_URL = os.getenv("ADSB_DATABASE_URL") or os.getenv("DATABASE_URL") or ""
UPDATE_EXISTING_DEFAULT = os.getenv("REGISTRY_UPDATE_EXISTING", "false").lower() in ("true", "1", "yes")

# Target DB Table
REGISTRY_TABLE = "flight_tracking_adsb.classification_master_aircraft_registry"
LOG_TABLE = "flight_tracking_adsb.registry_sync_log"

DB_COLUMNS = [
    "icao24", "registration", "manufacturer", "model", "typecode",
    "serial_number", "owner", "operator", "icao_aircraft_type",
    "category", "year_built", "country", "source"
]

CREATE_LOG_TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS {LOG_TABLE} (
    id SERIAL PRIMARY KEY,
    timestamp TIMESTAMPTZ DEFAULT NOW(),
    trigger_type TEXT DEFAULT 'schedule',
    sources TEXT NOT NULL,
    rows_fetched INT DEFAULT 0,
    rows_merged INT DEFAULT 0,
    newly_inserted INT DEFAULT 0,
    rows_updated INT DEFAULT 0,
    rows_skipped INT DEFAULT 0,
    status TEXT DEFAULT 'SUCCESS',
    execution_time_sec DOUBLE PRECISION DEFAULT 0.0,
    error_message TEXT
);
"""

# =====================================================
# HELPERS
# =====================================================

def clean_text(x):
    if pd.isna(x):
        return None
    x = str(x).strip()
    return x if x not in ("", "nan", "None", "<NA>") else None


def choose_value(*values):
    for v in values:
        if pd.notna(v):
            v = str(v).strip()
            if v not in ("", "nan", "None", "<NA>"):
                return v
    return None


def safe_get_col(df, col):
    if col in df.columns:
        return df[col]
    return pd.Series(index=df.index, dtype="object")


def http_get(url: str) -> bytes:
    log.info(f"Downloading {url} ...")
    r = requests.get(url, timeout=REQUEST_TIMEOUT)
    r.raise_for_status()
    return r.content


# =====================================================
# FETCHERS
# =====================================================

def fetch_faa() -> pd.DataFrame:
    try:
        raw = http_get(FAA_URL)
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            with zf.open("MASTER.txt") as f:
                faa = pd.read_csv(f, sep=",", low_memory=False, dtype=str, encoding="latin-1")

        faa.columns = [c.strip() for c in faa.columns]
        faa["icao24"] = faa["MODE S CODE HEX"].astype(str).str.strip().str.upper().replace("NAN", np.nan)
        faa = faa.dropna(subset=["icao24"])
        faa = faa[faa["icao24"] != ""]

        FAA_WANT = {
            "N-NUMBER":      "faa_registration",
            "NAME":          "faa_owner",
            "SERIAL NUMBER": "faa_serial",
            "YEAR MFR":      "faa_year_built",
            "COUNTRY":       "faa_country",
            "TYPE AIRCRAFT": "faa_type_aircraft",
            "MFR MDL CODE":  "faa_mfr_mdl_code",
        }
        keep = ["icao24"] + [c for c in FAA_WANT if c in faa.columns]
        faa = faa[keep].rename(columns=FAA_WANT)
        log.info(f"✓ FAA fetched: {len(faa):,} records")
        return faa
    except Exception as e:
        log.error(f"✕ FAA fetch failed: {e}")
        return pd.DataFrame(columns=["icao24"])


def fetch_tar1090() -> pd.DataFrame:
    try:
        raw = http_get(TAR1090_URL)
        decompressed = gzip.decompress(raw)

        ADSB_COLS = ["icao24", "adsb_registration", "adsb_typecode", "adsb_category", "adsb_model"]
        adsb = pd.read_csv(
            io.BytesIO(decompressed),
            sep=";",
            header=None,
            usecols=[0, 1, 2, 3, 4],
            names=ADSB_COLS,
            dtype=str,
            low_memory=False,
            on_bad_lines="warn",
        )

        adsb["icao24"] = adsb["icao24"].astype(str).str.strip().str.upper().replace("NAN", np.nan)
        adsb = adsb.dropna(subset=["icao24"])
        adsb = adsb[adsb["icao24"] != ""]

        for col in adsb.columns:
            adsb[col] = adsb[col].astype(str).str.strip()

        log.info(f"✓ ADSB.lol/tar1090-db fetched: {len(adsb):,} records")
        return adsb
    except Exception as e:
        log.error(f"✕ ADSB.lol fetch failed: {e}")
        return pd.DataFrame(columns=["icao24"])


def fetch_opensky() -> Optional[pd.DataFrame]:
    try:
        raw = http_get(OPENSKY_URL)
        opensky = pd.read_csv(io.BytesIO(raw), dtype=str, low_memory=False)
        opensky.columns = [c.strip() for c in opensky.columns]

        opensky["icao24"] = opensky["icao24"].astype(str).str.strip().str.upper().replace("NAN", np.nan)
        opensky = opensky.dropna(subset=["icao24"])
        opensky = opensky[opensky["icao24"] != ""]

        OS_RENAME = {
            "registration":        "os_registration",
            "manufacturername":    "os_manufacturer",
            "model":               "os_model",
            "typecode":            "os_typecode",
            "serialnumber":        "os_serial",
            "owner":               "os_owner",
            "operator":            "os_operator",
            "icaoaircrafttype":    "os_icao_aircraft_type",
            "built":               "os_year_built",
            "categoryDescription": "os_category",
        }
        opensky = opensky.rename(columns={k: v for k, v in OS_RENAME.items() if k in opensky.columns})
        log.info(f"✓ OpenSky fetched: {len(opensky):,} records")
        return opensky
    except Exception as e:
        log.warning(f"⚠ OpenSky fetch skipped / failed ({e})")
        return None


# =====================================================
# MERGE LOGIC (FAA > OpenSky > ADSB.lol)
# =====================================================

def merge_sources(faa: pd.DataFrame, adsb: pd.DataFrame, opensky: Optional[pd.DataFrame]) -> pd.DataFrame:
    master = faa.merge(adsb, on="icao24", how="outer")
    if opensky is not None and not opensky.empty:
        master = master.merge(opensky, on="icao24", how="outer")

    reg = pd.DataFrame()
    reg["icao24"] = master["icao24"]

    reg["registration"] = master.apply(
        lambda r: choose_value(r.get("faa_registration"), r.get("os_registration"), r.get("adsb_registration")),
        axis=1,
    )
    reg["manufacturer"] = master.apply(lambda r: choose_value(r.get("os_manufacturer")), axis=1)
    reg["model"] = master.apply(lambda r: choose_value(r.get("os_model"), r.get("adsb_model")), axis=1)
    reg["typecode"] = master.apply(lambda r: choose_value(r.get("os_typecode"), r.get("adsb_typecode")), axis=1)
    reg["serial_number"] = master.apply(lambda r: choose_value(r.get("faa_serial"), r.get("os_serial")), axis=1)
    reg["owner"] = master.apply(lambda r: choose_value(r.get("faa_owner"), r.get("os_owner")), axis=1)
    reg["operator"] = safe_get_col(master, "os_operator").apply(clean_text)
    reg["icao_aircraft_type"] = safe_get_col(master, "os_icao_aircraft_type").apply(clean_text)
    reg["category"] = master.apply(lambda r: choose_value(r.get("os_category"), r.get("adsb_category")), axis=1)
    reg["year_built"] = master.apply(lambda r: choose_value(r.get("faa_year_built"), r.get("os_year_built")), axis=1)
    reg["country"] = safe_get_col(master, "faa_country").apply(clean_text)

    reg["source"] = master.apply(
        lambda r: "+".join(filter(None, [
            "FAA" if pd.notna(r.get("faa_registration")) else None,
            "OpenSky" if pd.notna(r.get("os_registration")) else None,
            "ADSB" if pd.notna(r.get("adsb_registration")) else None,
        ])) or "system",
        axis=1,
    )

    for col in reg.columns:
        reg[col] = reg[col].apply(clean_text)

    reg = reg.dropna(subset=["icao24"])
    # Only real 24-bit ICAO addresses, upper-case (the ingestor and the API key on upper-case; lower-case rows
    # here used to create a second row per aircraft).
    reg["icao24"] = reg["icao24"].astype(str).str.strip().str.upper()
    reg = reg[reg["icao24"].str.fullmatch(r"[0-9A-F]{6}")]
    reg = reg.drop_duplicates(subset=["icao24"], keep="first")
    return reg


# =====================================================
# ASYNC DB INGESTION VIA ASYNCPG
# =====================================================

async def run_registry_sync(
    sources: List[str] = ["faa", "adsb"],
    update_existing: Optional[bool] = None,
    trigger_type: str = "schedule"
) -> Dict[str, Any]:
    """
    Executes end-to-end sync workflow:
    1. Fetches requested sources
    2. Merges with FAA > OpenSky > ADSB priority
    3. Ingests into `flight_tracking_adsb.classification_master_aircraft_registry`
    4. Records sync run in `flight_tracking_adsb.registry_sync_log`
    """
    start_time = time.time()
    if update_existing is None:
        update_existing = UPDATE_EXISTING_DEFAULT

    wanted = {s.strip().lower() for s in sources}
    source_str = ",".join(sorted(list(wanted)))

    log.info(f"Starting Registry Sync [Trigger={trigger_type}, Sources={source_str}, UpdateExisting={update_existing}]")

    faa = fetch_faa() if "faa" in wanted else pd.DataFrame(columns=["icao24"])
    adsb = fetch_tar1090() if "adsb" in wanted else pd.DataFrame(columns=["icao24"])
    opensky = fetch_opensky() if "opensky" in wanted else None

    rows_fetched = len(faa) + len(adsb) + (len(opensky) if opensky is not None else 0)

    if faa.empty and adsb.empty and (opensky is None or opensky.empty):
        err_msg = "No data fetched from requested sources."
        log.error(err_msg)
        await log_sync_result(trigger_type, source_str, 0, 0, 0, 0, 0, "FAILED", time.time() - start_time, err_msg)
        return {"status": "FAILED", "error": err_msg}

    merged_df = merge_sources(faa, adsb, opensky)
    rows_merged = len(merged_df)
    log.info(f"Merged registry: {rows_merged:,} unique icao24 records")

    # Perform DB batch insert/upsert
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Ensure log table exists
        await conn.execute(CREATE_LOG_TABLE_SQL)

        newly_inserted = 0
        rows_updated = 0
        rows_skipped = 0

        # Convert DataFrame to sorted tuples matching DB_COLUMNS; chunk in small transactions with deadlock retry
        # so live ingest_shakti category upserts on the same PK index never deadlock with a huge single-tx lock.
        records = sorted(merged_df[DB_COLUMNS].itertuples(index=False, name=None), key=lambda r: r[0])
        cols_sql = ", ".join(DB_COLUMNS)
        if not update_existing:
            conflict_sql = "ON CONFLICT (icao24) DO NOTHING;"
        else:
            set_clause = ",\n                    ".join(
                f"{col} = EXCLUDED.{col}" for col in DB_COLUMNS if col != "icao24"
            )
            conflict_sql = f"ON CONFLICT (icao24) DO UPDATE SET\n                    {set_clause};"

        pre_count = await conn.fetchval(f"SELECT COUNT(*) FROM {REGISTRY_TABLE}")
        batch_size = 10000

        for offset in range(0, len(records), batch_size):
            chunk = records[offset : offset + batch_size]
            for attempt in range(1, 5):
                try:
                    async with conn.transaction():
                        # Select only DB_COLUMNS so shadow envelope columns (e.g. _ingest_seq identity) are generated on final INSERT.
                        await conn.execute(
                            f"CREATE TEMP TABLE temp_sync_reg ON COMMIT DROP AS SELECT {cols_sql} FROM {REGISTRY_TABLE} WHERE false;"
                        )
                        await conn.copy_records_to_table(
                            "temp_sync_reg",
                            records=chunk,
                            columns=DB_COLUMNS,
                        )
                        await conn.execute(f"""
                            INSERT INTO {REGISTRY_TABLE} ({cols_sql})
                            SELECT {cols_sql}
                            FROM temp_sync_reg
                            {conflict_sql}
                        """)
                    break
                except asyncpg.DeadlockDetectedError:
                    if attempt == 4:
                        raise
                    log.warning(f"Registry batch {offset // batch_size + 1} hit deadlock (attempt {attempt}/4), retrying...")
                    await asyncio.sleep(0.25 * attempt)

        post_count = await conn.fetchval(f"SELECT COUNT(*) FROM {REGISTRY_TABLE}")
        newly_inserted = max(0, post_count - pre_count)
        if not update_existing:
            rows_skipped = max(0, rows_merged - newly_inserted)
        else:
            rows_updated = max(0, rows_merged - newly_inserted)

        exec_time = time.time() - start_time
        log.info(f"✓ Ingest Finished in {exec_time:.2f}s | Inserted: {newly_inserted:,} | Updated: {rows_updated:,} | Skipped: {rows_skipped:,}")

        await conn.execute(f"""
            INSERT INTO {LOG_TABLE} (trigger_type, sources, rows_fetched, rows_merged, newly_inserted, rows_updated, rows_skipped, status, execution_time_sec)
            VALUES ($1, $2, $3, $4, $5, $6, $7, 'SUCCESS', $8)
        """, trigger_type, source_str, rows_fetched, rows_merged, newly_inserted, rows_updated, rows_skipped, exec_time)

        return {
            "status": "SUCCESS",
            "sources": sources,
            "rows_fetched": rows_fetched,
            "rows_merged": rows_merged,
            "newly_inserted": newly_inserted,
            "rows_updated": rows_updated,
            "rows_skipped": rows_skipped,
            "execution_time_sec": round(exec_time, 2)
        }

    except Exception as e:
        exec_time = time.time() - start_time
        err_msg = str(e)
        log.error(f"✕ Registry Ingestion Error: {err_msg}")
        try:
            await conn.execute(f"""
                INSERT INTO {LOG_TABLE} (trigger_type, sources, rows_fetched, rows_merged, status, execution_time_sec, error_message)
                VALUES ($1, $2, $3, $4, 'FAILED', $5, $6)
            """, trigger_type, source_str, rows_fetched, rows_merged, exec_time, err_msg)
        except Exception:
            pass
        return {"status": "FAILED", "error": err_msg}
    finally:
        await conn.close()


async def log_sync_result(trigger_type, sources, fetched, merged, inserted, updated, skipped, status, duration, error=None):
    try:
        conn = await asyncpg.connect(DATABASE_URL)
        await conn.execute(CREATE_LOG_TABLE_SQL)
        await conn.execute(f"""
            INSERT INTO {LOG_TABLE} (trigger_type, sources, rows_fetched, rows_merged, newly_inserted, rows_updated, rows_skipped, status, execution_time_sec, error_message)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
        """, trigger_type, sources, fetched, merged, inserted, updated, skipped, status, duration, error)
        await conn.close()
    except Exception as e:
        log.error(f"Failed to log sync result: {e}")


if __name__ == "__main__":
    import argparse
    import asyncio

    ap = argparse.ArgumentParser(description="Sync master aircraft registry metadata")
    ap.add_argument("--sources", default="faa,adsb", help="Comma-separated sources: faa,adsb,opensky")
    ap.add_argument("--update-existing", action="store_true", default=None)
    cli_args = ap.parse_args()
    srcs = [s.strip().lower() for s in cli_args.sources.split(",") if s.strip()] or ["faa", "adsb"]
    asyncio.run(run_registry_sync(sources=srcs, update_existing=cli_args.update_existing, trigger_type="cli"))
