"""Truecaller phone-number collector (offline number analysis).

Reads phone numbers from public.monitor_targets (or config/config.json as fallback),
analyses each one with libphonenumber metadata, and stores one row per unique E.164 number.

24-HOUR RATE LIMIT RULE:
- New numbers: analyzed immediately, saved to truecaller_numbers, marked up to date.
- Existing numbers checked < 24 hours ago: skipped, logged as up to date.
- Existing numbers checked >= 24 hours ago: re-analyzed, record updated, marked up to date.

Usage:
    python src/truecaller_data.py
    python src/truecaller_data.py --numbers +919876543210 +14155552671
    python src/truecaller_data.py --no-db          # file-only dedupe

* Logs:   logs/truecaller_YYYY-MM.log        (one file per month) + platform_log_entries
* Output: output/truecaller_YYYY-MM.jsonl    (new numbers only, monthly)
* Dedup:  unique E.164. Postgres table truecaller_numbers when the DB env
          vars are set, otherwise output/seen_numbers.json.
* Runs:   scraper_runs table (platform "truecaller"), like the other scrapers.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dotenv import load_dotenv  # noqa: E402

from phone_lookup import analyze_number, normalize_e164  # noqa: E402
from truecaller_logger import RunLogger  # noqa: E402

BASE_DIR = Path(__file__).resolve().parents[1]
CONFIG_FILE = BASE_DIR / "config" / "config.json"
OUTPUT_DIR = BASE_DIR / "output"
SEEN_FILE = OUTPUT_DIR / "seen_numbers.json"

ENV_FILES = [BASE_DIR.parent / ".env", BASE_DIR / ".env"]
for _env in ENV_FILES:
    load_dotenv(_env)

TABLE = "truecaller_numbers"

CREATE_SQL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id               BIGSERIAL PRIMARY KEY,
    e164             TEXT        NOT NULL,
    input_number     TEXT,
    country_code     TEXT,
    country_iso      TEXT,
    country_name     TEXT,
    region_geo       TEXT,
    carrier          TEXT,
    line_type        TEXT,
    valid            BOOLEAN,
    possible         BOOLEAN,
    timezones        TEXT,
    category         TEXT,
    source_run_id    UUID,
    collected_time   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_time   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    lookup_count     INTEGER     NOT NULL DEFAULT 1,
    caller_name      TEXT,
    location         TEXT
)
"""

MIGRATIONS = [
    f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS caller_name TEXT",
    f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS location TEXT",
]

TEXT_FIELDS = (
    "input_number", "country_code", "country_iso", "country_name",
    "region_geo", "carrier", "line_type", "timezones", "category",
    "caller_name", "location",
)


# ============================================================
# CONFIG & TARGETS
# ============================================================

def load_config(path: Path = CONFIG_FILE) -> dict:
    if not path.exists():
        return {"DEFAULT_REGION": "IN", "PHONE_NUMBERS": []}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"DEFAULT_REGION": "IN", "PHONE_NUMBERS": []}


def prepare_record(record: dict) -> dict:
    """Make sure every DB parameter exists and has a DB-friendly type."""
    tz = record.get("timezones")
    if isinstance(tz, (list, tuple, set)):
        record["timezones"] = ", ".join(str(t) for t in tz)
    for key in TEXT_FIELDS:
        value = record.get(key)
        record[key] = None if value is None else str(value)
    record.setdefault("valid", None)
    record.setdefault("possible", None)
    record.setdefault("source_run_id", None)
    return record


# ============================================================
# STORES (deduplication & 24-hour tracking)
# ============================================================

class FileStore:
    """Dedupe against output/seen_numbers.json (used when there is no DB)."""

    kind = "file"

    def __init__(self, path: Path = SEEN_FILE):
        self.path = path
        self.seen: dict[str, dict] = {}
        if path.exists():
            try:
                self.seen = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                self.seen = {}

    def get_number(self, e164: str) -> dict | None:
        rec = self.seen.get(e164)
        return dict(rec) if rec else None

    def insert_number(self, record: dict) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        self.seen[record["e164"]] = {
            "collected_time": now,
            "last_seen_time": now,
            "lookup_count": 1,
            "caller_name": record.get("caller_name"),
            "carrier": record.get("carrier"),
            "category": record.get("category"),
        }
        return True

    def update_number_refresh(self, record: dict) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        rec = self.seen.get(record["e164"], {})
        rec["last_seen_time"] = now
        rec["lookup_count"] = rec.get("lookup_count", 1) + 1
        if record.get("caller_name"):
            rec["caller_name"] = record["caller_name"]
        if record.get("carrier"):
            rec["carrier"] = record["carrier"]
        self.seen[record["e164"]] = rec
        return True

    def commit(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.seen, indent=2), encoding="utf-8")

    def close(self) -> None:
        pass


