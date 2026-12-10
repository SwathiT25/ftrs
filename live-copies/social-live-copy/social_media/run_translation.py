"""
run_translation.py
===================
Runs after ingest.py has inserted the day's scraped rows into shaktidb_social
and before embedding: translates every non-target-language text column
(across every table in shaktidb_social) into TARGET_LANG, writing results
into translated_<col> columns. embed_ingest.py (app/ingestion/embed_ingest.py)
prefers these translated_<col> columns over the raw source columns when
generating embeddings, so translation must finish before the embedding stage
runs for its output to actually get embedded/indexed.

Two steps run in order, both as subprocesses against translation/:
  1. language_detector.py - tags every row with its detected `language`
     column. translation/run.py's row-selection query filters on
     `lower(language) = lower(%s)`, so freshly-ingested rows with no
     language tag yet would not be picked up for translation if this step
     were skipped or run out of order.
  2. run.py - does the actual translation, writing translated_<col> columns
     for rows whose `language` column (set in step 1) is not TARGET_LANG.

This does NOT reimplement either script's logic - it drives them as
subprocesses, unmodified. Both are maintained separately in translation/
(their own config.py, db.py, translate_client.py); this file is only the
glue that runs them in the right order at the right time and folds their
output into this framework's logging.

Run as `python language_detector.py` / `python run.py` with cwd=translation/,
because translation/config.py and translation/db.py are bare `import config`
/ `import db` imports that only resolve relative to that directory (and
would collide with same-named modules elsewhere in this project, e.g.
app/config.py, if imported in-process instead). cwd=translation/ also puts
translation/config.py's own load_dotenv(BASE_DIR / ".env") onto
translation/.env (DB_*, TRANSLATE_*).

USAGE
-----
    python run_translation.py
"""
import logging
import re
import os
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse
from pathlib import Path

SOCIAL_MEDIA_ROOT = Path(__file__).resolve().parent

# Matches translation/run.py's own per-table summary line, e.g.
# "facebook_posts: translated 12/12 row(s)" - streamed into our stdout pipe
# since translation/run.py's logging.basicConfig() StreamHandler is folded
# into the same subprocess.PIPE (stderr=subprocess.STDOUT below). Summed
# across every table to get the run's total translated row count.
_TRANSLATED_ROW_RE = re.compile(r":\s*translated\s+(\d+)/\d+\s+row\(s\)")
TRANSLATION_DIR = SOCIAL_MEDIA_ROOT / "translation"
LOG_DIR = SOCIAL_MEDIA_ROOT / "logs"
LOG_PATH = LOG_DIR / "translation.log"


def _build_logger() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("run_translation")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        fmt = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
        )
        file_handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
        file_handler.setFormatter(fmt)
        logger.addHandler(file_handler)

        console_handler = logging.StreamHandler()
        console_handler.setFormatter(fmt)
        logger.addHandler(console_handler)
    return logger


def _run_subprocess_stage(script: str, tag: str, logger: logging.Logger, count_pattern=None,
                          timeout_seconds: float = None) -> tuple:
    """Runs `python <script>` with cwd=TRANSLATION_DIR, streaming its output
    into logger line-by-line under the given [tag]. Returns (ok, count):
    ok is True on exit 0; count is the sum of count_pattern's captured group
    across every matching line (0 if count_pattern is None or never matches).
    """
    logger.info("[%s] Starting python %s (cwd=%s) ...", tag, script, TRANSLATION_DIR)
    start = time.perf_counter()
    proc = subprocess.Popen(
        [sys.executable, script],
        cwd=str(TRANSLATION_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    count = 0
    capped = {"hit": False}

    def _cap():
        capped["hit"] = True
        logger.warning("[%s] Time cap of %.0f min reached - stopping %s (rows already "
                       "translated are saved; the rest continue next cycle).",
                       tag, timeout_seconds / 60, script)
        proc.kill()

    timer = None
    if timeout_seconds:
        timer = threading.Timer(timeout_seconds, _cap)
        timer.daemon = True
        timer.start()
    for line in proc.stdout:
        logger.info("[%s] %s", tag, line.rstrip())
        if count_pattern:
            m = count_pattern.search(line)
            if m:
                count += int(m.group(1))
    proc.wait()
    if timer:
        timer.cancel()
    elapsed = time.perf_counter() - start

    if capped["hit"]:
        # Hitting the cap is not a failure: translate rows are committed as
        # they go and the next cycle resumes from where this one stopped.
        logger.info("[%s] Stopped by time cap after %.1fs.", tag, elapsed)
        return True, count
    if proc.returncode == 0:
        logger.info("[%s] Finished in %.1fs (exit 0).", tag, elapsed)
        return True, count
    logger.error("[%s] Exited with code %s after %.1fs.", tag, proc.returncode, elapsed)
    return False, count


def run_language_detection(logger: logging.Logger = None) -> bool:
    """Runs translation/language_detector.py to tag every row with its
    detected `language` column, ahead of translation. Returns True on
    success (exit 0), False otherwise.
    """
    if logger is None:
        logger = _build_logger()
    ok, _ = _run_subprocess_stage("language_detector.py", "detect-lang", logger)
    return ok


def _translate_service_reachable(logger: logging.Logger) -> bool:
    """Quick TCP check of TRANSLATE_SERVICE_URL (from translation/.env). If
    the service is down every row would burn the client's 5s+20s retry
    backoff, so a big backlog (e.g. baidu_images) would stall the cycle for
    hours - skip translation instead and let the next cycle try again."""
    try:
        from dotenv import dotenv_values
        url = (dotenv_values(TRANSLATION_DIR / ".env").get("TRANSLATE_SERVICE_URL")
               or os.getenv("TRANSLATE_SERVICE_URL") or "http://localhost:8048")
    except Exception:
        url = os.getenv("TRANSLATE_SERVICE_URL") or "http://localhost:8048"
    u = urlparse(url)
    host, port = u.hostname, u.port or (443 if u.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=5):
            return True
    except OSError as exc:
        logger.error(
            "[translate] Translate service %s is unreachable (%s) - skipping translation "
            "this cycle (language detection already ran). Start the service / fix "
            "TRANSLATE_SERVICE_URL in translation/.env.", url, exc,
        )
        return False


def run_translation_pipeline(logger: logging.Logger = None) -> tuple:
    """Runs language detection first (translation/run.py's row-selection
    query depends on the `language` column it sets), then translates every
    non-target-language text column (across all DB tables) into
    TARGET_LANG, writing translated_<col> columns. Returns (ok, rows_translated):
    ok is True only if both steps succeed (exit 0 each); rows_translated is
    the total row count from translation/run.py's own per-table summary
    lines (0 if language detection failed before run.py even started).
    """
    if logger is None:
        logger = _build_logger()

    if not run_language_detection(logger):
        logger.error(
            "[translate] Skipping run.py - language detection failed, so the "
            "`language` column translation filters on would be stale/missing."
        )
        return False, 0

    if not _translate_service_reachable(logger):
        return False, 0

    cap_minutes = float(os.getenv("TRANSLATION_MAX_MINUTES", "30"))
    return _run_subprocess_stage(
        "run.py", "translate", logger, count_pattern=_TRANSLATED_ROW_RE,
        timeout_seconds=cap_minutes * 60,
    )


def main():
    logger = _build_logger()
    ok, rows_translated = run_translation_pipeline(logger)
    logger.info("Translated %d row(s) total.", rows_translated)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
