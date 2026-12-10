from __future__ import annotations

from dataclasses import dataclass


class BadStatus(ValueError):
    pass


@dataclass(frozen=True)
class UpdateStatus:
    run_id: int
    changes: int


def parse_status(unit: dict) -> UpdateStatus:
    try:
        p = unit["payload"]
        run_id, changes = int(p["run_id"]), int(p["changes"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BadStatus(f"malformed OSM status unit: {exc}") from exc
    if run_id < 0 or changes < 0 or unit.get("key") != f"osm-status:{run_id}":
        raise BadStatus("unit key does not match the run id, or negative counts")
    return UpdateStatus(run_id, changes)
