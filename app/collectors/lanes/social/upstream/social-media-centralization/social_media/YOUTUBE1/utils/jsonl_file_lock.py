"""
Minimal cross-process advisory lock for coordinating writes to a shared
JSONL file between keywordScraper_v4.py and channel_monitor_v4.py (both
append new video/comment rows) and video_enricher_v4.py (reads +
rewrites the same day's videos file to merge in enrichment columns).
All three run on their own schedules and can overlap, so writes to the
same youtube_videos_<date>.jsonl / youtube_comments_<date>.jsonl files
need to serialize against each other or a full-file rewrite/append can
clobber a concurrent write from one of the others.

No third-party dependency (filelock) is installed in this environment,
so this implements the same exclusive-create-file pattern by hand.
"""

import os
import time


def acquire(lock_path, timeout=60, stale_after=300, poll_interval=0.2):
    """
    Block until an exclusive lock file at `lock_path` can be created.

    Steals the lock if it's older than `stale_after` seconds (assumes
    the process that created it crashed/died without releasing it).
    Raises TimeoutError if the lock can't be acquired within `timeout`
    seconds of active contention from a live holder.
    """
    deadline = time.monotonic() + timeout

    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return
        except FileExistsError:
            try:
                age = time.time() - os.path.getmtime(lock_path)
                if age > stale_after:
                    os.remove(lock_path)
                    continue
            except OSError:
                # Lock file vanished between the exists-check and here;
                # someone else released it, just retry immediately.
                continue

            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Could not acquire lock {lock_path} within {timeout}s"
                )

            time.sleep(poll_interval)


def release(lock_path):
    try:
        os.remove(lock_path)
    except OSError:
        pass


class file_lock:
    """Context manager: `with file_lock(path): ...`"""

    def __init__(self, lock_path, timeout=60, stale_after=300):
        self.lock_path = lock_path
        self.timeout = timeout
        self.stale_after = stale_after

    def __enter__(self):
        acquire(self.lock_path, timeout=self.timeout, stale_after=self.stale_after)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        release(self.lock_path)
        return False
