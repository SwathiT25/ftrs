"""Process-wide advisory lock preventing two invocations of main() from
running concurrently and racing on output/output.jsonl and
output/batch_state.json (e.g. a manual run overlapping a scheduled one, or
two scheduler processes started by mistake).

Windows-only (uses msvcrt), matching this project's existing platform
assumption (see the tzdata/UTF-8-console handling elsewhere). The lock is
OS-level: if the process holding it crashes or is killed, Windows releases
it automatically when the process's file handles close — there is no stale
lock file to detect or clean up manually.
"""

import os
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:                                   # Linux/macOS: same non-blocking 1-byte lock via flock
    import fcntl

    class msvcrt:                       # minimal stand-in used only by this module
        LK_UNLCK, LK_NBLCK = 0, 2

        @staticmethod
        def locking(fd, mode, nbytes):
            if mode == msvcrt.LK_UNLCK:
                fcntl.flock(fd, fcntl.LOCK_UN)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


class LockAcquisitionError(Exception):
    pass


class ProcessLock:
    """Non-blocking exclusive lock on a small file, held for the lifetime of
    a `with` block. Raises LockAcquisitionError immediately if another
    process already holds it, rather than waiting.
    """

    def __init__(self, lock_path):
        self.path = Path(lock_path)
        self._file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists() or self.path.stat().st_size == 0:
            self.path.write_bytes(b"0")

        self._file = open(self.path, "r+b")
        self._file.seek(0)
        try:
            msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as e:
            self._file.close()
            self._file = None
            raise LockAcquisitionError(
                f"Could not acquire lock at {self.path} — another instance is already running."
            ) from e
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._file is not None:
            self._file.seek(0)
            try:
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                self._file.close()
                self._file = None
        return False
