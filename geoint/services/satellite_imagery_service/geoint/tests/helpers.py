"""Shared test helpers."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any


def probe(code: str, env: dict[str, str] | None = None, timeout: int = 180) -> Any:
    """Run ``code`` in a fresh interpreter (module-level app construction is per-process).

    The snippet must ``print(json.dumps(...))`` as its last line; the parsed value is returned.
    """
    full_env = dict(os.environ)
    full_env.update(env or {})
    proc = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        capture_output=True, text=True, env=full_env, timeout=timeout,
    )
    if proc.returncode != 0:
        raise AssertionError(f"probe failed ({proc.returncode}):\n{proc.stderr[-3000:]}")
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


BASELINE_ROUTES = Path(__file__).parent / "data" / "route_inventory_baseline.json"


def baseline_route_pairs() -> set[tuple[str, str]]:
    return {(r["method"], r["path"]) for r in json.loads(BASELINE_ROUTES.read_text())}
