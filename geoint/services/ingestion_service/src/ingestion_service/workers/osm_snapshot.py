"""One OpenStreetMap object as it was at one moment: the raw XML and its shape, so the screen can draw the past and the present on a map and show the XML.

Overpass can answer "as of date D" (`[date:"..."]`), which the plain OSM API cannot for a way or a relation (it only gives the node ids, not where the nodes were).
`out meta geom` returns the tags and the coordinates in one answer. A very large object (a border relation) is answered with its centre only, and the answer says so.
Answers are kept for a few minutes. Only this container talks to OpenStreetMap.
"""
from __future__ import annotations

import re
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from typing import Any, Optional

from ..infrastructure.egress import Egress, ResponseTooLarge
from .osm_history import KINDS, BadObject, check

SHOW_XML_BYTES = 120_000              # the XML sent to the screen; the full size is reported
FULL_MAX_BYTES = 40 * 1024 * 1024
WAITING_TRIES = 2                     # a person is waiting: two tries, not the five a background run makes
MAX_POINTS = 20_000                   # a shape is thinned beyond this so the map stays quick
CACHE_SECONDS = 600
CACHE_ENTRIES = 64
_AT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_cache: "OrderedDict[tuple, tuple[float, dict[str, Any]]]" = OrderedDict()
_lock = threading.Lock()


def check_at(at: Optional[str]) -> Optional[str]:
    if at in (None, ""):
        return None
    if not _AT.match(at):
        raise BadObject("`at` must look like 2025-01-31T12:00:00Z")
    return at


def query(kind: str, osm_id: int, at: Optional[str], detail: str) -> str:
    date = '[date:"%s"]' % at if at else ""
    head = f"[out:xml][timeout:90]{date};"
    return f"{head}{kind}({osm_id});out meta {detail};"


def _pt(e: ET.Element) -> "Optional[list[float]]":
    try:
        return [round(float(e.get("lon")), 7), round(float(e.get("lat")), 7)]
    except (TypeError, ValueError):
        return None


def _thin(coords: "list[list[float]]", budget: int) -> "list[list[float]]":
    if len(coords) <= budget or budget < 2:
        return coords
    step = len(coords) / budget
    out = [coords[int(i * step)] for i in range(budget - 1)]
    out.append(coords[-1])
    return out


def parse_snapshot(xml: bytes, kind: str) -> dict[str, Any]:
    """{version, timestamp, user, tags, visible, features: [GeoJSON Feature], points}. A node is a point; a way a line (a polygon when closed); a relation the lines of its way members."""
    root = ET.fromstring(xml)
    el = next((e for e in root if e.tag == kind), None)
    if el is None:
        return {"found": False, "features": [], "tags": {}, "points": 0}
    tags = {t.get("k", ""): t.get("v", "") for t in el.findall("tag")}
    meta = {"version": int(el.get("version") or 0), "timestamp": el.get("timestamp"), "user": el.get("user"), "changeset": el.get("changeset"), "found": True, "tags": tags}
    feats: list[dict[str, Any]] = []
    total = 0
    if kind == "node":
        p = _pt(el)
        if p:
            feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": p}, "properties": {"role": ""}})
            total = 1
    elif kind == "way":
        c = [p for p in (_pt(n) for n in el.findall("nd")) if p]
        total = len(c)
        if len(c) >= 2:
            c = _thin(c, MAX_POINTS)
            closed = len(c) >= 4 and c[0] == c[-1]
            feats.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [c]} if closed else {"type": "LineString", "coordinates": c}, "properties": {"role": ""}})
    else:
        members = el.findall("member")
        budget = max(2, MAX_POINTS // max(1, len(members)))
        for m in members:
            role = m.get("role", "")
            if m.get("type") == "way":
                c = [p for p in (_pt(n) for n in m.findall("nd")) if p]
                total += len(c)
                if len(c) >= 2:
                    feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": _thin(c, budget)}, "properties": {"role": role}})
            elif m.get("type") == "node":
                p = _pt(m)
                if p:
                    total += 1
                    feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": p}, "properties": {"role": role}})
        if not feats:
            b = el.find("bounds")
            if b is not None:
                try:
                    c = [round(float(b.get(k)), 7) for k in ("minlon", "minlat", "maxlon", "maxlat")]
                    feats.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[[c[0], c[1]], [c[2], c[1]], [c[2], c[3]], [c[0], c[3]], [c[0], c[1]]]]}, "properties": {"role": "bounds"}})
                except (TypeError, ValueError):
                    pass
    return {**meta, "features": feats, "points": total}


