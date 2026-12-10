"""
backend/lxml_guard.py

One process-wide lock around every call into trafilatura / htmldate / lxml tree code.

Why (2026-12-03): the service aborted ~every day with glibc heap corruption. gdb on the
core dumps (2026-12-02, 2026-12-03) showed two threads inside lxml's libxml2
xmlCopyPropList -> xmlDictLookup at the same time (others waiting on lxml's parser lock);
older cores (11-23/26/30) also end in lxml/etree. libxml2's string dictionary is not safe
when many worker threads parse/copy trees concurrently, so memory gets corrupted and the
whole process (and the run) dies.  Serialising these calls removes the race.  Cost: page
extraction is one-at-a-time (tens of ms per page; the fetches stay parallel).

Kill switch (no code change): KS_LXML_GUARD=false in .env + restart.
"""
import os
import threading
from contextlib import contextmanager

_LOCK = threading.RLock()
_ENABLED = os.getenv("KS_LXML_GUARD", "true").strip().lower() not in ("0", "false", "no", "off")


@contextmanager
def lxml_guard():
    if not _ENABLED:
        yield
        return
    with _LOCK:
        yield
