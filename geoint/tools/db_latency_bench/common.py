"""Shared pieces of the latency benchmark: timing, percentiles, the request sets (identical for every engine), and the result file."""
from __future__ import annotations

import json
import math
import statistics
import time
from pathlib import Path
from typing import Any, Callable


def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    k = (len(s) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] if lo == hi else s[lo] + (s[hi] - s[lo]) * (k - lo)


def summarize(ms: list[float]) -> dict[str, float]:
    return {"n": len(ms), "mean": statistics.fmean(ms) if ms else float("nan"), "p50": pct(ms, 50), "p95": pct(ms, 95), "p99": pct(ms, 99),
            "min": min(ms) if ms else float("nan"), "max": max(ms) if ms else float("nan")}


def timed(fn: Callable[[], Any]) -> tuple[float, Any]:
    t = time.perf_counter()
    out = fn()
    return (time.perf_counter() - t) * 1000.0, out


def run_series(fn: Callable[[Any], tuple[int, int]], items: list[Any], warmup: int = 5) -> dict[str, Any]:
    """Run ``fn(item)`` for every item (after a few untimed warm-up calls) and summarise the wall time. ``fn`` returns (payload bytes, rows/features)."""
    for it in items[:warmup]:
        fn(it)
    times, sizes, rows = [], [], []
    errors = 0
    first_error = ""
    for it in items:
        try:
            ms, (nbytes, n) = timed(lambda: fn(it))
        except Exception as exc:  # noqa: BLE001 - a failing request is a result, not a crash
            errors += 1
            first_error = first_error or f"{type(exc).__name__}: {str(exc)[:200]}"
            continue
        times.append(ms)
        sizes.append(nbytes)
        rows.append(n)
    out = summarize(times)
    out.update({"errors": errors, "avg_bytes": statistics.fmean(sizes) if sizes else 0, "avg_rows": statistics.fmean(rows) if rows else 0})
    if first_error:
        out["first_error"] = first_error
    return out


def load_samples(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text())


def save_results(path: str, data: dict[str, Any]) -> None:
    Path(path).write_text(json.dumps(data, indent=1, default=str))
