"""Region resolvers: map an id from a request path to the location it belongs to.

The access engine is generic; it asks "which location does change run X belong to?" and this module -- which
owns the data model -- answers. Return ``None`` when the id does not exist (the handler then answers 404 itself).
A resolver that raises makes the guard fail closed (503), never open.
"""
from __future__ import annotations

import re
from typing import Callable, Optional

from geoint.sdk import host


def _int(value: str) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _location(value: str) -> Optional[int]:
    return _int(value)


def _change_run(value: str) -> Optional[int]:
    row = host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_change_runs WHERE change_run_id = ?", [value]).fetchone())
    return int(row[0]) if row and row[0] is not None else (-1 if row else None)   # exists but unattributed -> nobody's sector


def _imagery_run(value: str) -> Optional[int]:
    row = host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_imagery_runs WHERE imagery_run_id = ?", [value]).fetchone())
    return int(row[0]) if row and row[0] is not None else (-1 if row else None)   # exists but unattributed -> nobody's sector


def _mosaic(value: str) -> Optional[int]:
    """Same lookup order as the handlers: the catalog first, then the legacy ``mosaics`` table that serves historical
    (positive-id) imagery. Resolving only the catalog would leave historical mosaics unprotected."""
    mid = _int(value)
    if mid is None:
        return None
    from fortress.modules.imagery.mosaics.backend import FortressMosaicBackend

    row = FortressMosaicBackend().mosaic(mid)
    if row and row.get("location_id") is not None:
        return int(row["location_id"])
    if row:
        return -1
    if mid < 0:
        return None
    try:
        with host.connect_duckdb(read_only=True) as conn:
            legacy = conn.execute("SELECT location_id FROM mosaics WHERE mosaic_id = ?", (mid,)).fetchone()
    except Exception:
        raise                                   # a failed lookup must fail CLOSED (the guard turns it into 503)
    return int(legacy[0]) if legacy and legacy[0] is not None else (-1 if legacy else None)


def _alert(value: str) -> Optional[int]:
    aid = _int(value)
    if aid is None:
        return None
    conn = host.alerts_connect(read_only=True)
    try:
        row = conn.execute("SELECT location_id FROM alerts WHERE alert_id = ?", [aid]).fetchone()
    finally:
        conn.close()
    return int(row[0]) if row and row[0] is not None else (-1 if row else None)   # exists but unattributed -> nobody's sector


_CD_FILE_ID = re.compile(r"^(?P<name>.+)_\d{4}-\d{2}-\d{2}_\d{4}-\d{2}-\d{2}_[A-Za-z0-9]+(?:_cloud)?$")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _norm(text: str) -> str:
    return "".join(ch for ch in str(text).lower() if ch.isalnum())


def _cd_output(value: str) -> Optional[int]:
    """A change-detection output id is ``<location>_<before>_<after>_<model>``: the location it embeds decides who may read it.
    Ids that do not name a monitored location (e.g. scan outputs called ``location_...``) resolve to nothing, which the
    guard turns into 404 for region-limited users (administrators are not region-limited).

    Unmappable ids resolve to ``-1``, a location nobody is granted: an output that exists but cannot be tied to a sector
    must never be served to a region-limited user (returning ``None`` would mean "no such id, let the handler answer")."""
    text = str(value or "")
    m = _CD_FILE_ID.match(text)
    if not m:
        # An assistant cache row without a geojson_path hands out the change-run UUID as
        # its file id; resolve those through the run's own location, exactly like the
        # change_run resolver, so an existing run is not treated as "nobody's sector".
        if _UUID.match(text.strip()):
            return _change_run(text.strip())
        return -1
    from fortress.modules.imagery.mosaics.backend import FortressMosaicBackend

    wanted = _norm(m.group("name"))
    backend = FortressMosaicBackend()
    for source in ("live", "historical"):
        for row in backend.locations(source):
            if _norm(row.get("location_name", "")) == wanted:
                return int(row["location_id"])
    return -1


def region_resolvers() -> dict[str, Callable[[str], Optional[int]]]:
    return {"location": _location, "change_run": _change_run, "imagery_run": _imagery_run, "mosaic": _mosaic, "alert": _alert, "cd_output": _cd_output}