class PostgresStore:
    kind = "postgres"

    def __init__(self, engine):
        from sqlalchemy import text
        self._text = text
        self.engine = engine
        self.conn = engine.connect()
        # Create the table / columns automatically
        self.conn.execute(text(CREATE_SQL))
        for stmt in MIGRATIONS:
            self.conn.execute(text(stmt))
        self.conn.execute(text(
            f"CREATE UNIQUE INDEX IF NOT EXISTS ux_{TABLE}_e164 ON {TABLE} (e164)"))
        self.conn.execute(text(
            f"CREATE INDEX IF NOT EXISTS ix_{TABLE}_collected "
            f"ON {TABLE} (collected_time DESC)"))
        self.conn.execute(text(
            f"CREATE INDEX IF NOT EXISTS ix_{TABLE}_last_seen "
            f"ON {TABLE} (last_seen_time DESC)"))
        self.conn.execute(text(
            f"CREATE INDEX IF NOT EXISTS ix_{TABLE}_country ON {TABLE} (country_iso)"))
        self.conn.commit()

    def get_number(self, e164: str) -> dict | None:
        row = self.conn.execute(
            self._text(f"""
                SELECT id, e164, last_seen_time, collected_time, lookup_count,
                       caller_name, location, carrier, line_type, region_geo, category
                FROM {TABLE}
                WHERE e164 = :e164
            """),
            {"e164": e164}
        ).mappings().first()
        return dict(row) if row else None

    def insert_number(self, record: dict) -> bool:
        sql = f"""
        INSERT INTO {TABLE}
            (e164, input_number, country_code, country_iso, country_name, region_geo,
             carrier, line_type, valid, possible, timezones, category, source_run_id,
             caller_name, location, collected_time, last_seen_time, lookup_count)
        VALUES
            (:e164, :input_number, :country_code, :country_iso, :country_name,
             :region_geo, :carrier, :line_type, :valid, :possible, :timezones,
             :category, :source_run_id, :caller_name, :location, NOW(), NOW(), 1)
        ON CONFLICT (e164) DO NOTHING
        RETURNING id
        """
        with self.conn.begin_nested():
            row = self.conn.execute(self._text(sql), record).first()
        return bool(row)

    def update_number_refresh(self, record: dict) -> bool:
        sql = f"""
        UPDATE {TABLE} SET
            last_seen_time = NOW(),
            lookup_count   = {TABLE}.lookup_count + 1,
            carrier        = COALESCE(:carrier, {TABLE}.carrier),
            line_type      = COALESCE(:line_type, {TABLE}.line_type),
            region_geo     = COALESCE(:region_geo, {TABLE}.region_geo),
            country_name   = COALESCE(:country_name, {TABLE}.country_name),
            caller_name    = COALESCE(:caller_name, {TABLE}.caller_name),
            location       = COALESCE(:location, {TABLE}.location),
            category       = COALESCE(:category, {TABLE}.category),
            valid          = :valid,
            possible       = :possible,
            timezones      = COALESCE(:timezones, {TABLE}.timezones),
            source_run_id  = COALESCE(:source_run_id, {TABLE}.source_run_id)
        WHERE e164 = :e164
        """
        with self.conn.begin_nested():
            self.conn.execute(self._text(sql), record)
        return True

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass


