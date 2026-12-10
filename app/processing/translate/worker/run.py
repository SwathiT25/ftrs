import argparse
import json
import logging
import os
import time

import fasttext
import psycopg2

from config import PIPELINES, TARGET_LANG

from db import (
    ensure_translated_data_table,
    ensure_translation_logs_table,
    fetch_articles_needing_detection,
    fetch_pending_translation_rows,
    fetch_source_article,
    get_connection,
    insert_translation_log,
    mark_translation_failed,
    mark_translation_success,
    upsert_language_detection,
)

from translate_client import translate_text


BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# stdout only by default (the scheduler captures it); TRANSLATE_LOG_FILE adds a file
_handlers = [logging.StreamHandler()]
if os.getenv("TRANSLATE_LOG_FILE"):
    _handlers.append(logging.FileHandler(os.environ["TRANSLATE_LOG_FILE"], encoding="utf-8"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
    handlers=_handlers,
)

logger = logging.getLogger("translation_pipeline.run")

# --- fastText language identification (replaces langdetect) ---
# lid.176.ftz: download once with
#   wget https://dl.fbaipublicfiles.com/fasttext/supervised-models/lid.176.ftz -O <BASE_DIR>/lid.176.ftz
LID_MODEL_PATH = os.getenv("LID_MODEL_PATH") or os.path.join(BASE_DIR, "lid.176.ftz")

_LID_MODEL = None


def _get_lid_model():
    """Lazily loads the fastText language-id model once per process."""
    global _LID_MODEL

    if _LID_MODEL is None:
        if not os.path.exists(LID_MODEL_PATH):
            raise FileNotFoundError(
                f"fastText language-id model not found at {LID_MODEL_PATH}. "
                "Download it with:\n"
                "  wget https://dl.fbaipublicfiles.com/fasttext/supervised-models/"
                f"lid.176.ftz -O {LID_MODEL_PATH}"
            )
        logger.info("Loading fastText language-id model from %s", LID_MODEL_PATH)
        _LID_MODEL = fasttext.load_model(LID_MODEL_PATH)

    return _LID_MODEL


def _predict(text, k):
    """Runs fastText predict() on cleaned text. Returns list of
    (lang, confidence) tuples, highest confidence first. Empty list on
    empty/undetectable text or a model error."""
    text = " ".join(t for t in text if t).strip()
    if not text:
        return []

    text = text.replace("\n", " ").replace("\r", " ")

    try:
        model = _get_lid_model()
        # model.predict() wraps the result in np.array(..., copy=False), which raises on numpy>=2 (fasttext-wheel 0.9.2);
        # the underlying call returns the same [(prob, label), ...] without numpy.
        preds = model.f.predict(text, k, 0.0, "strict")
    except Exception:
        logger.exception("fastText language detection failed")
        return []

    return [(label.replace("__label__", ""), float(prob)) for prob, label in preds]


def detect_language_single(title, content):
    """Single best-guess detection (used for sources with
    multi_lang_detection=False, e.g. trusted). Returns (lang, confidence)
    or (None, None)."""
    candidates = _predict((title, content), k=1)
    if not candidates:
        return None, None
    return candidates[0]


def detect_language_multi(title, content, k=3):
    """Top-k candidate detection (used for noisy sources like GDELT).
    Returns a list of (lang, confidence) tuples, possibly empty."""
    return _predict((title, content), k=k)


def count_words(text):
    if not text:
        return 0
    return len(text.split())


def _reconnect(conn, source, context):
    """Closes a (likely already-dead) connection and opens a fresh one.
    Used when a DB call raises OperationalError mid-batch, so one dropped
    connection doesn't crash a multi-hour run - the current row is simply
    skipped (it stays in its previous state and will be retried on the
    next pass) and processing continues on a fresh connection."""
    logger.warning(
        "[%s] DB connection error during %s - reconnecting and continuing",
        source, context,
    )
    try:
        conn.close()
    except Exception:
        pass
    return get_connection()


def run_language_mode(source, limit=None, ignore_cutoff=False):
    """
    Detect language for only NEW articles (per this source's cutoff, if
    configured, unless ignore_cutoff=True) that don't already have a row
    in this source's translated table.
    """
    cfg = PIPELINES[source]
    conn = get_connection()

    try:
        ensure_translated_data_table(conn, cfg["translated_schema"], cfg["translated_table"])
        ensure_translation_logs_table(conn)

        since = None if ignore_cutoff else cfg["start_at"]

        articles = fetch_articles_needing_detection(
            conn,
            cfg["source_schema"],
            cfg["source_table"],
            cfg["translated_schema"],
            cfg["translated_table"],
            limit,
            since=since,
            since_column=cfg["scraped_at_column"],
        )

        logger.info(
            "[%s] Language mode: %d article(s) need language detection",
            source, len(articles),
        )

        counts = {"en": 0, "non_en": 0, "undetected": 0, "low_confidence": 0}
        threshold = cfg["lang_confidence_threshold"]

        for source_id, sourceurl, title, content in articles:

            if cfg["multi_lang_detection"]:
                candidates = detect_language_multi(title, content, k=cfg["lang_candidates_k"])
                candidates_json = (
                    json.dumps([{"lang": l, "confidence": round(c, 4)} for l, c in candidates])
                    if candidates else None
                )
            else:
                candidates = None
                candidates_json = None

            if candidates is not None:
                lang, confidence = (candidates[0] if candidates else (None, None))
            else:
                lang, confidence = detect_language_single(title, content)
                candidates_json = None

            try:
                if lang is None:
                    counts["undetected"] += 1
                    logger.warning(
                        "[%s] id=%s: could not detect language "
                        "(empty/too-short text)",
                        source, source_id,
                    )
                    upsert_language_detection(
                        conn, cfg["translated_schema"], cfg["translated_table"],
                        source_id, sourceurl, None, True, "pending",
                        language_confidence=None, language_candidates=candidates_json,
                    )

                elif confidence is not None and confidence < threshold:
                    # Below the confidence bar: don't auto-translate a guess
                    # we don't trust (avoids the "wrong language flagged,
                    # wrong translation happens" failure mode on noisy
                    # sources like GDELT). translation_required=False keeps
                    # it out of the translate queue; status distinguishes it
                    # from a genuine "not_required" (English) row so it can
                    # be reviewed/re-flagged manually later if needed.
                    counts["low_confidence"] += 1
                    logger.warning(
                        "[%s] id=%s: low-confidence detection lang=%s "
                        "conf=%.2f (threshold=%.2f) - holding back from translation",
                        source, source_id, lang, confidence, threshold,
                    )
                    upsert_language_detection(
                        conn, cfg["translated_schema"], cfg["translated_table"],
                        source_id, sourceurl, lang, False, "low_confidence",
                        language_confidence=confidence, language_candidates=candidates_json,
                    )

                elif lang.lower() == TARGET_LANG.lower():
                    counts["en"] += 1
                    upsert_language_detection(
                        conn, cfg["translated_schema"], cfg["translated_table"],
                        source_id, sourceurl, lang, False, "not_required",
                        language_confidence=confidence, language_candidates=candidates_json,
                    )

                else:
                    counts["non_en"] += 1
                    upsert_language_detection(
                        conn, cfg["translated_schema"], cfg["translated_table"],
                        source_id, sourceurl, lang, True, "pending",
                        language_confidence=confidence, language_candidates=candidates_json,
                    )

            except psycopg2.OperationalError:
                conn = _reconnect(conn, source, f"language upsert id={source_id}")
                continue

            logger.info(
                "[%s] id=%s: detected_language=%s confidence=%s",
                source, source_id, lang,
                f"{confidence:.2f}" if confidence is not None else None,
            )

        logger.info(
            "[%s] Language mode complete: "
            "%d English, %d non-English, %d undetected, %d low-confidence "
            "out of %d",
            source, counts["en"], counts["non_en"],
            counts["undetected"], counts["low_confidence"], len(articles),
        )

        return len(articles)

    finally:
        conn.close()


def get_detected_language(conn, schema, table, source_id):
    """Get the language already detected for this article."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT detected_language
                FROM {schema}.{table}
                WHERE source_id = %s
                """,
                (source_id,),
            )
            row = cur.fetchone()
            if row:
                return row[0]
    except Exception as exc:
        logger.warning(
            "id=%s: could not fetch detected language: %s",
            source_id, exc,
        )
    return None


