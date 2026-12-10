"""Run one pipeline command as a child process: log file, line callback, polite priority, stop on request. Standard library only.

Same behaviour as `AutoPipelineManager._run_subprocess` / `low_priority` in the application's auto_pipeline.py (nice 15, ionice idle, optional memory cap), reduced to what the two worker
services need.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional, Sequence

# one thread per numeric library + few workers: a processing job must not saturate the server (same values as auto_pipeline.LOW_ENV)
LOW_ENV = {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1", "POLARS_MAX_THREADS": "1",
           "JPSS_HEAVY_CONCURRENCY": "1", "ADAPT_MAX_WORKERS": "2", "JPSS_WORKERS": "2", "GDAL_CACHEMAX": "256"}


def low_priority(cmd: Sequence[str], mem: Optional[str] = None) -> list[str]:
    pre: list[str] = []
    if mem and shutil.which("systemd-run"):
        pre += ["systemd-run", "--user", "--scope", "--quiet", "-p", f"MemoryMax={mem}", "-p", "MemorySwapMax=0"]
    if shutil.which("nice"):
        pre += ["nice", "-n", "15"]
    if shutil.which("ionice"):
        pre += ["ionice", "-c3"]
    return pre + list(cmd)


def run_cmd(cmd: Sequence[str], cwd: Path, env: dict[str, str], log_path: Path, *, on_line: Optional[Callable[[str], None]] = None, stop: Optional[threading.Event] = None,
            low: bool = False, mem: Optional[str] = None, kill_after_s: float = 15.0) -> int:
    """Returns the exit code, or -15 when stopped. Output goes to `log_path` (appended) and, line by line, to `on_line`."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    full = low_priority(cmd, mem) if low else list(cmd)
    with log_path.open("a", encoding="utf-8", errors="replace") as log:
        log.write(f"$ {' '.join(full)}\n")
        proc = subprocess.Popen(full, cwd=str(cwd), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1, start_new_session=True)
        stopped = {"v": False}

        def watch() -> None:
            while proc.poll() is None:
                if stop is not None and stop.wait(1.0):
                    stopped["v"] = True
                    _signal_group(proc, signal.SIGTERM)
                    try:
                        proc.wait(kill_after_s)
                    except subprocess.TimeoutExpired:
                        _signal_group(proc, signal.SIGKILL)
                    return
                if stop is None:
                    threading.Event().wait(1.0)

        t = threading.Thread(target=watch, daemon=True)
        t.start()
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip("\n")
            log.write(line + "\n")
            log.flush()
            if on_line:
                try:
                    on_line(line)
                except Exception:  # noqa: BLE001 - a bad callback must not kill the run
                    pass
        rc = proc.wait()
        t.join(timeout=2)
    return -15 if stopped["v"] else rc


def _signal_group(proc: "subprocess.Popen[str]", sig: int) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), sig)
    except (ProcessLookupError, PermissionError):
        pass