def load_db_targets(store: PostgresStore) -> list[dict]:
    """Load enabled targets from monitor_targets where platform='truecaller'."""
    if not hasattr(store, "conn") or not store.conn:
        return []
    try:
        from sqlalchemy import text
        rows = store.conn.execute(
            text("""
                SELECT id, value, extra, group_name, enabled
                FROM monitor_targets
                WHERE platform = 'truecaller' AND target_type = 'phone_number' AND enabled = true
                ORDER BY sort_order, id
            """)
        ).mappings().all()
        targets = []
        for r in rows:
            extra = r.get("extra") or {}
            targets.append({
                "id": r["id"],
                "number": r["value"],
                "category": r.get("group_name") or extra.get("category") or "general",
                "caller_name": extra.get("caller_name") or extra.get("name"),
                "location": extra.get("location"),
                "enabled": r["enabled"],
            })
        return targets
    except Exception as exc:
        print(f"[truecaller] Failed to load targets from monitor_targets: {exc}")
        return []


def seed_monitor_targets_if_empty(store: PostgresStore, config_numbers: list[dict]) -> None:
    """Seed monitor_targets if it has no numbers for truecaller."""
    if not hasattr(store, "conn") or not store.conn or not config_numbers:
        return
    try:
        from sqlalchemy import text
        count = store.conn.execute(
            text("SELECT COUNT(*) FROM monitor_targets WHERE platform = 'truecaller'")
        ).scalar()
        if count == 0:
            for idx, num in enumerate(config_numbers, start=1):
                raw = num.get("number", "")
                cat = num.get("category", "general")
                extra = {"category": cat, "caller_name": num.get("name") or num.get("caller_name"), "location": num.get("location")}
                store.conn.execute(
                    text("""
                        INSERT INTO monitor_targets
                            (platform, target_type, value, group_name, enabled, sort_order, extra, created_at, updated_at)
                        VALUES
                            ('truecaller', 'phone_number', :val, :cat, :en, :so, :extra, NOW(), NOW())
                    """),
                    {
                        "val": raw,
                        "cat": cat,
                        "en": num.get("enabled", True),
                        "so": idx,
                        "extra": json.dumps(extra),
                    }
                )
            store.conn.commit()
    except Exception as exc:
        print(f"[truecaller] Failed to seed monitor_targets: {exc}")


def build_engine():
    """Return a SQLAlchemy engine, or raise RuntimeError saying what is missing."""
    from sqlalchemy import create_engine
    from urllib.parse import quote_plus

    def env(*names):
        for n in names:
            if os.getenv(n):
                return os.getenv(n)
        return None

    host = env("TARGETS_DB_HOST", "DB_HOST")
    port = env("TARGETS_DB_PORT", "DB_PORT") or "5432"
    name = env("TARGETS_DB_NAME", "DB_NAME")
    user = env("TARGETS_DB_USER", "DB_USER")
    password = env("TARGETS_DB_PASSWORD", "DB_PASSWORD")

    missing = [label for label, value in (
        ("DB_HOST", host), ("DB_NAME", name),
        ("DB_USER", user), ("DB_PASSWORD", password),
    ) if not value]
    if missing:
        raise RuntimeError(
            "missing env vars: " + ", ".join(missing)
            + " (checked " + ", ".join(str(p) for p in ENV_FILES) + ")"
        )

    return create_engine(
        f"postgresql+psycopg2://{quote_plus(user)}:{quote_plus(password)}"
        f"@{host}:{port}/{name}",
        pool_pre_ping=True,
    )


def open_store(use_db: bool, log: RunLogger):
    if use_db:
        try:
            engine = build_engine()
            store = PostgresStore(engine)
            log.info("DB", f"Connected to Postgres '{engine.url.database}' on "
                           f"{engine.url.host} - dedupe on {TABLE}.e164")
            return store
        except Exception as exc:
            msg = (f"Postgres NOT used ({type(exc).__name__}: {exc}) - falling "
                   "back to file dedupe; the dashboard will NOT update.")
            log.error("DB", msg)
            print(f"[truecaller] {msg}")
    log.info("DB", f"Dedupe on {SEEN_FILE.name}")
    return FileStore()


def make_run_logger(use_db: bool):
    """Create the scraper_runs logger; never let it stop the scraper."""
    if not use_db:
        return None
    try:
        from truecaller_run_logger import TruecallerPipelineRunLogger
        run = TruecallerPipelineRunLogger()
        run.start()
        return run
    except Exception as exc:
        print(f"[truecaller] run logging disabled - scraper_runs will NOT "
              f"update ({type(exc).__name__}: {exc})")
        return None


# ============================================================
# OUTPUT
# ============================================================

