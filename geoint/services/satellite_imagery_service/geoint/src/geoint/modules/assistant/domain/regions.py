"""Configurable geographic group aliases for analytics queries."""
from __future__ import annotations

import json
import os
from typing import Any, Optional

# These are broad query defaults, not AOI identities. Deployments can replace
# them with GEOINT_REGION_GROUPS_JSON when their monitored footprint differs.
_DEFAULT_GROUPS = {
    "eastern ladakh": {"min_lat": 32.0, "max_lat": 36.5, "min_lon": 76.0, "max_lon": 81.5},
    "ladakh": {"min_lat": 32.0, "max_lat": 36.5, "min_lon": 75.0, "max_lon": 81.5},
    "bhutan border regions": {"min_lat": 26.0, "max_lat": 30.5, "min_lon": 88.0, "max_lon": 92.5},
    "bhutan": {"min_lat": 26.0, "max_lat": 30.5, "min_lon": 88.0, "max_lon": 92.5},
}


def _groups() -> dict[str, dict[str, float]]:
    raw = os.environ.get("GEOINT_REGION_GROUPS_JSON")
    if not raw:
        return _DEFAULT_GROUPS
    try:
        parsed = json.loads(raw)
        return {str(key).strip().lower(): {str(k): float(v) for k, v in value.items()}
                for key, value in parsed.items() if isinstance(value, dict)}
    except (TypeError, ValueError, json.JSONDecodeError):
        return _DEFAULT_GROUPS


def resolve_region_group(name: Any) -> Optional[dict[str, float]]:
    value = " ".join(str(name or "").lower().replace("_", " ").split())
    groups = _groups()
    if value in groups:
        return groups[value]
    for alias, bbox in groups.items():
        if alias in value or value in alias:
            return bbox
    return None

