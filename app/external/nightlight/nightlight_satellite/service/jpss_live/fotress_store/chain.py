"""What happens AFTER a download, by itself: process the night(s), copy them to the NAS convention folder, register them in the database.

  1. process  `tools/process_new_data.py <nights> --allow-no-cloud` (memory-capped and low priority, like the daily cycle runs it)
  2. copy     the new nights to the convention folder (`sync.apply`, only those nights, never overwriting)
  3. register the nights in `nightlight.duckdb` (`index.index_outputs`)
Steps 2 and 3 run even when step 1 failed (whatever exists is registered); the result says what failed. On only when JPSS_STORE=fotress and JPSS_PROCESS_AFTER_DOWNLOAD=1 (`enabled()`)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any, Callable, Optional

from . import downloader, index, sync


def enabled() -> bool:
    return os.environ.get("JPSS_STORE", "").strip().lower() == "fotress" and os.environ.get("JPSS_PROCESS_AFTER_DOWNLOAD", "").strip() == "1"


def nights_from_cmd(cmd: list[str]) -> list[str]:
    """The nights a download command (`... download_cli --start D [--end D] | --latest ...`) covers, as YYYY-MM-DD."""
    def val(flag: str) -> Optional[str]:
        return cmd[cmd.index(flag) + 1] if flag in cmd and cmd.index(flag) + 1 < len(cmd) else None
    return [str(n) for n in downloader.parse_nights(val("--start"), val("--end"), "--latest" in cmd or "--start" not in cmd)]


def _capped(cmd: list[str], mem: str = "8G") -> list[str]:
    pre: list[str] = []
    if shutil.which("systemd-run"):
        pre += ["systemd-run", "--user", "--scope", "--quiet", "-p", f"MemoryMax={mem}", "-p", "MemorySwapMax=0"]
    if shutil.which("nice"):
        pre += ["nice", "-n", "15"]
    if shutil.which("ionice"):
        pre += ["ionice", "-c3"]
    return pre + cmd


def process_command(nights: list[str], project_root: Path, python: str = sys.executable) -> list[str]:
    return [python, str(Path(project_root) / "tools" / "process_new_data.py"), *nights, "--allow-no-cloud"]


def run(nights: list[str], say: Callable[[str], None], project_root: Optional[Path] = None, python: str = sys.executable, popen: Callable[..., Any] = subprocess.Popen) -> dict[str, Any]:
    """Process, copy, register. Returns {nights, processed: bool, exit_code, copied, registered, errors}."""
    root = Path(project_root or os.environ.get("JPSS_PROJECT_ROOT", Path(__file__).resolve().parents[3]))
    outputs = root / "outputs"
    result: dict[str, Any] = {"nights": nights, "processed": False, "exit_code": None, "copied": [], "registered": [], "errors": []}
    env = dict(os.environ)
    env.update({"PYTHONUNBUFFERED": "1", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "JPSS_HEAVY_CONCURRENCY": "1", "ADAPT_MAX_WORKERS": "2", "JPSS_WORKERS": "2", "GDAL_CACHEMAX": "256"})
    env["PYTHONPATH"] = str(root / "service") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    cmd = _capped(process_command(nights, root, python))
    say(f"[CHAIN] processing {', '.join(nights)}: {' '.join(cmd)}")
    try:
        proc = popen(cmd, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        if proc.stdout:
            for line in iter(proc.stdout.readline, ""):
                if line.strip():
                    say(f"[PROCESS] {line.strip()}")
        proc.wait()
        result["exit_code"] = proc.returncode
        result["processed"] = proc.returncode == 0
        if proc.returncode != 0:
            result["errors"].append(f"processing exited with code {proc.returncode}")
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"processing could not start: {type(exc).__name__}: {str(exc)[:120]}")
    say(f"[CHAIN] processing {'finished' if result['processed'] else 'FAILED'}; copying to the NAS convention folder and registering")
    try:
        conv = index.convention_root()
        if conv is not None:
            done = sync.apply(outputs, conv, days=set(nights))
            result["copied"], result["errors"] = done["copied"], result["errors"] + done["errors"]
            say(f"[NIGHT-STORE] copied to {conv}: {done['copied'] or 'nothing missing'}")
        reg = index.index_outputs(outputs)
        result["registered"], result["errors"] = reg["registered"], result["errors"] + reg["errors"]
        say(f"[NIGHT-STORE] database: {len(reg['registered'])} night(s) registered {reg['registered'][-4:]}, {reg['skipped']} unchanged")
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"night store: {type(exc).__name__}: {str(exc)[:120]}")
        say(f"[NIGHT-STORE] failed: {result['errors'][-1]}")
    return result


def main(argv: "list[str] | None" = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Process the given nights, copy them to the NAS convention folder, and register them (the same chain that follows a download).")
    ap.add_argument("nights", nargs="+", help="YYYY-MM-DD")
    a = ap.parse_args(argv)
    for n in a.nights:
        date.fromisoformat(n)
    r = run(a.nights, lambda m: print(m, flush=True))
    print(r)
    return 0 if r["processed"] and not r["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