def append_monthly_output(record: dict) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / f"truecaller_{datetime.now():%Y-%m}.jsonl"
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


# ============================================================
# MAIN
# ============================================================

def run(numbers: list[dict] | None = None, default_region: str = "IN", use_db: bool = True) -> dict:
    started = time.time()
    run_logger = make_run_logger(use_db)
    run_id = str(run_logger.run_id) if run_logger else str(os.urandom(4).hex())
    log = RunLogger(run_id)

    store = None
    try:
        store = open_store(use_db, log)

        # Target resolution:
        # 1. If numbers were passed via CLI/explicit arg, use those.
        # 2. If connected to DB, load from monitor_targets (and seed if empty).
        # 3. Fallback to config.json.
        config = load_config()
        config_numbers = [n for n in config.get("PHONE_NUMBERS", []) if n.get("enabled", True)]

        if numbers is None:
            if store.kind == "postgres":
                seed_monitor_targets_if_empty(store, config_numbers)
                db_targets = load_db_targets(store)
                numbers = db_targets if db_targets else config_numbers
            else:
                numbers = config_numbers

        stats = {
            "targets": len(numbers),
            "processed": 0,
            "saved": 0,
            "updated": 0,
            "up_to_date": 0,
            "duplicates": 0,
            "errors": 0,
            "stored_in": store.kind,
        }

        log.info("EXECUTION", "Truecaller phone-number run started")
        log.info("CONFIG", f"{len(numbers)} enabled phone number(s), default region {default_region}")

        if run_logger:
            run_logger.set_targets_loaded(len(numbers))

        seen_this_run: set[str] = set()

        for item in numbers:
            raw = str(item.get("number", "")).strip()
            if not raw:
                continue

            category = item.get("category") or "general"
            caller_name = item.get("caller_name") or item.get("name")
            location = item.get("location")

            try:
                # 1) Normalize the number to E.164
                e164 = normalize_e164(raw, default_region)
                if not e164:
                    rec = analyze_number(raw, default_region)
                    if rec is None:
                        stats["errors"] += 1
                        log.error("COLLECTION", f"Could not parse phone number '{raw}'")
                        continue
                    e164 = rec["e164"]

                # Dedupe inside the same run
                if e164 in seen_this_run:
                    stats["duplicates"] += 1
                    log.info("FILTER", f"Duplicate in this run skipped: {e164}")
                    continue
                seen_this_run.add(e164)

                # 2) Check if number exists in DB and when it was last checked (24-hour rate limit)
                existing = store.get_number(e164)
                now_utc = datetime.now(timezone.utc)

                if existing and existing.get("last_seen_time"):
                    lst = existing["last_seen_time"]
                    if isinstance(lst, str):
                        lst = datetime.fromisoformat(lst)
                    if lst.tzinfo is None:
                        lst = lst.replace(tzinfo=timezone.utc)

                    elapsed_hours = (now_utc - lst).total_seconds() / 3600.0

                    if elapsed_hours < 24.0:
                        # WITHIN 24 HOURS -> SKIP CHECK! Do not query again.
                        remaining_hours = round(24.0 - elapsed_hours, 1)
                        stats["duplicates"] += 1
                        stats["up_to_date"] += 1
                        log.info(
                            "UP_TO_DATE",
                            f"Number {e164} was checked {round(elapsed_hours, 1)}h ago (<24h). "
                            f"Status: Up to date (next check in {remaining_hours}h). Skipping.",
                        )
                        continue
                    else:
                        # 24+ HOURS PASSED -> REFRESH!
                        log.info(
                            "REFRESH",
                            f"Number {e164} last checked {round(elapsed_hours, 1)}h ago (>=24h). "
                            f"Re-checking and updating info...",
                        )
                        record = analyze_number(raw, default_region)
                        if record is None:
                            stats["errors"] += 1
                            log.error("COLLECTION", f"Could not re-analyze number '{raw}'")
                            continue

                        stats["processed"] += 1
                        record["category"] = category
                        record["caller_name"] = caller_name or existing.get("caller_name")
                        record["location"] = location or existing.get("location")
                        record["source_run_id"] = str(run_logger.run_id) if run_logger else None
                        record = prepare_record(record)

                        store.update_number_refresh(record)
                        store.commit()

                        stats["saved"] += 1
                        stats["updated"] += 1
                        record["collected_time"] = now_utc.isoformat()
                        append_monthly_output(record)
                        log.info("UPDATED", f"Number {e164} refreshed and updated — status: up to date.")
                        continue

                # 3) Brand new number!
                log.info("NEW_NUMBER", f"New number detected: {e164}. Performing initial analysis...")
                record = analyze_number(raw, default_region)
                if record is None:
                    stats["errors"] += 1
                    log.error("COLLECTION", f"Could not parse number '{raw}'")
                    continue

                stats["processed"] += 1
                record["category"] = category
                record["caller_name"] = caller_name
                record["location"] = location
                record["source_run_id"] = str(run_logger.run_id) if run_logger else None
                record = prepare_record(record)

                if store.insert_number(record):
                    stats["saved"] += 1
                    record["collected_time"] = now_utc.isoformat()
                    append_monthly_output(record)
                    log.info("SAVED", f"New number saved: {e164} ({record.get('country_name')}, {record.get('carrier')}) — up to date.")
                else:
                    stats["duplicates"] += 1
                    log.info("FILTER", f"Number already present in DB: {e164}")

                store.commit()

            except Exception as exc:
                stats["errors"] += 1
                log.error("COLLECTION", f"{raw}: {type(exc).__name__}: {exc}")

            if run_logger:
                run_logger.set_targets_processed(stats["processed"] + stats["up_to_date"])
                run_logger.set_items_processed(stats["processed"])
                run_logger.set_items_saved(stats["saved"])
                run_logger.set_duplicates(stats["duplicates"])

        store.commit()
        log.info(
            "FILTER",
            f"Dedupe & 24h summary: {stats['saved']} saved ({stats['saved'] - stats['updated']} new, "
            f"{stats['updated']} refreshed), {stats['up_to_date']} up-to-date (<24h skipped).",
        )

        elapsed = round(time.time() - started, 2)
        log.info("PERFORMANCE", f"Run took {elapsed}s")

        if stats["errors"] and stats["processed"] == 0 and stats["targets"] > stats["up_to_date"]:
            status = "FAILED"
        elif stats["errors"]:
            status = "PARTIAL"
        else:
            status = "SUCCESS"

        message = (
            f"Run finished: {status} - {stats['saved']} saved ({stats['saved'] - stats['updated']} new, "
            f"{stats['updated']} refreshed), {stats['up_to_date']} up to date (<24h), "
            f"{stats['errors']} error(s) from {stats['targets']} number(s)."
        )
        log.info("EXECUTION", message)

        if run_logger:
            kwargs = dict(
                items_processed=stats["processed"],
                items_saved=stats["saved"],
                duplicates=stats["duplicates"],
                errors=stats["errors"],
                status_message=message,
            )
            if status == "SUCCESS":
                run_logger.finish_success(**kwargs)
            elif status == "PARTIAL":
                run_logger.finish_partial_success(**kwargs)
            else:
                run_logger.finish_failed(message)

        stats["status"] = status
        return stats

    except Exception as exc:
        stats = stats if "stats" in locals() else {"errors": 1}
        stats["errors"] = stats.get("errors", 0) + 1
        log.error("EXECUTION", f"Run crashed: {type(exc).__name__}: {exc}")
        for line in traceback.format_exc().splitlines()[-6:]:
            log.error("EXECUTION", line)
        if run_logger:
            run_logger.finish_failed(exc)
        stats["status"] = "FAILED"
        return stats
    finally:
        if store:
            store.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Truecaller phone-number collector")
    parser.add_argument("--numbers", nargs="*", help="Numbers to process instead of database/config")
    parser.add_argument("--config", default=str(CONFIG_FILE))
    parser.add_argument("--no-db", action="store_true",
                        help="Skip Postgres and scraper_runs; dedupe via output/seen_numbers.json")
    args = parser.parse_args(argv)

    config = load_config(Path(args.config))
    region = config.get("DEFAULT_REGION", "IN")

    numbers = None
    if args.numbers:
        numbers = [{"number": n, "category": "cli"} for n in args.numbers]

    result = run(numbers, region, use_db=not args.no_db)
    print(json.dumps(result))
    return 0 if result.get("status") != "FAILED" else 1


if __name__ == "__main__":
    sys.exit(main())
