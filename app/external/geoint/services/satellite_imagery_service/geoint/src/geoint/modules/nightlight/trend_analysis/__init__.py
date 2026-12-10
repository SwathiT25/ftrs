"""Light history of a place: nightly points plus the change against the previous point. Pure."""
from __future__ import annotations

from typing import Any, Sequence

from ..anomaly_detection import change_percent


def series(points: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Points are stat rows ordered by date; adds `change_percent` against the previous observed night (None for the first)."""
    out, prev = [], None
    for p in points:
        row = dict(p)
        mean = p.get("mean")
        row["change_percent"] = change_percent(mean, prev) if (mean is not None and prev is not None) else None
        if mean is not None:
            prev = mean
        out.append(row)
    return out