def process_translation_batch(source, limit=None, ignore_cutoff=False):
    """
    Translate rows where translation_required=true and translation_status
    is pending, failed, or NULL, for this source's translated table.

    By default this respects the SAME cutoff as language flagging
    (cfg["start_at"]) - so an old backlog that was flagged before a
    cutoff existed does NOT get auto-translated by the scheduled worker,
    even though it's sitting there as 'pending'. Pass ignore_cutoff=True
    (--ignore-cutoff on the CLI) to deliberately work through that backlog
    in a one-off manual run.

    A dropped DB connection mid-batch reconnects and continues instead of
    crashing the whole run - the affected row simply stays unresolved and
    is retried on the next pass.
    """
    cfg = PIPELINES[source]
    conn = get_connection()

    try:
        ensure_translation_logs_table(conn)

        since = None if ignore_cutoff else cfg["start_at"]

        rows = fetch_pending_translation_rows(
            conn, cfg["translated_schema"], cfg["translated_table"], limit,
            source_schema=cfg["source_schema"], source_table=cfg["source_table"],
            since=since, since_column=cfg["scraped_at_column"],
        )

        logger.info(
            "[%s] Translate mode: %d row(s) available%s",
            source, len(rows),
            "" if ignore_cutoff or since is None else f" (since {since})",
        )

        if not rows:
            return 0, 0, 0

        translated = 0
        failed = 0

        for source_id, sourceurl in rows:

            start_time = time.perf_counter()

            try:
                article = fetch_source_article(
                    conn, cfg["source_schema"], cfg["source_table"], source_id,
                )
            except psycopg2.OperationalError:
                conn = _reconnect(conn, source, f"fetch_source_article id={source_id}")
                continue

            if article is None:
                latency_ms = int((time.perf_counter() - start_time) * 1000)
                error_message = (
                    f"source_id {source_id} not found in "
                    f"{cfg['source_schema']}.{cfg['source_table']}"
                )
                try:
                    mark_translation_failed(
                        conn, cfg["translated_schema"], cfg["translated_table"],
                        source_id, error_message,
                    )
                    insert_translation_log(
                        conn, table_name=cfg["translated_table"], source_language=None,
                        target_language=TARGET_LANG, rows_translated=0,
                        characters_count=0, words_count=0, latency_ms=latency_ms,
                        status="failed", error_message=error_message,
                    )
                except psycopg2.OperationalError:
                    conn = _reconnect(conn, source, f"mark_translation_failed id={source_id}")
                    continue

                failed += 1
                logger.warning(
                    "[%s] id=%s: source article not found, marked failed",
                    source, source_id,
                )
                continue

            article_title, article_content = article

            source_language = get_detected_language(
                conn, cfg["translated_schema"], cfg["translated_table"], source_id,
            )

            input_text = "\n".join(part for part in (article_title, article_content) if part)
            characters_count = len(input_text)
            words_count = count_words(input_text)

            title_result = (
                translate_text(article_title, "auto", TARGET_LANG) if article_title else None
            )
            content_result = (
                translate_text(article_content, "auto", TARGET_LANG) if article_content else None
            )

            title_ok = not article_title or title_result is not None
            content_ok = not article_content or content_result is not None

            latency_ms = int((time.perf_counter() - start_time) * 1000)

            try:
                if not title_ok or not content_ok:
                    error_message = (
                        "translate_text failed "
                        "(see translation_pipeline.log for the underlying error) "
                        "- retryable"
                    )
                    mark_translation_failed(
                        conn, cfg["translated_schema"], cfg["translated_table"],
                        source_id, error_message,
                    )
                    insert_translation_log(
                        conn, table_name=cfg["translated_table"],
                        source_language=source_language, target_language=TARGET_LANG,
                        rows_translated=0, characters_count=characters_count,
                        words_count=words_count, latency_ms=latency_ms,
                        status="failed", error_message=error_message,
                    )
                    failed += 1
                    logger.warning(
                        "[%s] id=%s: translation failed; will retry next cycle",
                        source, source_id,
                    )
                    continue

                translated_title = title_result["translated_text"] if title_result else None
                translated_content = content_result["translated_text"] if content_result else None

                mark_translation_success(
                    conn, cfg["translated_schema"], cfg["translated_table"],
                    source_id, translated_title, translated_content,
                )
                insert_translation_log(
                    conn, table_name=cfg["translated_table"],
                    source_language=source_language, target_language=TARGET_LANG,
                    rows_translated=1, characters_count=characters_count,
                    words_count=words_count, latency_ms=latency_ms, status="success",
                )

            except psycopg2.OperationalError:
                conn = _reconnect(conn, source, f"mark_translation_* id={source_id}")
                continue

            translated += 1
            logger.info(
                "[%s] id=%s: translated successfully "
                "(language=%s, chars=%d, words=%d, latency=%dms)",
                source, source_id, source_language, characters_count,
                words_count, latency_ms,
            )

        logger.info(
            "[%s] Translate mode complete: %d translated, %d failed out of %d",
            source, translated, failed, len(rows),
        )

        return len(rows), translated, failed

    finally:
        conn.close()


