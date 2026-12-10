"""Overpass monitor source: what changed on OpenStreetMap inside the watched areas, version by version.

Ported from the standalone OSM border monitor (same Overpass + history method, proven on real data) with these changes:
 - the areas are given at run time (geofences drawn in the app, or an OSM relation id), not hard-coded;
 - a drawn area is queried by its bounding box and then filtered exactly by the shape (no huge `poly:` query);
 - the displacement of a NODE is measured per version from the coordinates OSM stores in each version (the old code measured one number
   per object and copied it to every version); ways and relations have no per-version position, so they get no displacement;
 - changeset comments are fetched in batches of 100, not one request per changeset;
 - all internet access goes through `Egress` (allow-list, pacing, size cap, bounded retries);
 - this module only COLLECTS. What counts as sensitive, and the alerts, belong to the owner (Fortress `osm`).
"""
from __future__ import annotations

import io
import logging
import math
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional

from ..infrastructure.egress import Egress, EgressFailed, ResponseTooLarge

logger = logging.getLogger("ingestion_service.osm")
ISO = "%Y-%m-%dT%H:%M:%SZ"
COMMENT_BATCH = 100


def iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime(ISO)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


# ---------------------------------------------------------------------------------------------------------------- geometry
def _ring_has(ring: "list[list[float]]", x: float, y: float) -> bool:
    inside, j = False, len(ring) - 1
    for i in range(len(ring)):
        xi, yi, xj, yj = ring[i][0], ring[i][1], ring[j][0], ring[j][1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _polygon_has(rings: "list[list[list[float]]]", x: float, y: float) -> bool:
    return bool(rings) and _ring_has(rings[0], x, y) and not any(_ring_has(h, x, y) for h in rings[1:])


def geometry_contains(geometry: "dict[str, Any] | None", lon: float, lat: float) -> bool:
    """Point-in-shape for a GeoJSON Polygon / MultiPolygon (holes respected). No geometry means 'no shape filter' (the whole query area)."""
    if not geometry:
        return True
    t, c = geometry.get("type"), geometry.get("coordinates") or []
    if t == "Polygon":
        return _polygon_has(c, lon, lat)
    if t == "MultiPolygon":
        return any(_polygon_has(p, lon, lat) for p in c)
    return False


def valid_coord(lat: Any, lon: Any) -> bool:
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(la) and math.isfinite(lo)):
        return False
    if not (-90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0):
        return False
    return not (la == 0.0 and lo == 0.0)


def point_in_area(area: "dict[str, Any]", lat: Any, lon: Any, tol: float = 0.0005) -> bool:
    """Verify a coordinate lies inside the watched area's bounding box and polygon (when Polygon/MultiPolygon is known)."""
    if not valid_coord(lat, lon):
        return False
    la, lo = float(lat), float(lon)
    bb = area.get("bbox")
    if bb and not (float(bb[0]) - tol <= la <= float(bb[2]) + tol and float(bb[1]) - tol <= lo <= float(bb[3]) + tol):
        return False
    geom = area.get("geometry")
    if geom and geom.get("type") in ("Polygon", "MultiPolygon"):
        return geometry_contains(geom, lo, la)
    return True


def bbox_of(geometry: "dict[str, Any]") -> "tuple[float, float, float, float]":
    """(south, west, north, east) of a GeoJSON geometry."""
    xs: list[float] = []
    ys: list[float] = []

    def walk(c: Any) -> None:
        if c and isinstance(c[0], (int, float)):
            xs.append(float(c[0])); ys.append(float(c[1]))
        else:
            for i in c:
                walk(i)
    walk(geometry.get("coordinates", []))
    if not xs:
        raise ValueError("geometry has no coordinates")
    return (min(ys), min(xs), max(ys), max(xs))


# ---------------------------------------------------------------------------------------------------------------- tags
def diff_tags(old: "dict[str, str]", new: "dict[str, str]") -> "list[dict[str, Optional[str]]]":
    out: list[dict[str, Optional[str]]] = []
    for k in sorted(set(old) | set(new)):
        if k not in old:
            out.append({"op": "ADDED", "key": k, "old": None, "new": new[k]})
        elif k not in new:
            out.append({"op": "REMOVED", "key": k, "old": old[k], "new": None})
        elif old[k] != new[k]:
            out.append({"op": "CHANGED", "key": k, "old": old[k], "new": new[k]})
    return out


