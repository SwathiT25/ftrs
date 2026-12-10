"""The version history of ONE OpenStreetMap object, on request: who changed what, version by version, with the tags before and after each change and how far a point moved.

Asked by the GeoInt screen when a person opens a change (the backend proxies it; this container is the only part that talks to OpenStreetMap). The whole history is read as a
stream. An object whose history is too large to read (a border relation edited a thousand times can be over 100 MB) is answered from its most recent versions only, fetched one by
one, and the answer says so. Answers are kept for a few minutes so clicking around does not hit the public server again.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any, Optional

from ..infrastructure.egress import Egress, ResponseTooLarge
from .osm_overpass import COMMENT_BATCH, diff_tags, haversine_m, parse_changeset_comments, parse_history

KINDS = ("node", "way", "relation")
RECENT_WHEN_TOO_LARGE = 25            # versions fetched one by one when the whole history cannot be read
CACHE_SECONDS = 600
CACHE_ENTRIES = 64
_cache: "OrderedDict[tuple, tuple[float, dict[str, Any]]]" = OrderedDict()
_lock = threading.Lock()


class BadObject(ValueError):
    pass


def check(kind: str, osm_id: Any) -> "tuple[str, int]":
    if kind not in KINDS:
        raise BadObject("kind must be node, way or relation")
    try:
        n = int(osm_id)
    except (TypeError, ValueError) as exc:
        raise BadObject("an OSM id is a whole number") from exc
    if not 0 < n < 10**13:
        raise BadObject("an OSM id is a positive whole number")
    return kind, n


def _versions(egress: Egress, api: str, kind: str, osm_id: int, limit: int, max_bytes: int) -> "tuple[list[dict[str, Any]], str, Optional[int]]":
    """(versions oldest first, mode, total versions known). mode is 'full' or 'recent'."""
    try:
        vs = parse_history(egress.get(f"{api}/{kind}/{osm_id}/history", max_bytes=max_bytes), kind)
        return vs, "full", len(vs)
    except ResponseTooLarge:
        current = parse_history(egress.get(f"{api}/{kind}/{osm_id}", max_bytes=max_bytes), kind)
        if not current:
            return [], "recent", None
        top = current[-1]["v"]
        got = list(current)
        for v in range(top - 1, max(0, top - RECENT_WHEN_TOO_LARGE), -1):
            one = parse_history(egress.get(f"{api}/{kind}/{osm_id}/{v}", max_bytes=max_bytes), kind)
            got.extend(one)
        got.sort(key=lambda x: x["v"])
        return got, "recent", top


def object_history(egress: Egress, api: str, kind: str, osm_id: Any, limit: int = 60, max_bytes: int = 160 * 1024 * 1024, now: Optional[float] = None) -> dict[str, Any]:
    kind, osm_id = check(kind, osm_id)
    limit = max(1, min(int(limit), 200))
    key = (kind, osm_id, limit)
    t = now if now is not None else time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and t - hit[0] < CACHE_SECONDS:
            _cache.move_to_end(key)
            return hit[1]
    versions, mode, total = _versions(egress, api.rstrip("/"), kind, osm_id, limit, max_bytes)
    if total is None:
        total = versions[-1]["v"] if versions else 0
    shown = versions[-limit:]
    start = len(versions) - len(shown)
    comments: dict[str, str] = {}
    ids = sorted({v["cs"] for v in shown if v["cs"]})
    for i in range(0, len(ids), COMMENT_BATCH):
        try:
            comments.update(parse_changeset_comments(egress.get(f"{api.rstrip('/')}/changesets", params={"changesets": ",".join(ids[i:i + COMMENT_BATCH])})))
        except Exception:  # noqa: BLE001 - a comment we could not read stays empty; the history itself is still answered
            break
    out = []
    for j, v in enumerate(shown):
        prev = versions[start + j - 1] if start + j > 0 else None
        disp = None
        if kind == "node" and prev and None not in (prev["lat"], prev["lon"], v["lat"], v["lon"]):
            disp = round(haversine_m(prev["lat"], prev["lon"], v["lat"], v["lon"]), 1)
        out.append({"v": v["v"], "ts": v["ts"], "user": v["u"], "uid": v["uid"], "changeset": v["cs"], "comment": comments.get(v["cs"], ""), "visible": v.get("visible", True),
                    "lat": v["lat"], "lon": v["lon"], "tags": v["tags"], "changes": diff_tags(prev["tags"] if prev else {}, v["tags"]) if prev else [],
                    "has_previous": prev is not None, "displacement_m": disp})
    result = {"kind": kind, "osm_id": osm_id, "current_version": versions[-1]["v"] if versions else 0, "total_versions": total, "shown": len(out), "mode": mode,
              "truncated": len(out) < total, "versions": out}
    with _lock:
        _cache[key] = (t, result)
        while len(_cache) > CACHE_ENTRIES:
            _cache.popitem(last=False)
    return result