def run_worker(source):
    """
    Continuous worker for a single source. Every `poll_interval_seconds`
    (configured per-source in config.PIPELINES):
      1. Flag NEW articles for this source.
      2. Translate pending/failed rows for this source.
      3. Repeat.

    Run one of these per source (e.g. via nohup, one for "trusted" and one
    for "gdelt") so each keeps its own independent schedule.
    """
    cfg = PIPELINES[source]
    interval = cfg["poll_interval_seconds"]

    logger.info("==============================================")
    logger.info("Starting Translation Pipeline Worker: source=%s", source)
    logger.info("Polling interval: %d seconds (%.1f hours)", interval, interval / 3600)
    logger.info("==============================================")

    while True:
        cycle_start = time.time()

        try:
            logger.info("[%s] Checking for new articles...", source)
            new_articles = run_language_mode(source)
            logger.info("[%s] Language detection: %d new article(s) processed", source, new_articles)

            logger.info("[%s] Checking translation queue...", source)
            attempted, translated, failed = process_translation_batch(source)
            logger.info(
                "[%s] Translation cycle: %d attempted, %d translated, %d failed",
                source, attempted, translated, failed,
            )

        except Exception:
            logger.exception("[%s] Unexpected error in worker cycle", source)

        cycle_time = int(time.time() - cycle_start)
        logger.info("[%s] Cycle completed in %d seconds", source, cycle_time)
        logger.info("[%s] Waiting %d seconds before next check...", source, interval)

        time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Multi-source article translation pipeline: language detection, "
            "translation, and continuous worker mode, per source."
        )
    )

    parser.add_argument(
        "--source",
        choices=list(PIPELINES.keys()),
        required=True,
        help="Which pipeline to run: " + ", ".join(PIPELINES.keys()),
    )

    parser.add_argument(
        "--mode",
        choices=["language", "translate", "worker"],
        required=True,
        help=(
            "'language' = detect+flag once. "
            "'translate' = translate once. "
            "'worker' = continuously detect and translate, on this "
            "source's configured schedule."
        ),
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of rows to process. Omit for no limit.",
    )

    parser.add_argument(
        "--ignore-cutoff",
        action="store_true",
        help=(
            "Bypass this source's start-at cutoff for this run only - use "
            "this to deliberately work through an old backlog (flagging "
            "and/or translating rows scraped before the configured cutoff). "
            "The scheduled worker never uses this; it's for manual runs."
        ),
    )

    args = parser.parse_args()

    if args.mode == "language":
        run_language_mode(args.source, args.limit, ignore_cutoff=args.ignore_cutoff)
    elif args.mode == "translate":
        process_translation_batch(args.source, args.limit, ignore_cutoff=args.ignore_cutoff)
    elif args.mode == "worker":
        run_worker(args.source)


if __name__ == "__main__":
    main()