def changes_text(changes: "list[dict[str, Optional[str]]]", fallback: str = "NO TAG CHANGES") -> str:
    parts = []
    for c in changes:
        if c["op"] == "ADDED":
            parts.append(f"ADDED {c['key']}={c['new']}")
        elif c["op"] == "REMOVED":
            parts.append(f"REMOVED {c['key']}={c['old']}")
        else:
            parts.append(f"CHANGED {c['key']}: '{c['old']}' -> '{c['new']}'")
    return " | ".join(parts) or fallback


# ---------------------------------------------------------------------------------------------------------------- queries
def overpass_query(area: "dict[str, Any]", since: str) -> str:
    """Everything edited after `since` in one area: a relation's own area, or the bounding box of a drawn shape."""
    if area.get("relation_id"):
        return (f'[out:json][timeout:900];relation({int(area["relation_id"])});map_to_area->.a;'
                f'(node(area.a)(newer:"{since}");way(area.a)(newer:"{since}");relation(area.a)(newer:"{since}"););out meta center;')
    s, w, n, e = (float(x) for x in area["bbox"])
    box = f"{s:.6f},{w:.6f},{n:.6f},{e:.6f}"
    return (f'[out:json][timeout:900];(node({box})(newer:"{since}");way({box})(newer:"{since}");'
            f'relation({box})(newer:"{since}"););out meta center;')


def parse_history(xml: bytes, kind: str) -> "list[dict[str, Any]]":
    """The versions of one object, read as a STREAM: a border relation can have a thousand versions of a thousand members each (120 MB of XML), and a parsed tree of that
    needs over a gigabyte. Only the attributes and tags of each version are kept; the member and node lists are dropped as they go by."""
    out: list[dict[str, Any]] = []
    for _event, o in ET.iterparse(io.BytesIO(xml), events=("end",)):
        if o.tag == kind:
            lat, lon = o.get("lat"), o.get("lon")
            out.append({"v": int(o.get("version", "0")), "ts": o.get("timestamp", ""), "u": o.get("user", ""), "uid": o.get("uid", ""),
                        "cs": o.get("changeset", ""), "lat": float(lat) if lat else None, "lon": float(lon) if lon else None,
                        "tags": {t.get("k", ""): t.get("v", "") for t in o.findall("tag")}})
            out[-1]["visible"] = o.get("visible", "true") != "false"
            o.clear()
        elif o.tag in ("nd", "member"):
            o.clear()
    return out


def parse_changeset_comments(xml: bytes) -> "dict[str, str]":
    out: dict[str, str] = {}
    for cs in ET.fromstring(xml).iter("changeset"):
        out[cs.get("id", "")] = next((t.get("v", "") for t in cs.findall("tag") if t.get("k") == "comment"), "")
    return out


def element_point(el: "dict[str, Any]") -> "tuple[Optional[float], Optional[float]]":
    if el.get("type") == "node":
        return el.get("lat"), el.get("lon")
    c = el.get("center") or {}
    return c.get("lat"), c.get("lon")


class HistoryBudgetExceeded(EgressFailed):
    """Raised once the per-run OSM history request cap is reached."""


