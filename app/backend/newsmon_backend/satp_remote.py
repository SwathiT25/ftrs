"""satp_remote.py - read the SATP log from the SATP server's HTTP endpoint.

SATP_LOG_URL  e.g. http://192.168.200.15:8765/logs?lines=5000
SATP_HEALTH_URL (optional) e.g. http://192.168.200.15:8765/health
The log text is saved to SATP_LOG_DIR/satp_live.log (atomic write) so the existing parser is
unchanged. If the URL cannot be reached, the last good copy stays in place and the dashboard
shows it getting older (it never invents data)."""
import logging
import os
import threading
import time
from pathlib import Path

import requests

log = logging.getLogger("satp_remote")
_STATE = {"last_ok": None, "last_error": None, "last_attempt": 0.0}
_LOCK = threading.Lock()
_RETRY_AFTER_FAILURE = 60  # seconds


def refresh(url, dest_dir, timeout=4):
    """Download the log from url. Returns True when a fresh copy was saved."""
    if _STATE["last_error"] and time.time() - _STATE["last_attempt"] < _RETRY_AFTER_FAILURE:
        return False  # recently failed: keep serving the last good copy
    if not _LOCK.acquire(blocking=False):
        return False  # another request is already fetching
    _STATE["last_attempt"] = time.time()
    try:
        r = requests.get(url, timeout=timeout)
        r.raise_for_status()
        text = r.text
        if not text.strip():
            raise ValueError("endpoint returned an empty log")
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        tmp = dest / "satp_live.log.tmp"
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, dest / "satp_live.log")
        _STATE["last_ok"] = time.time()
        _STATE["last_error"] = None
        return True
    except Exception as exc:  # network down, 5xx, empty body ...
        _STATE["last_error"] = f"{type(exc).__name__}: {exc}"
        log.warning("SATP log endpoint not reachable (%s): %s", url, _STATE["last_error"][:120])
        return False
    finally:
        _LOCK.release()


def health(url, timeout=5):
    """Call the SATP server /health. Returns {"reachable": bool, "detail": ...}."""
    try:
        r = requests.get(url, timeout=timeout)
        try:
            detail = r.json()
        except ValueError:
            detail = r.text.strip()[:200]
        return {"reachable": r.ok, "detail": detail}
    except Exception as exc:
        return {"reachable": False, "detail": f"{type(exc).__name__}: {exc}"}


def state():
    return dict(_STATE)
