import concurrent.futures
import json
import logging
import threading
import time

from psycopg2 import sql

from config import MAX_WORKERS, TARGET_LANG, TARGET_TABLES, TABLE_SINCE
from db import (
    ensure_column,
    ensure_translation_logs_table,
    ensure_translated_columns,
    get_columns,
    get_connection,
    get_primary_key_columns,
    get_translatable_columns,
    insert_translation_log,
    list_tables,
)
from translate_client import translate_text

import os

log_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "translation_pipeline.log")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
    handlers=[
        logging.FileHandler(log_file, encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("translation_pipeline.run")

DETECTED_LANGUAGE_COLUMN = "detected_language"

# Thread-safe tracker to capture real-time progress for terminal and frontend reporting
progress_tracker = {}
progress_lock = threading.Lock()


def progress_reporter(interval=10):
    """Periodically logs progress status to the console and writes to a JSON file for the frontend."""
    while True:
        time.sleep(interval)
        with progress_lock:
            if not progress_tracker:
                continue

            logger.info("=== TRANSLATION PIPELINE PROGRESS UPDATE ===")
            for table_name, stats in progress_tracker.items():
                translated = stats["translated_rows"]
                total = stats["needs_translation"]
                status = stats["status"]
                lang_counts = stats["language_counts"]

                lang_summary = ", ".join(f"{count} from {lang}" for lang, count in sorted(lang_counts.items()))
                lang_suffix = f" ({lang_summary})" if lang_summary else ""

                logger.info(
                    f"Table: {table_name} | Status: {status} | Progress: {translated}/{total} rows{lang_suffix}"
                )
            logger.info("===========================================")

            # Also output to a file that can be read by a web frontend
            try:
                with open("translation_progress.json", "w") as f:
                    json.dump(progress_tracker, f, indent=2)
            except Exception as e:
                logger.error(f"Failed to write progress to JSON file: {e}")


def _translate_row(row_dict, source_columns, col_map):
    """Pure HTTP work for one row - no DB access, safe to run concurrently in
    a thread. Returns (row_dict, updates, detected_lang, row_latency_ms)."""
    updates = {}
    detected_lang = None
    row_latency_ms = 0
    for col in source_columns:
        value = row_dict.get(col)
        if not value:
            # Silent on purpose in the common case (e.g. a media-only
            # Telegram post with no caption) - logged at DEBUG so a run where
            # EVERY row hits this path is diagnosable without being noisy on
            # a normal run where it's expected for a handful of rows.
            logger.debug(f"{col}: empty/NULL value, skipping (no API call made)")
            # Mark the translated column as empty string in DB so it is not NULL,
            # which prevents this row from being repeatedly re-translated on subsequent runs.
            updates[col_map[col]] = ""
            continue
        # Always "auto": trusting a stored language label here would skip
        # the service's own detection entirely and propagate mislabels.
        result = translate_text(value, "auto", TARGET_LANG)
        if result is None:
            logger.warning(f"{col}: translate_text returned None (see prior warning for why)")
            continue
        if isinstance(result, dict) and "latency_ms" in result:
            row_latency_ms += result["latency_ms"]
        this_detected = result.get("detected_language")
        if this_detected and this_detected.lower() == TARGET_LANG.lower():
            # The service's own real-time detection found this row is
            # already in the target language (English), even though its
            # stored `language` label was NULL/unknown beforehand - store
            # the ORIGINAL text verbatim rather than whatever the model
            # returned, since some backends "lightly normalize" text that's
            # already in the target language instead of returning it
            # byte-for-byte unchanged.
            updates[col_map[col]] = value
        else:
            updates[col_map[col]] = result["translated_text"]
        if detected_lang is None:
            detected_lang = this_detected
    return row_dict, updates, detected_lang, row_latency_ms


def translate_table(conn, table_name, translate_pool):
    source_columns = get_translatable_columns(conn, table_name)
    if not source_columns:
        logger.info(f"{table_name}: no translatable text columns found, skipping")
        with progress_lock:
            progress_tracker[table_name] = {
                "needs_translation": 0,
                "translated_rows": 0,
                "language_counts": {},
                "status": "skipped_no_columns"
            }
        return

    pk_columns = get_primary_key_columns(conn, table_name)
    if not pk_columns:
        logger.warning(f"{table_name}: no primary key, skipping (can't target rows for UPDATE)")
        with progress_lock:
            progress_tracker[table_name] = {
                "needs_translation": 0,
                "translated_rows": 0,
                "language_counts": {},
                "status": "skipped_no_primary_key"
            }
        return

    col_map = ensure_translated_columns(conn, table_name, source_columns)
    ensure_column(conn, table_name, DETECTED_LANGUAGE_COLUMN)
    has_language = "language" in get_columns(conn, table_name)

    if has_language:
        # Rows already confirmed English: copy each source column straight
        # into its translated_<col> counterpart via SQL, no API call at all.
        # The main SELECT below already excludes these rows from detection
        # entirely (trusting the label) - this doesn't add a new trust
        # decision, it just stops leaving translated_<col> NULL forever for
        # rows that clause will never select.
        copy_set_clause = sql.SQL(", ").join(
            sql.SQL("{} = {}").format(sql.Identifier(col_map[c]), sql.Identifier(c))
            for c in source_columns
        )
        needs_copy = sql.SQL(" OR ").join(
            sql.SQL("({} IS NULL AND {} IS NOT NULL)").format(
                sql.Identifier(col_map[c]), sql.Identifier(c)
            )
            for c in source_columns
        )
        copy_query = sql.SQL(
            "UPDATE {} SET {}, {} = language WHERE lower(language) = lower(%s) AND ({})"
        ).format(
            sql.Identifier(table_name),
            copy_set_clause,
            sql.Identifier(DETECTED_LANGUAGE_COLUMN),
            needs_copy,
        )
        with conn.cursor() as cur:
            cur.execute(copy_query, [TARGET_LANG])
            copied = cur.rowcount
        conn.commit()
        if copied:
            logger.info(
                f"{table_name}: copied text->translated_text directly for "
                f"{copied} already-{TARGET_LANG} row(s) (no API call)"
            )

    select_cols = pk_columns + source_columns + [DETECTED_LANGUAGE_COLUMN]
    if has_language:
        select_cols.append("language")

    # Rows missing any translated field still need work...
    where_parts = [
        sql.SQL(" OR ").join(
            sql.SQL("{} IS NULL").format(sql.Identifier(col_map[c])) for c in source_columns
        )
    ]
    query_params = []
    if has_language:
        # ...but a row already confirmed English is trusted as-is and never
        # touched - we don't even look at its text.
        where_parts.append(sql.SQL("(language IS NULL OR lower(language) <> lower(%s))"))
        query_params.append(TARGET_LANG)
    if table_name in TABLE_SINCE:
        # Big historical backlog (e.g. baidu_images): only rows on/after the cut-off are translated.
        since_col, since_val = TABLE_SINCE[table_name]
        where_parts.append(sql.SQL("{} >= %s").format(sql.Identifier(since_col)))
        query_params.append(since_val)
        logger.info(f"{table_name}: limited to rows with {since_col} >= {since_val}")
    where_clause = sql.SQL(" AND ").join(sql.SQL("({})").format(p) for p in where_parts)

    select_query = sql.SQL("SELECT {} FROM {} WHERE {}").format(
        sql.SQL(", ").join(sql.Identifier(c) for c in select_cols),
        sql.Identifier(table_name),
        where_clause,
    )

    with conn.cursor() as cur:
        cur.execute(select_query, query_params)
        rows = cur.fetchall()
    # Rows are in memory: end the read transaction now. Left open it would sit `idle in transaction` (holding ACCESS SHARE on the table)
    # for the whole translation, which blocks the crawler's ALTER TABLE and, behind it, every other reader and writer.
    conn.rollback()

    logger.info(f"{table_name}: {len(rows)} row(s) need translation ({source_columns})")

    # Initialize tracker entry for this table
    with progress_lock:
        progress_tracker[table_name] = {
            "needs_translation": len(rows),
            "translated_rows": 0,
            "language_counts": {},
            "status": "processing"
        }

    if len(rows) == 0:
        with progress_lock:
            progress_tracker[table_name]["status"] = "completed"
        insert_translation_log(
            conn,
            table_name=table_name,
            source_language=None,
            target_language=TARGET_LANG,
            rows_translated=0,
            characters_count=0,
            words_count=0,
            latency_ms=0,
            status="success",
        )
        logger.info(f"{table_name}: translated 0/0 row(s)")
        return

    # Sanity check BEFORE making any API calls: how many of these rows
    # actually have non-empty text in at least one source column? If this
    # count is 0 (or far lower than len(rows)), the "0 translated" result
    # downstream is because the rows genuinely have no text to send (e.g.
    # media-only Telegram posts with no caption) - not an API/network
    # failure, and no amount of retrying will change that.
    col_indices = [select_cols.index(c) for c in source_columns]
    non_empty_count = sum(
        1 for row in rows if any(row[i] for i in col_indices)
    )
    logger.info(
        f"{table_name}: {non_empty_count}/{len(rows)} row(s) have non-empty "
        f"text in {source_columns} (the rest will be skipped with no API call)"
    )

    # The HTTP calls (translate_text) run concurrently across rows via the
    # shared thread pool - that's the slow, network-bound part. The psycopg2
    # connection itself is NOT thread-safe for concurrent use, so every
    # actual DB write below still happens back on this main thread, one row
    # at a time, exactly as before - only the waiting-on-the-network part is
    # now parallelized.
    translated_rows = 0
    language_counts = {}
    total_chars = 0    # total source characters sent to the API
    total_words = 0    # total source words sent to the API
    batch_start = time.time()   # wall-clock start of the translation batch
    futures = [
        translate_pool.submit(_translate_row, dict(zip(select_cols, row)), source_columns, col_map)
        for row in rows
    ]
    for future in concurrent.futures.as_completed(futures):
        row_dict, updates, detected_lang, row_latency_ms = future.result()

        # Update progress even if we skipped it because of empty text (or if we translated it)
        with progress_lock:
            tracker = progress_tracker[table_name]
            tracker["translated_rows"] += 1
            if updates:
                if detected_lang:
                    lang_key = detected_lang.lower()
                    tracker["language_counts"][lang_key] = tracker["language_counts"].get(lang_key, 0) + 1
                else:
                    tracker["language_counts"]["unknown"] = tracker["language_counts"].get("unknown", 0) + 1

        if not updates:
            continue

        # Accumulate character / word counts from the source text of this row
        row_chars = 0
        row_words = 0
        for col in source_columns:
            src_text = row_dict.get(col) or ""
            if src_text:
                row_chars += len(src_text)
                row_words += len(src_text.split())
        total_chars += row_chars
        total_words += row_words

        if detected_lang:
            updates[DETECTED_LANGUAGE_COLUMN] = detected_lang
            if has_language and detected_lang.lower() == TARGET_LANG.lower():
                # Text was actually already English despite a stale/wrong label.
                updates["language"] = detected_lang.lower()

            lang_key = detected_lang.lower()
            language_counts[lang_key] = language_counts.get(lang_key, 0) + 1
        else:
            # Translation API did not return a detected language.
            # Fall back to the row's existing `language` column value so that
            # detected_language is never left as stale 'und' when the source
            # language is already known from the scraper/ingestion pipeline.
            fallback_lang = row_dict.get("language") if has_language else None
            if fallback_lang and str(fallback_lang).strip().lower() not in ("", "und", "unknown"):
                updates[DETECTED_LANGUAGE_COLUMN] = str(fallback_lang).strip().lower()
                lang_key = str(fallback_lang).strip().lower()
                language_counts[lang_key] = language_counts.get(lang_key, 0) + 1
            else:
                language_counts["unknown"] = language_counts.get("unknown", 0) + 1

        set_clause = sql.SQL(", ").join(
            sql.SQL("{} = %s").format(sql.Identifier(c)) for c in updates
        )
        where_clause_update = sql.SQL(" AND ").join(
            sql.SQL("{} = %s").format(sql.Identifier(pk)) for pk in pk_columns
        )
        update_query = sql.SQL("UPDATE {} SET {} WHERE {}").format(
            sql.Identifier(table_name), set_clause, where_clause_update
        )
        params = list(updates.values()) + [row_dict[pk] for pk in pk_columns]

        with conn.cursor() as cur:
            cur.execute(update_query, params)
        conn.commit()
        translated_rows += 1

        # Instantly insert a log entry into translation_logs table in PostgreSQL with actual latency
        insert_translation_log(
            conn,
            table_name=table_name,
            source_language=detected_lang,
            target_language=TARGET_LANG,
            rows_translated=1,
            characters_count=row_chars,
            words_count=row_words,
            latency_ms=row_latency_ms,
            status="success",
        )

        # Immediate row-by-row terminal logging
        pk_values = ", ".join(f"{pk}={row_dict[pk]}" for pk in pk_columns)
        lang_str = detected_lang if detected_lang else "unknown"
        logger.info(f"{table_name} [Row: {pk_values}]: successfully translated from '{lang_str}' in {row_latency_ms} ms")

    batch_elapsed_ms = int((time.time() - batch_start) * 1000)

    with progress_lock:
        progress_tracker[table_name]["status"] = "completed"

    # Determine primary source language (most frequent detected language)
    primary_source_lang = None
    if language_counts:
        filtered = {k: v for k, v in language_counts.items() if k != "unknown"}
        if filtered:
            primary_source_lang = max(filtered, key=filtered.get)

    # Write one summary log record per table batch into translation_logs
    insert_translation_log(
        conn,
        table_name=table_name,
        source_language=primary_source_lang,
        target_language=TARGET_LANG,
        rows_translated=translated_rows,
        characters_count=total_chars,
        words_count=total_words,
        latency_ms=batch_elapsed_ms,
        status="success",
    )

    if language_counts:
        lang_summary = ", ".join(f"{count} from {lang}" for lang, count in sorted(language_counts.items()))
        logger.info(
            f"{table_name}: translated {translated_rows}/{len(rows)} row(s) "
            f"({lang_summary}) | {total_chars:,} chars, {total_words:,} words, "
            f"{batch_elapsed_ms:,} ms"
        )
    else:
        logger.info(f"{table_name}: translated {translated_rows}/{len(rows)} row(s)")


def translate_table_worker(table_name, translate_pool):
    conn = get_connection()
    try:
        translate_table(conn, table_name, translate_pool)
    except Exception as e:
        logger.exception(f"Error processing table {table_name}: {e}")
        # Still record a failed log entry so the dashboard can surface the error
        try:
            insert_translation_log(
                conn,
                table_name=table_name,
                source_language=None,
                target_language=TARGET_LANG,
                rows_translated=0,
                characters_count=0,
                words_count=0,
                latency_ms=0,
                status="failed",
                error_message=str(e)[:1000],
            )
        except Exception as log_err:
            logger.error(f"Could not write failed log for {table_name}: {log_err}")
    finally:
        conn.close()


def main():
    conn = get_connection()
    try:
        all_tables = list_tables(conn)
        # Provision the translation_logs table once before any work starts
        ensure_translation_logs_table(conn)
    finally:
        conn.close()

    if TARGET_TABLES:
        tables = [t for t in all_tables if t in TARGET_TABLES]
        logger.info(f"Filtered target table(s) ({len(tables)} of {len(all_tables)}): {tables}")
    else:
        tables = all_tables
        logger.info(f"Auto-discovered {len(tables)} table(s): {tables}")

    if not tables:
        logger.info("No tables to process. Exiting.")
        return

    # Start background progress reporter thread (running every 10 seconds)
    reporter_thread = threading.Thread(target=progress_reporter, args=(10,), daemon=True)
    reporter_thread.start()

    # Use a single shared ThreadPoolExecutor for all translate_text calls (the network-bound work)
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as translate_pool:
        # Process all tables concurrently. Since each table handles database I/O and orchestrates
        # its own row updates, we can process each table in its own thread.
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(tables)) as table_pool:
            futures = [
                table_pool.submit(translate_table_worker, table_name, translate_pool)
                for table_name in tables
            ]
            concurrent.futures.wait(futures)

    # Final dump at the end of execution to write status = completed
    with progress_lock:
        try:
            with open("translation_progress.json", "w") as f:
                json.dump(progress_tracker, f, indent=2)
        except Exception as e:
            logger.error(f"Failed to write final progress to JSON: {e}")


if __name__ == "__main__":
    main()