# ---------------------------------------------------------------------------------------------------------------- the source
class OverpassSource:
    """`fetch_changes(areas, since, cutoff)` -> one record per edited version, tagged with the ids of the areas it falls in."""

    def __init__(self, egress: Egress, overpass_url: "str | list[str]", osm_api_url: str, max_history_calls: int = 4000, history_max_bytes: int = 160 * 1024 * 1024):
        self.egress, self.osm_api, self.max_history = egress, osm_api_url.rstrip("/"), max_history_calls
        self.overpass_urls = [overpass_url] if isinstance(overpass_url, str) else list(overpass_url)
        self.overpass_url = self.overpass_urls[0]
        self.history_max_bytes = history_max_bytes
        self.history_calls = 0
        self._comments: dict[str, str] = {}
        self.too_large: list[str] = []

    # one area -> raw Overpass elements verified inside its shape / bounding box
    def _elements(self, area: "dict[str, Any]", since: str) -> "list[dict[str, Any]]":
        body = self.egress.post_any(self.overpass_urls, data={"data": overpass_query(area, since)})
        import json
        els = json.loads(body).get("elements", [])
        geom = area.get("geometry")
        has_poly = bool(geom and geom.get("type") in ("Polygon", "MultiPolygon"))
        bb = area.get("bbox")
        if not has_poly and not bb:
            return els
        keep = []
        for el in els:
            lat, lon = element_point(el)
            if lat is None or lon is None:
                continue
            if point_in_area(area, lat, lon):
                keep.append(el)
        return keep

    def _history(self, kind: str, osm_id: int) -> "list[dict[str, Any]]":
        if self.history_calls >= self.max_history:
            raise HistoryBudgetExceeded(f"history budget of {self.max_history} requests used up")
        self.history_calls += 1
        return parse_history(self.egress.get(f"{self.osm_api}/{kind}/{osm_id}/history", max_bytes=self.history_max_bytes), kind)

    COMMENT_BUDGET_S = 180.0       # comments are extras: they may never hold up a run (the edits themselves are what matter)

    def _load_comments(self, ids: "Iterable[str]", progress: "Optional[Callable[[str], None]]" = None) -> None:
        import time
        need = sorted({i for i in ids if i and i not in self._comments})
        t0, failures = time.monotonic(), 0
        for n, k in enumerate(range(0, len(need), COMMENT_BATCH), 1):
            if time.monotonic() - t0 > self.COMMENT_BUDGET_S or failures >= 3:
                logger.warning("osm comments: stopped after %d of %d changesets (time budget or repeated failures); the rest stay empty", k, len(need))
                break
            batch = need[k:k + COMMENT_BATCH]
            if progress:
                progress(f"reading changeset comments, {min(k + COMMENT_BATCH, len(need))} of {len(need)}")
            try:
                got = parse_changeset_comments(self.egress.get(f"{self.osm_api}/changesets", params={"changesets": ",".join(batch)}, attempts=2))
            except EgressFailed:
                got, failures = {}, failures + 1
            for i in batch:
                self._comments[i] = got.get(i, "")           # a comment we could not read stays empty; the edit is still stored

    supports_check = True          # `check` is called between areas and between objects so a cancelled / out-of-time run stops promptly

    @staticmethod
    def _snapshot_edit(el: "dict[str, Any]", area_ids: "list[str]", cutoff_s: str, note: str) -> "list[dict[str, Any]]":
        kind, osm_id = el["type"], int(el["id"])
        lat0, lon0 = element_point(el)
        ver = int(el.get("version", 1))
        return [{"type": kind, "osm_id": osm_id, "version": ver, "ts": el.get("timestamp", ""), "editor": el.get("user", ""), "uid": str(el.get("uid", "")),
                 "changeset": str(el.get("changeset", "")), "comment": "", "name": (el.get("tags") or {}).get("name", ""), "lat": lat0, "lon": lon0,
                 "tag_changes": note, "changes": [], "displacement_m": None, "area_ids": list(area_ids)}] if el.get("timestamp", "") >= cutoff_s else []

    def fetch_changes(self, areas: "list[dict[str, Any]]", since: datetime, cutoff: Optional[datetime] = None,
                      check: "Optional[Callable[[], None]]" = None, progress: "Optional[Callable[[str], None]]" = None) -> "tuple[list[dict[str, Any]], list[dict[str, Any]]]":
        """Returns (edits, per_area_results). One area failing never stops the others; its result carries the error."""
        check = check or (lambda: None)
        say = progress or (lambda _t, _f=None: None)
        per_object: dict[tuple[str, int], dict[str, Any]] = {}
        results: list[dict[str, Any]] = []
        for n, area in enumerate(areas, 1):
            check()
            say(f"asking Overpass about area {n} of {len(areas)} ({area.get('name', area['area_id'])})", 0.2 * (n - 1) / max(1, len(areas)))
            area_since = area.get("since") or since
            area_since_s = iso(area_since)
            area_cutoff_s = iso(area.get("since") or cutoff or since)
            res = {"area_id": area["area_id"], "ok": True, "found": 0, "error": ""}
            try:
                els = self._elements(area, area_since_s)
                res["found"] = len(els)
                for el in els:
                    slot = per_object.setdefault((el["type"], int(el["id"])), {"el": el, "areas": set(), "cutoffs": {}})
                    slot["areas"].add(area["area_id"])
                    slot["cutoffs"][area["area_id"]] = area_cutoff_s
            except Exception as exc:  # noqa: BLE001 - reported per area
                res.update(ok=False, error=f"{type(exc).__name__}: {exc}"[:300])
            results.append(res)
        areas_by_id = {a["area_id"]: a for a in areas}
        def _keep_areas(edit: "dict[str, Any]", area_ids: "Iterable[str]", area_cutoffs: "dict[str, str]") -> "list[str]":
            lat, lon = edit.get("lat"), edit.get("lon")
            has_pt = lat is not None and lon is not None
            return [aid for aid in area_ids if edit["ts"] >= area_cutoffs[aid] and (not has_pt or point_in_area(areas_by_id[aid], lat, lon))]
        edits: list[dict[str, Any]] = []
        total = len(per_object)
        say(f"found {total:,} edited object(s); reading their histories", 0.2)
        budget_error: Optional[str] = None
        for k, ((kind, osm_id), slot) in enumerate(sorted(per_object.items()), 1):
            check()
            if k % 5 == 1 or k == total:
                say(f"history of object {k:,} of {total:,} ({kind}/{osm_id}); {len(edits):,} edit(s) so far", 0.2 + 0.75 * k / max(1, total))
            el = slot["el"]
            cutoffs = slot["cutoffs"]
            min_cutoff_s = min(cutoffs.values())
            ver = int(el.get("version", 1))
            if budget_error is not None and ver > 1:
                for r in results:
                    if r["area_id"] in slot["areas"] and r["ok"]:
                        r.update(ok=False, error=f"history: {budget_error}"[:300])
                for e in self._snapshot_edit(el, sorted(slot["areas"]), min_cutoff_s, "HISTORY BUDGET EXCEEDED"):
                    kept_areas = _keep_areas(e, e["area_ids"], cutoffs)
                    if kept_areas:
                        edits.append({**e, "area_ids": kept_areas})
                continue
            try:
                for e in self._edits_of(el, sorted(slot["areas"]), min_cutoff_s):
                    kept_areas = _keep_areas(e, e["area_ids"], cutoffs)
                    if kept_areas:
                        edits.append({**e, "area_ids": kept_areas})
            except HistoryBudgetExceeded as exc:
                budget_error = str(exc)
                for r in results:
                    if r["area_id"] in slot["areas"] and r["ok"]:
                        r.update(ok=False, error=f"history: {budget_error}"[:300])
                for e in self._snapshot_edit(el, sorted(slot["areas"]), min_cutoff_s, "HISTORY BUDGET EXCEEDED"):
                    kept_areas = _keep_areas(e, e["area_ids"], cutoffs)
                    if kept_areas:
                        edits.append({**e, "area_ids": kept_areas})
            except EgressFailed as exc:
                for r in results:
                    if r["area_id"] in slot["areas"] and r["ok"]:
                        r.update(ok=False, error=f"history: {exc}"[:300])
        say(f"reading the comments of {len({e['changeset'] for e in edits}):,} changeset(s)", 0.95)
        self._load_comments((e["changeset"] for e in edits), say)
        for e in edits:
            e["comment"] = self._comments.get(e["changeset"], "")
        return edits, results

    def _edits_of(self, el: "dict[str, Any]", area_ids: "list[str]", cutoff_s: str) -> "list[dict[str, Any]]":
        kind, osm_id = el["type"], int(el["id"])
        lat0, lon0 = element_point(el)
        ver = int(el.get("version", 1))
        if ver == 1:
            hist = [{"v": 1, "ts": el.get("timestamp", ""), "u": el.get("user", ""), "uid": str(el.get("uid", "")), "cs": str(el.get("changeset", "")),
                     "lat": el.get("lat") if kind == "node" else None, "lon": el.get("lon") if kind == "node" else None, "tags": el.get("tags", {})}]
        else:
            try:
                hist = self._history(kind, osm_id)
            except ResponseTooLarge:
                # a monster history (a border relation edited a thousand times): do not fail the area for one object. The latest version is reported as an edit WITHOUT a
                # comparison (nothing to diff against, so no false "sensitive" hit), and the object is counted so the run can say so.
                self.too_large.append(f"{kind}/{osm_id}")
                logger.warning("osm history of %s/%s is larger than %s bytes: reported without a tag comparison", kind, osm_id, self.history_max_bytes)
                return self._snapshot_edit(el, area_ids, cutoff_s, "HISTORY TOO LARGE TO COMPARE")
        out = []
        for j, v in enumerate(hist):
            if v["ts"] < cutoff_s:
                continue
            prev = hist[j - 1] if j else None
            changes = diff_tags(prev["tags"] if prev else {}, v["tags"])
            lat, lon = (v["lat"], v["lon"]) if kind == "node" and v["lat"] is not None else (lat0, lon0)
            disp = None
            if kind == "node" and prev and None not in (prev["lat"], prev["lon"], v["lat"], v["lon"]):
                disp = round(haversine_m(prev["lat"], prev["lon"], v["lat"], v["lon"]), 1)
            out.append({"type": kind, "osm_id": osm_id, "version": v["v"], "ts": v["ts"], "editor": v["u"], "uid": str(v["uid"]),
                        "changeset": str(v["cs"]), "comment": "", "name": v["tags"].get("name", ""), "lat": lat, "lon": lon,
                        "tag_changes": changes_text(changes, "NEW OBJECT" if v["v"] == 1 else "NO TAG CHANGES"), "changes": changes,
                        "displacement_m": disp, "area_ids": list(area_ids)})
        return out
