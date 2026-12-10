"""run_ner.py - NER stage for main12.py / main.py (runs AFTER translation).

Runs the ner_service worker once ("python -m ner_pipeline run --once"): it tags every new,
translated post with named entities and writes them to the row's `entities` jsonb column.
It is forward-only (only rows created on/after NER_SINCE) and restart-safe, so a time-capped
run just leaves the rest for the next cycle.

Settings (environment, all optional):
    NER_SERVICE_DIR      folder with ner_pipeline/ and its own .venv
                         (default <this folder>/ner_service)
    NER_SINCE            go-live cut-off, ISO timestamp (default 2026-11-25T00:00:00+05:30)
    NER_MAX_MINUTES      stop after this long (default 12); SIGTERM = finish the current batch, then exit
    RUN_NER_AUTOMATICALLY  set to 0/false to skip the stage

DB credentials come from db_env.ensure_db_env() (DB_*), mapped to PGHOST/... for the worker.
"""
from __future__ import annotations

import logging
import os
import re
import signal
import subprocess
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
NER_DIR = Path(os.getenv("NER_SERVICE_DIR", str(BASE_DIR / "ner_service")))
DEFAULT_SINCE = "2026-11-25T00:00:00+05:30"
_ROWS_RE = re.compile(r"ner\.worker:\s+\S+:\s+(\d+)\s+rows processed")


def _db_env() -> dict:
    """PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD from the shared DB settings (never logged)."""
    try:
        from db_env import ensure_db_env
        ensure_db_env()
    except Exception:
        pass
    pairs = (("PGHOST", "DB_HOST"), ("PGPORT", "DB_PORT"), ("PGDATABASE", "DB_NAME"),
             ("PGUSER", "DB_USER"), ("PGPASSWORD", "DB_PASSWORD"))
    out = {pg: (os.getenv(pg) or os.getenv(db)) for pg, db in pairs}
    return {k: v for k, v in out.items() if v}


def run_ner_stage(logger: logging.Logger | None = None) -> tuple[str, int]:
    """Returns (status, rows_tagged): status is SUCCESS, FAILED or SKIPPED."""
    log = logger or logging.getLogger("run_ner")
    if os.getenv("RUN_NER_AUTOMATICALLY", "1").strip().lower() in ("0", "false", "no", "off"):
        log.info("[ner] RUN_NER_AUTOMATICALLY is off - skipping NER.")
        return "SKIPPED", 0

    py = NER_DIR / ".venv" / "bin" / "python"
    if not py.is_file() or not (NER_DIR / "ner_pipeline").is_dir():
        log.error("[ner] NER service not found at %s (need ner_pipeline/ and .venv) - skipping.", NER_DIR)
        return "FAILED", 0

    env = dict(os.environ)
    env.update(_db_env())
    if not all(env.get(k) for k in ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD")):
        log.error("[ner] database settings (DB_*) not found - skipping.")
        return "FAILED", 0
    env.setdefault("NER_SINCE", DEFAULT_SINCE)
    env.setdefault("HF_HUB_OFFLINE", "1")          # model is cached; never block a cycle on the network
    env.setdefault("TOKENIZERS_PARALLELISM", "false")
    cap = float(os.getenv("NER_MAX_MINUTES", "12")) * 60

    log.info("[ner] tagging new posts with entities (since %s, cap %.0f min)...", env["NER_SINCE"], cap / 60)
    proc = subprocess.Popen(
        [str(py), "-m", "ner_pipeline", "run", "--once"], cwd=str(NER_DIR), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
        start_new_session=True,
    )
    rows = 0

    def _pump():
        nonlocal rows
        for line in proc.stdout:
            line = line.rstrip()
            if not line or "httpx" in line:
                continue
            m = _ROWS_RE.search(line)
            if m:
                rows += int(m.group(1))
            log.info("[ner] %s", line[:300])

    t = threading.Thread(target=_pump, daemon=True)
    t.start()
    timed_out = False
    try:
        proc.wait(timeout=cap)
    except subprocess.TimeoutExpired:
        timed_out = True
        log.warning("[ner] %.0f-min cap reached - asking the worker to finish its batch (rest runs next cycle).", cap / 60)
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=120)
        except Exception:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                pass
            proc.wait()
    t.join(timeout=5)

    ok = timed_out or proc.returncode == 0
    log.info("[ner] finished. rows_tagged=%d status=%s%s", rows, "SUCCESS" if ok else "FAILED",
             " (hit time cap)" if timed_out else "")
    return ("SUCCESS" if ok else "FAILED"), rows
