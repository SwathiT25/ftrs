"""Read an osmChange (.osc / .osc.gz) stream into OsmElement records, one at a time (a daily planet diff is hundreds of MB: never held whole)."""
from __future__ import annotations

import gzip
from collections.abc import Iterator
from typing import IO
from xml.etree import ElementTree as ET

from geoint.modules.osm.domain.models import Action, ElementType, Member, OsmElement

ACTIONS: frozenset[str] = frozenset({"create", "modify", "delete"})
TYPES: frozenset[str] = frozenset({"node", "way", "relation"})


class BadDiff(ValueError):
    """The stream is not a readable osmChange document."""


def _int(value: str | None, default: int = 0) -> int:
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


def _float(value: str | None) -> float | None:
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def _element(action: Action, node: ET.Element) -> OsmElement | None:
    kind = node.tag
    ident = _int(node.get("id"), -1)
    if kind not in TYPES or ident < 0:
        return None
    tags = {t.get("k", ""): t.get("v", "") for t in node.findall("tag") if t.get("k")}
    lat, lon = _float(node.get("lat")), _float(node.get("lon"))
    if kind == "node" and action != "delete" and (lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180)):
        return None                                       # a node that is not on Earth is not a node
    refs = tuple(_int(n.get("ref"), -1) for n in node.findall("nd")) if kind == "way" else ()
    members = tuple(Member(m.get("type", "node"), _int(m.get("ref"), -1), m.get("role", "")) for m in node.findall("member") if m.get("type") in TYPES) if kind == "relation" else ()
    return OsmElement(action=action, type=kind, id=ident, version=_int(node.get("version")), timestamp=node.get("timestamp", ""), changeset=_int(node.get("changeset")),
                      user=node.get("user", ""), lat=lat if kind == "node" else None, lon=lon if kind == "node" else None, tags=tags,
                      nodes=tuple(r for r in refs if r >= 0), members=tuple(m for m in members if m.ref >= 0))


def iter_elements(stream: IO[bytes]) -> Iterator[OsmElement]:
    """Yield every node, way and relation of an osmChange stream, in file order, tagged with its action (create / modify / delete)."""
    action: str | None = None
    root_seen = False
    try:
        for event, node in ET.iterparse(stream, events=("start", "end")):
            if event == "start":
                if not root_seen:
                    root_seen = True
                    if node.tag != "osmChange":
                        raise BadDiff(f"not an osmChange document (root is <{node.tag}>)")
                elif node.tag in ACTIONS:
                    action = node.tag
                continue
            if node.tag in ACTIONS:
                action = None
                node.clear()
            elif node.tag in TYPES and action is not None:
                el = _element(action, node)  # type: ignore[arg-type]
                node.clear()
                if el is not None:
                    yield el
    except ET.ParseError as exc:
        raise BadDiff(f"malformed osmChange: {exc}") from exc
    if not root_seen:
        raise BadDiff("empty osmChange stream")


def open_diff(path: str) -> IO[bytes]:
    """Open a diff file, gzip or plain (decided by the file's first bytes, not its name)."""
    f = open(path, "rb")
    magic = f.read(2)
    f.seek(0)
    if magic == b"\x1f\x8b":
        f.close()
        return gzip.open(path, "rb")                     # type: ignore[return-value]
    return f


def parse_bytes(data: bytes) -> list[OsmElement]:
    """Convenience for small documents and tests."""
    import io
    raw = gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
    return list(iter_elements(io.BytesIO(raw)))
