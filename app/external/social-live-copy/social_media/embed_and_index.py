"""
embed_and_index.py
===================
Runs after ingest.py has inserted the day's scraped rows into shaktidb_social:
embeds any row still missing its `embedding` vector, then incrementally
updates the FAISS index with whatever just got embedded.

This does NOT reimplement the embedding/indexing logic - it drives the two
existing scripts in app/ingestion/ (embed_ingest.py, update_faiss_index.py)
as subprocesses, unmodified. Those scripts are maintained separately; this
file is only the glue that runs them in the right order at the right time
and folds their output into this framework's logging.

Order matters: update_faiss_index.py only picks up rows that already have an
embedding, so embed_ingest.py must finish (and commit) first.

Run as `python -m app.ingestion.<script>` (not `python app/ingestion/<script>.py`)
with cwd=SOCIAL_MEDIA_ROOT, because both scripts do `from app.config import ...`
/ `from app.models.platforms import ...` - that only resolves when `app` is
importable as a package from cwd, which -m guarantees and a bare script path
does not. cwd=SOCIAL_MEDIA_ROOT also puts app/config.py's own
load_dotenv(BASE_DIR / ".env") onto SOCIAL_MEDIA_ROOT/.env (PG_*, EMBEDDING_URL,
EMBEDDING_MODEL, EMBEDDING_DIM).

USAGE
-----
    python embed_and_index.py                  # embed, then update FAISS index
    python embed_and_index.py --skip-embed      # only update FAISS index
    python embed_and_index.py --skip-index      # only embed
"""
import argparse
import logging
import re
import subprocess
import sys
import time
from pathlib import Path

SOCIAL_MEDIA_ROOT = Path(__file__).resolve().parent
LOG_DIR = SOCIAL_MEDIA_ROOT / "logs"
LOG_PATH = LOG_DIR / "embed_and_index.log"

EMBED_MODULE = "app.ingestion.embed_ingest"
FAISS_UPDATE_MODULE = "app.ingestion.update_faiss_index"

# Matches embed_ingest.py's own final summary line, e.g.
# "DONE. Total newly embedded rows: 214".
_EMBEDDED_TOTAL_RE = re.compile(r"Total newly embedded rows:\s*(\d+)")


def _build_logger() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("embed_and_index")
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


def _run_stage(module: str, label: str, logger: logging.Logger, count_pattern=None) -> tuple:
    """Returns (ok, count): count is count_pattern's last captured group as
    an int (0 if count_pattern is None or never matches)."""
    logger.info("[%s] Starting python -m %s ...", label, module)
    start = time.perf_counter()
    proc = subprocess.Popen(
        [sys.executable, "-m", module],
        cwd=str(SOCIAL_MEDIA_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    count = 0
    for line in proc.stdout:
        logger.info("[%s] %s", label, line.rstrip())
        if count_pattern:
            m = count_pattern.search(line)
            if m:
                count = int(m.group(1))
    proc.wait()
    elapsed = time.perf_counter() - start

    if proc.returncode == 0:
        logger.info("[%s] Finished in %.1fs (exit 0).", label, elapsed)
        return True, count
    logger.error("[%s] Exited with code %s after %.1fs.", label, proc.returncode, elapsed)
    return False, count


def run_embedding_pipeline(
    logger: logging.Logger = None,
    skip_embed: bool = False,
    skip_index: bool = False,
) -> dict:
    """Embeds pending rows, then updates the FAISS index. Returns
    {"embed_ok": bool|None, "index_ok": bool|None, "vectors_generated": int}
    - None means that stage was skipped, not that it ran and passed.
    vectors_generated comes from embed_ingest.py's own "Total newly embedded
    rows: N" summary line (0 if skipped or never matched).
    """
    if logger is None:
        logger = _build_logger()

    result = {"embed_ok": None, "index_ok": None, "vectors_generated": 0}

    if skip_embed:
        logger.info("[embed] Skipped (--skip-embed).")
    else:
        result["embed_ok"], result["vectors_generated"] = _run_stage(
            EMBED_MODULE, "embed", logger, count_pattern=_EMBEDDED_TOTAL_RE
        )
        if not result["embed_ok"]:
            logger.warning(
                "[index] Embedding stage failed - running the FAISS update anyway "
                "so any rows embedded before the failure still get indexed."
            )

    if skip_index:
        logger.info("[index] Skipped (--skip-index).")
    else:
        result["index_ok"], _ = _run_stage(FAISS_UPDATE_MODULE, "index", logger)

    return result


def main():
    parser = argparse.ArgumentParser(
        description="Embed pending shaktidb_social rows and update the FAISS index."
    )
    parser.add_argument("--skip-embed", action="store_true", help="Only update the FAISS index.")
    parser.add_argument("--skip-index", action="store_true", help="Only embed pending rows.")
    args = parser.parse_args()

    logger = _build_logger()
    result = run_embedding_pipeline(logger, skip_embed=args.skip_embed, skip_index=args.skip_index)

    ok = all(v is not False for v in result.values())
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
