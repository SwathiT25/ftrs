"""Logging filters: keep the log files small and useful.

``RepeatFilter`` lets the first few occurrences of a message through and then suppresses look-alikes (same logger, same text
once numbers/ids are masked) for a while, finishing with one "(+N similar messages suppressed)" line. A flapping NAS mount
or a bad file used to write thousands of near-identical lines per start.
"""
from __future__ import annotations

import logging
import re
import threading
import time

_MASK = re.compile(r"[0-9a-f]{8,}|\d+")


class RepeatFilter(logging.Filter):
    def __init__(self, burst: int = 3, window_seconds: float = 600.0, max_keys: int = 2000):
        super().__init__()
        self.burst, self.window, self.max_keys = burst, window_seconds, max_keys
        self._seen: dict[tuple, list] = {}
        self._lock = threading.Lock()

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.ERROR and record.exc_info:      # real errors with a traceback are always kept
            return True
        try:
            text = record.getMessage()
        except Exception:
            return True
        key = (record.name, record.levelno, _MASK.sub("#", text)[:80])
        now = time.monotonic()
        with self._lock:
            slot = self._seen.get(key)
            if slot is None or now - slot[0] > self.window:
                suppressed = slot[2] if slot else 0
                if len(self._seen) >= self.max_keys:
                    self._seen.clear()
                self._seen[key] = [now, 1, 0]
                if suppressed:
                    record.msg = f"{text} (+{suppressed} similar messages suppressed)"
                    record.args = ()
                return True
            slot[1] += 1
            if slot[1] <= self.burst:
                return True
            slot[2] += 1
            return False
