"""
Central logging setup for the whole project.

Every module gets its logger via `logging.getLogger(__name__)` as usual -
this module's job is just to configure the ROOT logger once, at startup,
so every one of those module loggers ends up writing to the same two
places: the console (like the old print() calls did) and ONE log file
for the entire run.

Previously nothing in this project used the `logging` module at all -
every "[INFO]"/"[WARN]"/"[ERROR]" line was a bare print(), which meant
none of it was ever saved anywhere. If a run failed overnight or the
terminal scrolled past, that output was gone.

Log file naming: each run gets its own timestamped file under logs/
(e.g. logs/yars_run_20260715_091500.log) rather than one single file that
grows forever and gets overwritten/appended-to across unrelated runs -
but within a run, EVERYTHING (every keyword, every warning, every error,
the final summary) goes into that one file, which is what "store all
information" means here. logs/latest.log is also written on every run as
a plain copy of the same content, so you don't have to hunt for the
timestamped filename if you just want the most recent run.
"""
import logging
import os
from datetime import datetime

LOG_DIR = "logs"


def setup_logging(level=logging.INFO) -> tuple[logging.Logger, str]:
    """
    Call this ONCE, at the very start of main(). Returns (logger, log_file_path).

    Safe to import and call setup_logging() again in future entry points
    (e.g. an API server) without duplicating handlers - it clears any
    handlers a previous call added to the root logger first.
    """
    os.makedirs(LOG_DIR, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = os.path.join(LOG_DIR, f"yars_run_{timestamp}.log")
    latest_file = os.path.join(LOG_DIR, "latest.log")

    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(fmt)
    root.addHandler(console_handler)

    file_handler = logging.FileHandler(log_file, mode="w", encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    # latest.log mirrors the same content at the same path every run, for
    # convenience - the timestamped file above is still the permanent record.
    latest_handler = logging.FileHandler(latest_file, mode="w", encoding="utf-8")
    latest_handler.setFormatter(fmt)
    root.addHandler(latest_handler)

    logger = logging.getLogger("yars")
    logger.info("Logging initialized - full run log: %s", log_file)
    return logger, log_file
