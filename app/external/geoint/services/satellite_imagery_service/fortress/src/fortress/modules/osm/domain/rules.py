"""What counts as a sensitive OpenStreetMap change. Pure functions, no I/O.

Ported from the standalone OSM border monitor and made explicit:
  sensitive_tag  a tag that carries a name, a border, an administrative level, a dispute claim, a military or barrier meaning was added, removed or changed
  displacement   a NODE moved more than 200 m between two versions (ways and relations have no per-version position, so they never trigger this)
  bulk_edit      one editor made 20 or more edits in one run inside one area
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Iterable, Optional

SENSITIVE_KEY = re.compile(
    r"^(name|name:[\w-]+|alt_name|int_name|boundary|place|admin_level|disputed[\w:.-]*|claimed_by[\w:.-]*|military[\w:.-]*|barrier[\w:.-]*|ISO3166[\w:.-]*)$")
DISPLACEMENT_M = 200.0
BULK_EDITS = 20

RULE_SENSITIVE, RULE_DISPLACEMENT, RULE_BULK, RULE_PIPELINE = "sensitive_tag", "displacement", "bulk_edit", "pipeline"
RULE_TITLE = {RULE_SENSITIVE: "sensitive tag change", RULE_DISPLACEMENT: "boundary/object displacement", RULE_BULK: "bulk edit", RULE_PIPELINE: "monitor problem"}
SEVERITY = {RULE_SENSITIVE: "high", RULE_DISPLACEMENT: "high", RULE_BULK: "medium", RULE_PIPELINE: "high"}


def sensitive_keys(changes: Iterable[dict[str, Any]]) -> list[str]:
    return sorted({str(c.get("key", "")) for c in changes if SENSITIVE_KEY.match(str(c.get("key", "")))})


def evaluate(edit: dict[str, Any], displacement_m: float = DISPLACEMENT_M) -> list[str]:
    """The rules one edit trips on its own (bulk edits are a property of a whole run, see `bulk_editors`)."""
    hits: list[str] = []
    if sensitive_keys(edit.get("changes") or []):
        hits.append(RULE_SENSITIVE)
    disp: Optional[float] = edit.get("displacement_m")
    if disp is not None and disp > displacement_m:
        hits.append(RULE_DISPLACEMENT)
    return hits


def bulk_editors(edits: Iterable[dict[str, Any]], threshold: int = BULK_EDITS) -> dict[str, int]:
    """{editor: count} for editors with at least `threshold` edits in this batch of one run and one area."""
    n = Counter(str(e.get("editor", "")) for e in edits if e.get("editor"))
    return {u: c for u, c in n.items() if c >= threshold}


def osm_url(kind: str, osm_id: int) -> str:
    return f"https://www.openstreetmap.org/{kind}/{int(osm_id)}"


class BadEdit(ValueError):
    pass


_KINDS = {"node", "way", "relation"}


def clean_edit(p: dict[str, Any]) -> dict[str, Any]:
    """Validate one delivered edit and return the fields that are stored. Raises BadEdit; the caller drops that unit and keeps the rest."""
    try:
        kind, osm_id, version = str(p["type"]), int(p["osm_id"]), int(p["version"])
        ts = str(p["ts"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BadEdit(f"missing or malformed field: {exc}") from exc
    if kind not in _KINDS or osm_id <= 0 or version <= 0 or len(ts) < 19:
        raise BadEdit("type/id/version/timestamp out of range")
    changes = [{"op": str(c.get("op", ""))[:8], "key": str(c.get("key", ""))[:200], "old": None if c.get("old") is None else str(c["old"])[:1000],
                "new": None if c.get("new") is None else str(c["new"])[:1000]} for c in (p.get("changes") or [])[:500] if isinstance(c, dict)]

    def num(name: str, lo: float, hi: float) -> Optional[float]:
        v = p.get(name)
        if v is None:
            return None
        try:
            f = float(v)
        except (TypeError, ValueError) as exc:
            raise BadEdit(f"{name} is not a number") from exc
        if not lo <= f <= hi:
            raise BadEdit(f"{name} out of range")
        return f

    out = {"type": kind, "osm_id": osm_id, "version": version, "ts": ts, "editor": str(p.get("editor", ""))[:200], "uid": str(p.get("uid", ""))[:40],
           "changeset": str(p.get("changeset", ""))[:40], "comment": str(p.get("comment", ""))[:2000], "name": str(p.get("name", ""))[:300],
           "lat": num("lat", -90, 90), "lon": num("lon", -180, 180), "tag_changes": str(p.get("tag_changes", ""))[:8000], "changes": changes,
           "displacement_m": num("displacement_m", 0, 20_100_000)}
    out["hits"] = evaluate(out)
    return out