FULL_MAX_BYTES_FAST = 8 * 1024 * 1024


def parse_full(xml: bytes, kind: str, osm_id: int) -> dict[str, Any]:
    """The current shape of a way / relation from the OSM API's `/full` answer (the object plus every node it uses, positions included): one small, fast request.
    Returns the same shape as `parse_snapshot`."""
    root = ET.fromstring(xml)
    nodes: dict[str, list[float]] = {}
    ways: dict[str, list[list[float]]] = {}
    main = None
    for el in root:
        if el.tag == "node":
            p = _pt(el)
            if p:
                nodes[el.get("id", "")] = p
        elif el.tag == "way":
            ways[el.get("id", "")] = [nodes[n.get("ref", "")] for n in el.findall("nd") if n.get("ref", "") in nodes]
            if kind == "way" and el.get("id") == str(osm_id):
                main = el
        elif el.tag == "relation" and kind == "relation" and el.get("id") == str(osm_id):
            main = el
    if main is None:
        return {"found": False, "features": [], "tags": {}, "points": 0}
    tags = {t.get("k", ""): t.get("v", "") for t in main.findall("tag")}
    meta = {"version": int(main.get("version") or 0), "timestamp": main.get("timestamp"), "user": main.get("user"), "changeset": main.get("changeset"), "found": True, "tags": tags}
    feats: list[dict[str, Any]] = []
    total = 0
    if kind == "way":
        c = ways.get(str(osm_id), [])
        total = len(c)
        if len(c) >= 2:
            c = _thin(c, MAX_POINTS)
            closed = len(c) >= 4 and c[0] == c[-1]
            feats.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [c]} if closed else {"type": "LineString", "coordinates": c}, "properties": {"role": ""}})
    else:
        members = main.findall("member")
        budget = max(2, MAX_POINTS // max(1, len(members)))
        for m in members:
            role, ref = m.get("role", ""), m.get("ref", "")
            if m.get("type") == "way" and len(ways.get(ref, [])) >= 2:
                total += len(ways[ref])
                feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": _thin(ways[ref], budget)}, "properties": {"role": role}})
            elif m.get("type") == "node" and ref in nodes:
                total += 1
                feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": nodes[ref]}, "properties": {"role": role}})
    return {**meta, "features": feats, "points": total}


BIG_RELATION_MEMBERS = 300        # a dated relation with more members than this is read as its bounding box only (drawing it in full takes minutes and fails)


def snapshot(egress: Egress, overpass_url: "str | list[str]", kind: str, osm_id: Any, at: Optional[str] = None, now: Optional[float] = None, api: Optional[str] = None, version: Optional[int] = None) -> dict[str, Any]:
    kind, osm_id = check(kind, osm_id)
    at = check_at(at)
    urls = [overpass_url] if isinstance(overpass_url, str) else list(overpass_url)
    key = (kind, osm_id, at)
    t = now if now is not None else time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and t - hit[0] < CACHE_SECONDS:
            _cache.move_to_end(key)
            return hit[1]
    detail, note = "geom", None
    if at is None and api and kind in ("way", "relation"):          # the CURRENT shape: the OSM API answers in a moment, Overpass can take a minute
        try:
            raw = egress.get(f"{api.rstrip('/')}/{kind}/{osm_id}/full", max_bytes=FULL_MAX_BYTES_FAST, attempts=2)
            shape = parse_full(raw, kind, osm_id)
            text = raw.decode("utf-8", "replace")
            cut = len(raw) > SHOW_XML_BYTES
            result = {"kind": kind, "osm_id": osm_id, "at": at, "detail": "geom", "note": None, **shape,
                      "xml": text[:SHOW_XML_BYTES] + ("\n<!-- … cut: the full answer is %d bytes -->" % len(raw) if cut else ""), "xml_bytes": len(raw), "xml_cut": cut}
            with _lock:
                _cache[key] = (t, result)
            return result
        except Exception:  # noqa: BLE001 - too large, gone, or the API is busy: Overpass below can still answer
            pass
    big = False
    if at is not None and kind == "relation" and version and api:
        try:
            big = int(version_xml(egress, api, kind, osm_id, version).get("members") or 0) > BIG_RELATION_MEMBERS
        except Exception:  # noqa: BLE001 - unknown size: try the full shape as before
            big = False
    try:
        if big:
            raise ResponseTooLarge("many members")
        raw = egress.post_any(urls, data={"data": query(kind, osm_id, at, "geom")}, max_bytes=FULL_MAX_BYTES, attempts=WAITING_TRIES)
    except ResponseTooLarge:
        detail, note = "bounds", "This relation has too many members to draw as it was on that date: its bounding box is shown. The Structure line and the XML compare show exactly which members changed."
        raw = egress.post_any(urls, data={"data": query(kind, osm_id, at, "bounds")}, max_bytes=FULL_MAX_BYTES, attempts=WAITING_TRIES)
    shape = parse_snapshot(raw, kind)
    text = raw.decode("utf-8", "replace")
    cut = len(raw) > SHOW_XML_BYTES
    result = {"kind": kind, "osm_id": osm_id, "at": at, "detail": detail, "note": note, **shape,
              "xml": text[:SHOW_XML_BYTES] + ("\n<!-- … cut: the full answer is %d bytes -->" % len(raw) if cut else ""), "xml_bytes": len(raw), "xml_cut": cut}
    with _lock:
        _cache[key] = (t, result)
        while len(_cache) > CACHE_ENTRIES:
            _cache.popitem(last=False)
    return result


_vcache: "OrderedDict[tuple, tuple[float, dict[str, Any]]]" = OrderedDict()


def version_xml(egress: Egress, api: str, kind: str, osm_id: Any, version: Any, now: Optional[float] = None) -> dict[str, Any]:
    """The raw XML of ONE exact version of an object, straight from the OSM API (one small request, no Overpass): its tags, and for a way the node ids, for a relation the members.
    This is what the XML comparison reads: it answers at once, and shows which nodes / members were added or removed, which the shape on the map cannot say."""
    kind, osm_id = check(kind, osm_id)
    try:
        version = int(version)
    except (TypeError, ValueError) as exc:
        raise BadObject("a version is a whole number") from exc
    if not 0 < version < 10**7:
        raise BadObject("a version is a positive whole number")
    key = (kind, osm_id, version)
    t = now if now is not None else time.monotonic()
    with _lock:
        hit = _vcache.get(key)
        if hit and t - hit[0] < 3600:                      # a past version never changes
            _vcache.move_to_end(key)
            return hit[1]
    try:
        raw = egress.get(f"{api.rstrip('/')}/{kind}/{osm_id}/{version}", max_bytes=FULL_MAX_BYTES)
    except ResponseTooLarge:
        return {"kind": kind, "osm_id": osm_id, "version": version, "xml": "", "xml_bytes": 0, "xml_cut": True, "found": True, "note": "This version is too large to show (over %d MB)." % (FULL_MAX_BYTES // 1048576)}
    text = raw.decode("utf-8", "replace")
    cut = len(raw) > SHOW_XML_BYTES
    el = next((e for e in ET.fromstring(raw) if e.tag == kind), None)
    result = {"kind": kind, "osm_id": osm_id, "version": version, "found": el is not None, "note": None,
              "xml": text[:SHOW_XML_BYTES] + ("\n<!-- … cut: the full answer is %d bytes -->" % len(raw) if cut else ""), "xml_bytes": len(raw), "xml_cut": cut,
              "nodes": len(el.findall("nd")) if el is not None else 0, "members": len(el.findall("member")) if el is not None else 0}
    with _lock:
        _vcache[key] = (t, result)
        while len(_vcache) > 256:
            _vcache.popitem(last=False)
    return result


_ocache: "dict[int, tuple[float, dict[str, Any]]]" = {}


def _pt_key(pt: "list[float]") -> "tuple[float, float]":
    return (round(float(pt[0]), 7), round(float(pt[1]), 7))


def _stitch_rings(ways: "list[list[list[float]]]") -> "list[list[list[float]]]":
    """Stitch ordered OSM way coordinate chains into closed GeoJSON rings."""
    pending = [list(w) for w in ways if len(w) >= 2]
    rings: list[list[list[float]]] = []
    while pending:
        cur = list(pending.pop(0))
        if _pt_key(cur[0]) == _pt_key(cur[-1]):
            if len(cur) >= 4:
                cur[-1] = cur[0]
                rings.append(cur)
            continue
        progressed = True
        while progressed and _pt_key(cur[0]) != _pt_key(cur[-1]):
            progressed = False
            head, tail = _pt_key(cur[0]), _pt_key(cur[-1])
            for idx, seg in enumerate(pending):
                sh, st = _pt_key(seg[0]), _pt_key(seg[-1])
                if tail == sh:
                    cur.extend(seg[1:])
                elif tail == st:
                    cur.extend(reversed(seg[:-1]))
                elif head == st:
                    cur = seg[:-1] + cur
                elif head == sh:
                    cur = list(reversed(seg[1:])) + cur
                else:
                    continue
                pending.pop(idx)
                progressed = True
                break
        if len(cur) >= 4 and _pt_key(cur[0]) == _pt_key(cur[-1]):
            cur[-1] = cur[0]
            rings.append(cur)
    return rings


def _ring_contains(ring: "list[list[float]]", lon: float, lat: float) -> bool:
    inside, j = False, len(ring) - 1
    for i in range(len(ring)):
        xi, yi, xj, yj = ring[i][0], ring[i][1], ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _outline_geometry(features: "list[dict[str, Any]]") -> "Optional[dict[str, Any]]":
    """Build a Polygon / MultiPolygon from relation ways when rings close; else fallback to MultiLineString."""
    outer_ways = [f["geometry"]["coordinates"] for f in features if f["geometry"]["type"] == "LineString" and (f.get("properties") or {}).get("role") != "inner"]
    inner_ways = [f["geometry"]["coordinates"] for f in features if f["geometry"]["type"] == "LineString" and (f.get("properties") or {}).get("role") == "inner"]
    outer_rings = _stitch_rings(outer_ways)
    if outer_rings:
        inner_rings = _stitch_rings(inner_ways)
        total_pts = max(1, sum(len(r) for r in outer_rings) + sum(len(r) for r in inner_rings))
        scale = min(1.0, 12000.0 / total_pts)
        thin_ring = lambda r: _thin(r[:-1], max(4, int(len(r) * scale))) if scale < 1.0 else list(r[:-1])
        polys: list[list[list[list[float]]]] = []
        closed_outers: list[list[list[float]]] = []
        for r in outer_rings:
            tr = thin_ring(r)
            tr.append(tr[0])
            closed_outers.append(tr)
            polys.append([tr])
        for h in inner_rings:
            th = thin_ring(h)
            th.append(th[0])
            pt = th[0]
            placed = False
            for idx, outer in enumerate(closed_outers):
                if _ring_contains(outer, pt[0], pt[1]):
                    polys[idx].append(th)
                    placed = True
                    break
            if not placed and polys:
                polys[0].append(th)
        if len(polys) == 1:
            return {"type": "Polygon", "coordinates": polys[0]}
        return {"type": "MultiPolygon", "coordinates": polys}
    lines = [f["geometry"]["coordinates"] for f in features if f["geometry"]["type"] == "LineString"]
    if not lines:
        return None
    budget = max(2, 6000 // max(1, len(lines)))
    return {"type": "MultiLineString", "coordinates": [_thin(ln, budget) for ln in lines]}


def outline(egress: Egress, api: str, osm_id: Any, now: Optional[float] = None) -> dict[str, Any]:
    """The outline and bounding box of a watched relation (a border region): ONE request to the OSM API (`/full`), no Overpass. Stitches outer/inner ways into a
    Polygon / MultiPolygon when closed (so the map fills it and point-in-polygon checks work), or falls back to a thinned MultiLineString."""
    _kind, rid = check("relation", osm_id)
    t = now if now is not None else time.monotonic()
    hit = _ocache.get(rid)
    if hit and t - hit[0] < 86400:
        return hit[1]
    raw = egress.get(f"{api.rstrip('/')}/relation/{rid}/full", max_bytes=FULL_MAX_BYTES_FAST, attempts=3)
    shape = parse_full(raw, "relation", rid)
    feats = shape.get("features", [])
    pts = [c for f in feats if f["geometry"]["type"] == "LineString" for c in f["geometry"]["coordinates"]]
    geom = _outline_geometry(feats) if pts else None
    if not pts or geom is None:
        return {"found": False, "bbox": None, "geometry": None, "tags": shape.get("tags", {})}
    out = {"found": True, "bbox": [min(c[1] for c in pts), min(c[0] for c in pts), max(c[1] for c in pts), max(c[0] for c in pts)],
           "geometry": geom, "tags": shape.get("tags", {}), "version": shape.get("version")}
    _ocache[rid] = (t, out)
    return out
