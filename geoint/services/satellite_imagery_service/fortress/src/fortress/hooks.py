"""Customer hooks (all optional; the engines call them when present)."""
from __future__ import annotations

from typing import Any, Mapping


class FortressHooks:
    def on_alert_created(self, alert: Mapping[str, Any]) -> None:  # pragma: no cover - intentionally empty
        return None

    def on_scan_completed(self, run: Mapping[str, Any]) -> None:  # pragma: no cover - intentionally empty
        return None
