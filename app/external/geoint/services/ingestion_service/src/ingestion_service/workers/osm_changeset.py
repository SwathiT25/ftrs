"""One OpenStreetMap changeset, on request: who made it, with what editor and comment, how big it was, and the raw osmChange XML (what was created, modified, deleted).

Asked by the GeoInt screen when a person opens a changeset (the backend proxies it; this container is the only part that talks to OpenStreetMap). The osmChange file of a
large mapping session can be many megabytes: the screen gets the first part of the XML and the full size, and the object list is capped. Answers are kept a few minutes.
"""
from __future__ import annotations

import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from typing import Any

from ..infrastructure.egress import Egress, ResponseTooLarge
from .osm_history import BadObject

SHOW_XML_BYTES = 150_000
FULL_MAX_BYTES = 30 * 1024 * 1024
MAX_OBJECTS = 500
CACHE_SECONDS = 600
CACHE_ENTRIES = 48
_cache: "OrderedDict[int, tuple[float, dict[str, Any]]]" = OrderedDict()
_lock = threading.Lock()
ACTIONS = ("create", "modify", "delete")


def check_id(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError) as exc:
        raise BadObject("a changeset id is a whole number") from exc
    if not 0 < n < 10**12:
        raise BadObject("a changeset id is a positive whole number")
    return n


def _f(value: Any) -> "float | None":
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_meta(xml: bytes) -> dict[str, Any]:
    root = ET.fromstring(xml)
    el = next((e for e in root if e.tag == "changeset"), None)
    if el is None:
        return {"found": False}
    tags = {t.get("k", ""): t.get("v", "") for t in el.findall("tag")}
    box = [_f(el.get(k)) for k in ("min_lat", "min_lon", "max_lat", "max_lon")]
    disc = [{"user": c.get("user"), "date": c.get("date"), "text": (c.findtext("text") or "")[:2000]} for c in el.findall("discussion/comment")]
    return {"found": True, "id": int(el.get("id") or 0), "user": el.get("user"), "uid": el.get("uid"), "created_at": el.get("created_at"), "closed_at": el.get("closed_at"),
            "open": el.get("open") == "true", "changes_count": int(el.get("changes_count") or 0), "comments_count": int(el.get("comments_count") or 0),
            "bbox": box if None not in box else None, "tags": tags, "comment": tags.get("comment", ""), "editor": tags.get("created_by", ""), "source": tags.get("source", ""),
            "imagery": tags.get("imagery_used", ""), "discussion": disc}


def parse_change(xml: bytes) -> dict[str, Any]:
    """{counts: {create|modify|delete: {node,way,relation}}, objects: [first MAX_OBJECTS], total}. Each object: action, type, id, version, name, tag count, point."""
    root = ET.fromstring(xml)
    counts = {a: {"node": 0, "way": 0, "relation": 0} for a in ACTIONS}
    objects: list[dict[str, Any]] = []
    total = 0
    for block in root:
        if block.tag not in ACTIONS:
            continue
        for el in block:
            if el.tag not in ("node", "way", "relation"):
                continue
            counts[block.tag][el.tag] += 1
            total += 1
            if len(objects) < MAX_OBJECTS:
                tags = {t.get("k", ""): t.get("v", "") for t in el.findall("tag")}
                objects.append({"action": block.tag, "type": el.tag, "id": int(el.get("id") or 0), "version": int(el.get("version") or 0),
                                "name": tags.get("name") or tags.get("ref") or "", "tag_count": len(tags), "lat": _f(el.get("lat")), "lon": _f(el.get("lon"))})
    return {"counts": counts, "objects": objects, "total": total}


def changeset(egress: Egress, api: str, cs_id: Any, now: "float | None" = None) -> dict[str, Any]:
    cs_id = check_id(cs_id)
    t = now if now is not None else time.monotonic()
    with _lock:
        hit = _cache.get(cs_id)
        if hit and t - hit[0] < CACHE_SECONDS:
            _cache.move_to_end(cs_id)
            return hit[1]
    api = api.rstrip("/")
    meta = parse_meta(egress.get(f"{api}/changeset/{cs_id}", params={"include_discussion": "true"}))
    if not meta.get("found"):
        raise BadObject(f"changeset {cs_id} was not found on OpenStreetMap")
    note = None
    try:
        raw = egress.get(f"{api}/changeset/{cs_id}/download", max_bytes=FULL_MAX_BYTES)
        change = parse_change(raw)
        text = raw.decode("utf-8", "replace")
    except ResponseTooLarge:
        raw, text, change = b"", "", {"counts": {a: {"node": 0, "way": 0, "relation": 0} for a in ACTIONS}, "objects": [], "total": 0}
        note = "This changeset is too large to read in full (over %d MB): its details are shown without the object list and the XML." % (FULL_MAX_BYTES // 1048576)
    cut = len(raw) > SHOW_XML_BYTES
    result = {**meta, **change, "note": note, "objects_capped": change["total"] > len(change["objects"]),
              "xml": text[:SHOW_XML_BYTES] + ("\n<!-- … cut: the full file is %d bytes -->" % len(raw) if cut else ""), "xml_bytes": len(raw), "xml_cut": cut}
    with _lock:
        _cache[cs_id] = (t, result)
        while len(_cache) > CACHE_ENTRIES:
            _cache.popitem(last=False)
    return result
