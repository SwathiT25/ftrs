"""Tables of the OSM add-on (in the shared operations store, like every Fortress module). Insert-only for changes: nothing here updates a row that is indexed."""
from __future__ import annotations

from urllib.parse import quote

import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from geoint.sdk import host

DDL = (
    """CREATE TABLE IF NOT EXISTS monitoring_osm_areas (
        area_id VARCHAR PRIMARY KEY,
        name VARCHAR NOT NULL,
        kind VARCHAR NOT NULL,                 -- polygon | relation
        geometry_json VARCHAR,
        relation_id BIGINT,
        south DOUBLE, west DOUBLE, north DOUBLE, east DOUBLE,
        active BOOLEAN NOT NULL DEFAULT TRUE,
        created_by VARCHAR,
        created_at TIMESTAMP NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS monitoring_osm_edits (
        edit_key VARCHAR PRIMARY KEY,          -- type:osm_id:version
        osm_type VARCHAR NOT NULL,
        osm_id BIGINT NOT NULL,
        version INTEGER NOT NULL,
        ts TIMESTAMP NOT NULL,
        editor VARCHAR, uid VARCHAR, changeset VARCHAR, comment VARCHAR, name VARCHAR,
        lat DOUBLE, lon DOUBLE,
        tag_changes VARCHAR,
        changes_json VARCHAR,
        displacement_m DOUBLE,
        hits VARCHAR,                          -- comma list of tripped rules; empty = none
        seen_at TIMESTAMP NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS monitoring_osm_edit_areas (
        edit_key VARCHAR NOT NULL,
        area_id VARCHAR NOT NULL,
        run_id BIGINT NOT NULL,
        PRIMARY KEY (edit_key, area_id)
    )""",
    """CREATE TABLE IF NOT EXISTS monitoring_osm_runs (
        run_id BIGINT PRIMARY KEY,             -- the ingestion service's run id
        received_at TIMESTAMP NOT NULL,
        status VARCHAR NOT NULL,               -- ok | partial | failed
        quiet BOOLEAN NOT NULL DEFAULT FALSE,
        since_ts VARCHAR,
        changes INTEGER NOT NULL DEFAULT 0,
        areas_json VARCHAR,
        failures_json VARCHAR
    )""",
)
DDL = DDL + (
    # the shape (outline) of an object at one version, kept for ever once it has been read: OpenStreetMap's server answers a historical shape slowly, a version never changes
    """CREATE TABLE IF NOT EXISTS monitoring_osm_shapes (
        shape_key VARCHAR PRIMARY KEY,         -- type:osm_id:version
        osm_type VARCHAR NOT NULL, osm_id BIGINT NOT NULL, version INTEGER NOT NULL,
        shape_json VARCHAR NOT NULL,           -- features, tags and the facts the screen needs (not the raw XML)
        source VARCHAR, fetched_at TIMESTAMP NOT NULL
    )""",
    "ALTER TABLE monitoring_osm_areas ADD COLUMN IF NOT EXISTS origin VARCHAR DEFAULT 'user'",      # user | place (a monitored place) | default (a configured region)
    "ALTER TABLE monitoring_osm_areas ADD COLUMN IF NOT EXISTS ref VARCHAR",
    "ALTER TABLE monitoring_osm_areas ADD COLUMN IF NOT EXISTS last_read_at TIMESTAMP",               # when a collector run last read this area, what it found, and what went wrong
    "ALTER TABLE monitoring_osm_areas ADD COLUMN IF NOT EXISTS last_found INTEGER",
    "ALTER TABLE monitoring_osm_areas ADD COLUMN IF NOT EXISTS last_error VARCHAR",
    "ALTER TABLE monitoring_osm_areas ADD COLUMN IF NOT EXISTS last_run_id BIGINT",
    "ALTER TABLE monitoring_osm_areas ADD COLUMN IF NOT EXISTS border_codes VARCHAR DEFAULT ''",
    # small settings of the border-monitor screen (when its alert list was cleared, test alerts, when the demo data ends)
    "CREATE TABLE IF NOT EXISTS monitoring_osm_state (key VARCHAR PRIMARY KEY, value VARCHAR, updated_at TIMESTAMP NOT NULL)",
    # demo rows live apart from the real edits: they are shown for a short time on that screen and never reach exports, alerts or the real tables
    """CREATE TABLE IF NOT EXISTS monitoring_osm_demo (
        demo_key VARCHAR PRIMARY KEY, region VARCHAR NOT NULL, osm_type VARCHAR NOT NULL, osm_id BIGINT NOT NULL, version INTEGER NOT NULL, ts TIMESTAMP NOT NULL,
        editor VARCHAR, uid VARCHAR, changeset VARCHAR, comment VARCHAR, name VARCHAR, lat DOUBLE, lon DOUBLE, tag_changes VARCHAR, hits VARCHAR, displacement_m DOUBLE)""",                          # place: the location id; default: the OSM relation id
)
_ready = False
_lock = threading.Lock()


VERSION = [0]            # bumped on every write: a cached answer built from older data is never served


def bump() -> None:
    VERSION[0] += 1


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def parse_ts(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


def ensure_schema() -> None:
    global _ready
    with _lock:
        if _ready:
            return
        _write(lambda conn: [conn.execute(s) for s in DDL])
        _ready = True


# --------------------------------------------------------------------------------------------------------------- areas
_AREA_COLS = "area_id, name, kind, geometry_json, relation_id, south, west, north, east, active, created_by, created_at, origin, border_codes"


def _codes_list(raw: Optional[str]) -> list[str]:
    return [c for c in (raw or "").split(",") if c]


def _area(row: tuple) -> dict[str, Any]:
    return {"area_id": row[0], "name": row[1], "kind": row[2], "geometry": json.loads(row[3]) if row[3] else None, "relation_id": row[4],
            "bbox": [row[5], row[6], row[7], row[8]] if row[5] is not None else None, "active": bool(row[9]), "created_by": row[10],
            "created_at": row[11].isoformat() if row[11] else None, "origin": row[12] or "user",
            "border_codes": _codes_list(row[13]),
            "last_read": (row[14].isoformat() + "Z") if len(row) > 14 and row[14] else None, "last_found": row[15] if len(row) > 15 else None,
            "last_error": row[16] if len(row) > 16 else None}


def add_area(name: str, kind: str, geometry: Optional[dict[str, Any]], relation_id: Optional[int], bbox: Optional[list[float]], created_by: Optional[str],
             border_codes: Optional[list[str]] = None) -> dict[str, Any]:
    ensure_schema()
    area_id = uuid.uuid4().hex[:12]
    b = bbox or [None, None, None, None]
    codes = ",".join(border_codes or ())
    _write(lambda c: c.execute(
        f"INSERT INTO monitoring_osm_areas ({_AREA_COLS}) VALUES (?,?,?,?,?,?,?,?,?,TRUE,?,?,'user',?)",
        [area_id, name, kind, json.dumps(geometry) if geometry else None, relation_id, *b, created_by, now(), codes]))
    return get_area(area_id)  # type: ignore[return-value]


def get_area(area_id: str) -> Optional[dict[str, Any]]:
    ensure_schema()
    row = host.ops_read(lambda c: c.execute(f"SELECT {_AREA_COLS}, last_read_at, last_found, last_error FROM monitoring_osm_areas WHERE area_id = ?", [area_id]).fetchone())
    return _area(row) if row else None


def list_areas(only_created_by: Optional[str] = None, active_only: bool = False, visible_location_ids: Optional[Iterable[int]] = None) -> list[dict[str, Any]]:
    """All areas, or (for a person limited to their own) only the ones they added plus their visible monitored places. Each carries its change counts."""
    ensure_schema()
    where, params = [], []
    if only_created_by is not None:
        refs = [str(int(x)) for x in (visible_location_ids or ())]
        if refs:
            where.append(f"(a.created_by = ? OR (a.origin = 'place' AND a.ref IN ({','.join('?' for _ in refs)})))")
            params += [only_created_by, *refs]
        else:
            where.append("a.created_by = ?"); params.append(only_created_by)
    if active_only:
        where.append("a.active")
    sql = f"""SELECT {', '.join('a.' + c.strip() for c in _AREA_COLS.split(','))}, a.last_read_at, a.last_found, a.last_error,
                     COUNT(l.edit_key), COUNT(CASE WHEN e.hits <> '' THEN 1 END), MAX(e.ts)
                FROM monitoring_osm_areas a
           LEFT JOIN monitoring_osm_edit_areas l ON l.area_id = a.area_id
           LEFT JOIN monitoring_osm_edits e ON e.edit_key = l.edit_key
               {'WHERE ' + ' AND '.join(where) if where else ''}
            GROUP BY ALL ORDER BY a.created_at, a.name"""
    rows = host.ops_read(lambda c: c.execute(sql, params).fetchall())
    return [{**_area(r[:17]), "changes": r[17], "sensitive": r[18], "latest_change": r[19].isoformat() + "Z" if r[19] else None} for r in rows]


def prune_outside_links(area_id: str, keep_fn: Any) -> int:
    """Remove stored edit links for `area_id` whose edit coordinates fall outside the verified area boundary."""
    ensure_schema()
    rows = host.ops_read(lambda c: c.execute(
        """SELECT l.edit_key, e.lat, e.lon FROM monitoring_osm_edit_areas l
             JOIN monitoring_osm_edits e ON e.edit_key = l.edit_key
            WHERE l.area_id = ? AND e.lat IS NOT NULL AND e.lon IS NOT NULL""",
        [area_id],
    ).fetchall())
    bad = [k for k, la, lo in rows if not keep_fn(la, lo)]
    if not bad:
        return 0

    def write(c: Any) -> int:
        for i in range(0, len(bad), 800):
            chunk = bad[i:i + 800]
            c.execute(f"DELETE FROM monitoring_osm_edit_areas WHERE area_id = ? AND edit_key IN ({','.join('?' for _ in chunk)})", [area_id, *chunk])
        return len(bad)
    return _write(write)


def record_area_reads(areas: "list[dict[str, Any]]", when: Optional[datetime] = None, run_id: Optional[int] = None) -> None:
    """After a run: for every area it covered, when it was read, how many objects it found, or why it could not be read."""
    ensure_schema()
    at = when or now()
    rows = [(a.get("found") if a.get("ok") else None, None if a.get("ok") else str(a.get("error") or "could not be read")[:300], at if a.get("ok") else None, str(a.get("area_id", ""))) for a in areas]

    def write(c: Any) -> None:
        for found, err, ok_at, area_id in rows:
            if ok_at is not None:
                c.execute("UPDATE monitoring_osm_areas SET last_read_at = ?, last_found = ?, last_error = NULL, last_run_id = ? WHERE area_id = ?", [ok_at, found, run_id, area_id])
            else:
                c.execute("UPDATE monitoring_osm_areas SET last_error = ? WHERE area_id = ?", [err, area_id])
    _write(write)


def sync_managed(origin: str, wanted: "dict[str, dict[str, Any]]") -> dict[str, int]:
    """Make the areas of one origin ('place' / 'default') match `wanted` ({ref: {name, kind, geometry, relation_id, bbox, active, border_codes?}}), in one write.
    New ones are added (active as given); known ones get their name / shape / box / border tags refreshed but KEEP the administrator's pause (a paused area is never
    switched back on here; a place that is switched off for scans is switched off here too); ones no longer wanted are removed with their links.
    The id is stable (`<o><ref>`), so edits and alerts keep pointing at the same area. Returns counts."""
    ensure_schema()
    prefix = "p" if origin == "place" else "r"

    def write(c: Any) -> dict[str, int]:
        have = {r[0]: (r[1], r[2], r[3], r[4], r[5], r[6] or "") for r in c.execute(
            "SELECT ref, area_id, name, geometry_json, active, south, border_codes FROM monitoring_osm_areas WHERE origin = ? AND ref IS NOT NULL", [origin]).fetchall()}
        added = updated = removed = 0
        for ref, w in wanted.items():
            area_id = f"{prefix}{ref}"[:40]
            geom = json.dumps(w["geometry"]) if w.get("geometry") else None
            b = w.get("bbox") or [None, None, None, None]
            want_borders = ",".join(w.get("border_codes") or ())
            if ref not in have:
                c.execute(f"INSERT INTO monitoring_osm_areas ({_AREA_COLS}, ref) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          [area_id, w["name"], w["kind"], geom, w.get("relation_id"), *b, bool(w.get("active", True)), f"system:{origin}", now(), origin, want_borders, ref])
                added += 1
                continue
            _aid, name, old_geom, active, south, old_borders = have[ref]
            # Keep manual admin border overrides if explicit border_codes were not provided; refresh when configured codes are supplied.
            next_borders = want_borders if "border_codes" in w and want_borders != old_borders else old_borders
            if name != w["name"] or old_geom != geom or south != b[0] or (active and not w.get("active", True)) or next_borders != old_borders:
                c.execute("UPDATE monitoring_osm_areas SET name = ?, geometry_json = ?, south = ?, west = ?, north = ?, east = ?, active = ?, border_codes = ? WHERE area_id = ?",
                          [w["name"], geom, *b, bool(active and w.get("active", True)), next_borders, area_id])
                updated += 1
        for ref, (area_id, *_rest) in have.items():
            if ref not in wanted:
                c.execute("DELETE FROM monitoring_osm_edit_areas WHERE area_id = ?", [area_id])
                c.execute("DELETE FROM monitoring_osm_areas WHERE area_id = ?", [area_id])
                removed += 1
        return {"added": added, "updated": updated, "removed": removed}
    return _write(write)


def set_area(area_id: str, name: Optional[str] = None, active: Optional[bool] = None, border_codes: Optional[list[str]] = None) -> Optional[dict[str, Any]]:
    ensure_schema()
    if name is not None:
        _write(lambda c: c.execute("UPDATE monitoring_osm_areas SET name = ? WHERE area_id = ?", [name, area_id]))
    if active is not None:
        _write(lambda c: c.execute("UPDATE monitoring_osm_areas SET active = ? WHERE area_id = ?", [active, area_id]))
    if border_codes is not None:
        _write(lambda c: c.execute("UPDATE monitoring_osm_areas SET border_codes = ? WHERE area_id = ?", [",".join(border_codes), area_id]))
    return get_area(area_id)


def delete_area(area_id: str) -> bool:
    """Removes the area and its links; the edits stay (they are public OSM history and other areas may still point to them)."""
    ensure_schema()

    def write(c: Any) -> bool:
        if not c.execute("SELECT 1 FROM monitoring_osm_areas WHERE area_id = ?", [area_id]).fetchone():
            return False
        c.execute("DELETE FROM monitoring_osm_edit_areas WHERE area_id = ?", [area_id])
        c.execute("DELETE FROM monitoring_osm_areas WHERE area_id = ?", [area_id])
        return True
    return _write(write)


def count_created_by(person: str) -> int:
    ensure_schema()
    return int(host.ops_read(lambda c: c.execute("SELECT COUNT(*) FROM monitoring_osm_areas WHERE created_by = ?", [person]).fetchone()[0]))


# --------------------------------------------------------------------------------------------------------------- edits
def _write(fn: Any) -> Any:
    out = host.ops_write(fn)
    bump()
    return out


def _insert_many(c: Any, head: str, width: int, rows: list[list[Any]], tail: str, per_statement: int = 100) -> None:
    """Insert rows with a few multi-row statements instead of one statement per row (about 5 times faster in DuckDB)."""
    one = "(" + ",".join("?" for _ in range(width)) + ")"
    for i in range(0, len(rows), per_statement):
        chunk = rows[i:i + per_statement]
        c.execute(head + ",".join(one for _ in chunk) + tail, [v for r in chunk for v in r])


def store_edits(edits: list[dict[str, Any]], run_id: int) -> int:
    """Insert edits (idempotent by key) and link them to their areas. Returns how many edit rows were new."""
    ensure_schema()
    stamp = now()

    def write(c: Any) -> int:
        keys = [f"{e['type']}:{e['osm_id']}:{e['version']}" for e in edits]
        have: set[str] = set()
        for i in range(0, len(keys), 800):                                  # which of them are already stored: a few queries, not one per edit
            chunk = keys[i:i + 800]
            have.update(r[0] for r in c.execute(f"SELECT edit_key FROM monitoring_osm_edits WHERE edit_key IN ({','.join('?' for _ in chunk)})", chunk).fetchall())
        rows, seen = [], set(have)
        for key, e in zip(keys, edits):
            if key in seen:
                continue
            seen.add(key)
            rows.append([key, e["type"], e["osm_id"], e["version"], parse_ts(e["ts"]), e["editor"], e["uid"], e["changeset"], e["comment"], e["name"],
                         e["lat"], e["lon"], e["tag_changes"], json.dumps(e["changes"]), e["displacement_m"], ",".join(e["hits"]), stamp])
        _insert_many(c, """INSERT INTO monitoring_osm_edits (edit_key, osm_type, osm_id, version, ts, editor, uid, changeset, comment, name, lat, lon,
                                                           tag_changes, changes_json, displacement_m, hits, seen_at) VALUES """, 17, rows, "")
        links = [[key, a, run_id] for key, e in zip(keys, edits) for a in e["area_ids"]]
        _insert_many(c, "INSERT INTO monitoring_osm_edit_areas (edit_key, area_id, run_id) VALUES ", 3, links, " ON CONFLICT DO NOTHING")
        return len(rows)
    return _write(write)


def record_run(run_id: int, status: str, quiet: bool, since: Optional[str], changes: int, areas: list[Any], failures: list[str]) -> None:
    ensure_schema()
    _write(lambda c: c.execute(
        "INSERT INTO monitoring_osm_runs (run_id, received_at, status, quiet, since_ts, changes, areas_json, failures_json) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
        [run_id, now(), status, quiet, since, changes, json.dumps(areas), json.dumps(failures)]))


def last_runs(limit: int = 10) -> list[dict[str, Any]]:
    ensure_schema()
    rows = host.ops_read(lambda c: c.execute(
        "SELECT run_id, received_at, status, quiet, since_ts, changes, areas_json, failures_json FROM monitoring_osm_runs ORDER BY run_id DESC LIMIT ?", [limit]).fetchall())
    return [{"run_id": r[0], "received_at": r[1].isoformat() + "Z", "status": r[2], "quiet": bool(r[3]), "since": r[4], "changes": r[5],
             "areas": json.loads(r[6] or "[]"), "failures": json.loads(r[7] or "[]")} for r in rows]


def run_edits(run_id: int) -> list[dict[str, Any]]:
    """Every (edit, area) pair delivered in one run, with the area's name: what the alerts of that run are made from."""
    ensure_schema()
    rows = host.ops_read(lambda c: c.execute("""
        SELECT l.area_id, a.name, e.osm_type, e.osm_id, e.version, e.ts, e.editor, e.name, e.tag_changes, e.changes_json, e.displacement_m, e.hits, e.lat, e.lon
          FROM monitoring_osm_edit_areas l
          JOIN monitoring_osm_edits e ON e.edit_key = l.edit_key
          JOIN monitoring_osm_areas a ON a.area_id = l.area_id
         WHERE l.run_id = ? ORDER BY e.ts""", [run_id]).fetchall())
    return [{"area_id": r[0], "area_name": r[1], "type": r[2], "osm_id": r[3], "version": r[4], "ts": r[5].isoformat() + "Z", "editor": r[6], "name": r[7],
             "tag_changes": r[8], "changes": json.loads(r[9] or "[]"), "displacement_m": r[10], "hits": [h for h in (r[11] or "").split(",") if h],
             "lat": r[12], "lon": r[13]} for r in rows]


AreaFilter = Optional[str | list[str] | tuple[str, ...]]


def _apply_area_filter(where: list[str], params: list[Any], area_id: AreaFilter) -> bool:
    """Append `l.area_id` filter for a single area_id or a group of area_ids (e.g., all areas of a border). Returns False if empty list (matches nothing)."""
    if area_id is None:
        return True
    if isinstance(area_id, (list, tuple)):
        if not area_id:
            return False
        where.append(f"l.area_id IN ({','.join('?' for _ in area_id)})"); params.extend(area_id)
        return True
    where.append("l.area_id = ?"); params.append(area_id)
    return True


def _changes_where(area_ids: Optional[list[str]], area_id: AreaFilter, kind: str, q: str, days: int, since: Optional[datetime], until: Optional[datetime]) -> "tuple[list[str], list[Any]] | None":
    """The WHERE parts of the changes list (shared by the list and its count); None when this person may see no area at all."""
    where, params = ["1=1"], []
    if area_ids is not None:
        if not area_ids:
            return None
        where.append(f"l.area_id IN ({','.join('?' for _ in area_ids)})"); params += area_ids
    if not _apply_area_filter(where, params, area_id):
        return None
    if kind == "Sensitive":
        where.append("e.hits <> ''")
    elif kind in ("ADDED", "REMOVED", "CHANGED"):
        where.append("e.tag_changes LIKE ?"); params.append(f"%{kind} %")
    if since is not None:                                    # a chosen date range wins over "the last N days"
        where.append("e.ts >= ?"); params.append(since)
    elif days > 0:
        where.append("e.ts >= ?"); params.append(now() - timedelta(days=days))
    if until is not None:
        where.append("e.ts < ?"); params.append(until)
    if q:
        where.append("(COALESCE(e.name,'') || ' ' || COALESCE(e.editor,'') || ' ' || COALESCE(e.tag_changes,'') || ' ' || COALESCE(e.comment,'')) ILIKE ?"); params.append(f"%{q}%")
    return where, params


# what the person may sort the changes by: the order is decided HERE (on the whole list), so a second page continues the first
SORT_SQL = {"newest": "ts DESC", "oldest": "ts ASC", "moved": "COALESCE(displacement_m, 0) DESC, ts DESC", "editor": "(COALESCE(editor,'') = ''), LOWER(editor), ts DESC",
            "object": "LOWER(COALESCE(NULLIF(name,''), osm_type || '/' || CAST(osm_id AS VARCHAR))), ts DESC"}


def query_changes(area_ids: Optional[list[str]], area_id: Optional[str], kind: str, q: str, days: int, limit: int, since: Optional[datetime] = None, until: Optional[datetime] = None,
                  sort: str = "newest", offset: int = 0) -> list[dict[str, Any]]:
    """Changes in the order asked for (newest first by default), `limit` at a time from `offset`. `area_ids` = the areas this person may see (None = all). One row per edit, with the names of its areas."""
    ensure_schema()
    parts = _changes_where(area_ids, area_id, kind, q, days, since, until)
    if parts is None:
        return []
    where, params = parts
    order = SORT_SQL.get(sort, SORT_SQL["newest"])
    sql = f"""SELECT * FROM (
                SELECT e.edit_key AS edit_key, e.osm_type AS osm_type, e.osm_id AS osm_id, e.version AS version, e.ts AS ts, e.editor AS editor, e.uid AS uid, e.changeset AS changeset,
                       e.comment AS comment, e.name AS name, e.lat AS lat, e.lon AS lon, e.tag_changes AS tag_changes, e.displacement_m AS displacement_m, e.hits AS hits,
                       STRING_AGG(DISTINCT a.name, ', ') AS areas
                  FROM monitoring_osm_edits e
                  JOIN monitoring_osm_edit_areas l ON l.edit_key = e.edit_key
                  JOIN monitoring_osm_areas a ON a.area_id = l.area_id
                 WHERE {' AND '.join(where)}
              GROUP BY ALL) g
            ORDER BY {order} LIMIT ? OFFSET ?"""
    rows = host.ops_read(lambda c: c.execute(sql, [*params, max(1, min(int(limit), 100_000)), max(0, int(offset))]).fetchall())
    return [{"type": r[1], "osm_id": r[2], "version": r[3], "ts": r[4].isoformat() + "Z", "editor": r[5], "uid": r[6], "changeset": r[7], "comment": r[8], "name": r[9],
             "lat": r[10], "lon": r[11], "tag_changes": r[12], "displacement_m": r[13], "hits": [h for h in (r[14] or "").split(",") if h],
             "sensitive": bool(r[14]), "areas": r[15], "url": f"https://www.openstreetmap.org/{r[1]}/{r[2]}"} for r in rows]


def count_changes(area_ids: Optional[list[str]], area_id: Optional[str], kind: str, q: str, days: int, since: Optional[datetime] = None, until: Optional[datetime] = None) -> int:
    """How many changes match (the same filters as the list): so the screen can say "2,000 of 33,789"."""
    ensure_schema()
    parts = _changes_where(area_ids, area_id, kind, q, days, since, until)
    if parts is None:
        return 0
    where, params = parts
    sql = f"""SELECT COUNT(DISTINCT e.edit_key) FROM monitoring_osm_edits e JOIN monitoring_osm_edit_areas l ON l.edit_key = e.edit_key
               JOIN monitoring_osm_areas a ON a.area_id = l.area_id WHERE {' AND '.join(where)}"""
    return int(host.ops_read(lambda c: c.execute(sql, params).fetchone()[0]))


def summary(area_ids: Optional[list[str]], area_id: Optional[str], days: int = 0, since: Optional[datetime] = None, until: Optional[datetime] = None) -> dict[str, Any]:
    ensure_schema()
    parts = _changes_where(area_ids, area_id, "All", "", days, since, until)
    if parts is None:
        return {"edits": 0, "editors": 0, "objects": 0, "sensitive": 0, "latest": None, "monthly": [], "top": []}
    where, params = parts
    base = f"""FROM (SELECT DISTINCT e.* FROM monitoring_osm_edits e JOIN monitoring_osm_edit_areas l ON l.edit_key = e.edit_key JOIN monitoring_osm_areas a ON a.area_id = l.area_id WHERE {' AND '.join(where)}) x"""

    def read(c: Any) -> dict[str, Any]:
        one = c.execute(f"SELECT COUNT(*), COUNT(DISTINCT CASE WHEN COALESCE(editor, '') <> '' THEN editor END), COUNT(DISTINCT osm_type || ':' || CAST(osm_id AS VARCHAR)), COUNT(CASE WHEN hits <> '' THEN 1 END), MAX(ts) {base}", params).fetchone()
        mon = c.execute(f"SELECT strftime(ts, '%Y-%m') m, COUNT(*) {base} GROUP BY m ORDER BY m DESC LIMIT 18", params).fetchall()
        top = c.execute(f"SELECT editor, COUNT(*) n {base} WHERE COALESCE(editor, '') <> '' GROUP BY editor ORDER BY n DESC LIMIT 10", params).fetchall()
        return {"edits": one[0], "editors": one[1], "objects": one[2], "sensitive": one[3], "latest": one[4].isoformat() + "Z" if one[4] else None,
                "monthly": [{"m": m, "n": n} for m, n in mon][::-1], "top": [{"editor": e, "n": n} for e, n in top]}
    return host.ops_read(read)



# --------------------------------------------------------------------------------------------------------------- the border-monitor screen
def state_get(key: str) -> Optional[str]:
    ensure_schema()
    row = host.ops_read(lambda c: c.execute("SELECT value FROM monitoring_osm_state WHERE key = ?", [key]).fetchone())
    return row[0] if row else None


def state_set(key: str, value: str) -> None:
    ensure_schema()
    _write(lambda c: c.execute("INSERT INTO monitoring_osm_state (key, value, updated_at) VALUES (?,?,?) ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                                       [key, value, now()]))


def state_prefix(prefix: str) -> dict[str, str]:
    ensure_schema()
    rows = host.ops_read(lambda c: c.execute("SELECT key, value FROM monitoring_osm_state WHERE key LIKE ? ORDER BY key", [prefix + "%"]).fetchall())
    return {k: v for k, v in rows}


def area_health(area_ids: Optional[list[str]]) -> list[dict[str, Any]]:
    """Per area, for the health tab: stored edits, edits without coordinates or name, the newest edit, and how many edits the last read added."""
    ensure_schema()
    if area_ids is not None and not area_ids:
        return []
    where = f"WHERE a.area_id IN ({','.join('?' for _ in area_ids)})" if area_ids is not None else ""
    sql = f"""SELECT a.area_id, a.name, a.active, a.last_read_at, a.last_found, a.last_error, a.last_run_id,
                     COUNT(DISTINCT e.edit_key), COUNT(DISTINCT CASE WHEN e.lat IS NULL THEN e.edit_key END),
                     COUNT(DISTINCT CASE WHEN COALESCE(e.name, '') = '' THEN e.edit_key END), MAX(e.ts),
                     COUNT(DISTINCT CASE WHEN l.run_id = a.last_run_id THEN e.edit_key END)
                FROM monitoring_osm_areas a
           LEFT JOIN monitoring_osm_edit_areas l ON l.area_id = a.area_id
           LEFT JOIN monitoring_osm_edits e ON e.edit_key = l.edit_key
               {where} GROUP BY ALL ORDER BY a.name"""
    rows = host.ops_read(lambda c: c.execute(sql, list(area_ids or [])).fetchall())
    return [{"area_id": r[0], "name": r[1], "active": bool(r[2]), "last_read": r[3], "last_found": r[4], "last_error": r[5], "last_run_id": r[6],
             "edits": r[7], "no_coords": r[8], "no_name": r[9], "latest_edit": r[10].isoformat() + "Z" if r[10] else None, "new": r[11]} for r in rows]


def replace_demo(rows: "list[dict[str, Any]]") -> None:
    ensure_schema()

    def write(c: Any) -> None:
        c.execute("DELETE FROM monitoring_osm_demo")
        for r in rows:
            c.execute("INSERT INTO monitoring_osm_demo VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      [r["demo_key"], r["region"], r["osm_type"], r["osm_id"], r["version"], r["ts"], r["editor"], r["uid"], r["changeset"], r["comment"], r["name"],
                       r["lat"], r["lon"], r["tag_changes"], r["hits"], r["displacement_m"]])
    _write(write)


def demo_rows() -> list[dict[str, Any]]:
    ensure_schema()
    rows = host.ops_read(lambda c: c.execute("SELECT region, osm_type, osm_id, version, ts, editor, uid, changeset, comment, name, lat, lon, tag_changes, hits, displacement_m FROM monitoring_osm_demo ORDER BY ts DESC").fetchall())
    return [{"region": r[0], "type": r[1], "osm_id": r[2], "version": r[3], "ts": r[4].isoformat() + "Z", "editor": r[5], "uid": r[6], "changeset": r[7], "comment": r[8],
             "name": r[9], "lat": r[10], "lon": r[11], "tag_changes": r[12], "hits": [h for h in (r[13] or "").split(",") if h], "displacement_m": r[14]} for r in rows]


def edit_quality(area_ids: Optional[list[str]]) -> dict[str, int]:
    """How complete the stored edits are: with an editor, with a changeset, with a comment. A collector that loses OSM's metadata shows up here at once."""
    ensure_schema()
    if area_ids is not None and not area_ids:
        return {"total": 0, "with_editor": 0, "with_changeset": 0, "with_comment": 0}
    where = f"AND l.area_id IN ({','.join('?' for _ in area_ids)})" if area_ids is not None else ""
    sql = f"""SELECT COUNT(*), COUNT(CASE WHEN COALESCE(x.editor, '') <> '' THEN 1 END), COUNT(CASE WHEN COALESCE(x.changeset, '') <> '' THEN 1 END),
                     COUNT(CASE WHEN COALESCE(x.comment, '') <> '' THEN 1 END)
                FROM (SELECT DISTINCT e.edit_key, e.editor, e.changeset, e.comment FROM monitoring_osm_edits e
                        JOIN monitoring_osm_edit_areas l ON l.edit_key = e.edit_key WHERE 1=1 {where}) x"""
    r = host.ops_read(lambda c: c.execute(sql, list(area_ids or [])).fetchone())
    return {"total": r[0], "with_editor": r[1], "with_changeset": r[2], "with_comment": r[3]}


def daily_counts(area_ids: Optional[list[str]], area_id: AreaFilter, days: int = 30) -> list[dict[str, Any]]:
    """Edits per day for the last `days` days (zero days included), oldest first: the chart that still says something when everything is from one month."""
    ensure_schema()
    where, params = ["e.ts >= ?"], [now() - timedelta(days=days)]
    if area_ids is not None:
        if not area_ids:
            return []
        where.append(f"l.area_id IN ({','.join('?' for _ in area_ids)})"); params += area_ids
    if not _apply_area_filter(where, params, area_id):
        return []
    sql = f"""SELECT strftime(x.ts, '%Y-%m-%d') d, COUNT(*) FROM (SELECT DISTINCT e.edit_key, e.ts FROM monitoring_osm_edits e
                JOIN monitoring_osm_edit_areas l ON l.edit_key = e.edit_key WHERE {' AND '.join(where)}) x GROUP BY d"""
    have = dict(host.ops_read(lambda c: c.execute(sql, params).fetchall()))
    today = now().date()
    return [{"d": (today - timedelta(days=i)).isoformat(), "n": int(have.get((today - timedelta(days=i)).isoformat(), 0))} for i in range(days - 1, -1, -1)]


def period_rows(area_ids: Optional[list[str]], area_id: AreaFilter, start: datetime, end: datetime, limit: int = 40000) -> list[dict[str, Any]]:
    """Every distinct edit in [start, end) for the scope, with what the comparison needs (who, what changed, how far it moved). One row per edit."""
    ensure_schema()
    where, params = ["e.ts >= ?", "e.ts < ?"], [start, end]
    if area_ids is not None:
        if not area_ids:
            return []
        where.append(f"l.area_id IN ({','.join('?' for _ in area_ids)})"); params += area_ids
    if not _apply_area_filter(where, params, area_id):
        return []
    sql = f"""SELECT DISTINCT e.edit_key, e.osm_type, e.osm_id, e.version, e.ts, e.editor, e.name, e.hits, e.displacement_m, e.changes_json, e.lat, e.lon
                FROM monitoring_osm_edits e JOIN monitoring_osm_edit_areas l ON l.edit_key = e.edit_key WHERE {' AND '.join(where)} LIMIT ?"""
    rows = host.ops_read(lambda c: c.execute(sql, [*params, limit]).fetchall())
    return [{"type": r[1], "osm_id": r[2], "version": r[3], "ts": r[4], "editor": r[5] or "", "name": r[6] or "", "hits": [h for h in (r[7] or "").split(",") if h],
             "displacement_m": r[8], "changes": json.loads(r[9] or "[]"), "lat": r[10], "lon": r[11]} for r in rows]


def stored_versions(kind: str, osm_id: int) -> dict[int, list[str]]:
    """{version: [area names]} of the versions of one object that GeoInt has stored, so the history view can say which ones it already knew."""
    ensure_schema()
    rows = host.ops_read(lambda c: c.execute("""SELECT e.version, STRING_AGG(DISTINCT a.name, ', ') FROM monitoring_osm_edits e
                                                  JOIN monitoring_osm_edit_areas l ON l.edit_key = e.edit_key JOIN monitoring_osm_areas a ON a.area_id = l.area_id
                                                 WHERE e.osm_type = ? AND e.osm_id = ? GROUP BY e.version""", [kind, osm_id]).fetchall())
    return {int(v): (n or "").split(", ") for v, n in rows}


def object_visible_to(area_ids: Optional[list[str]], kind: str, osm_id: int) -> bool:
    """May this person look at this object's history? Everyone who sees all areas may; a person limited to their own areas only for objects found in those."""
    if area_ids is None:
        return True
    if not area_ids:
        return False
    ensure_schema()
    sql = f"""SELECT 1 FROM monitoring_osm_edits e JOIN monitoring_osm_edit_areas l ON l.edit_key = e.edit_key
               WHERE e.osm_type = ? AND e.osm_id = ? AND l.area_id IN ({','.join('?' for _ in area_ids)}) LIMIT 1"""
    return host.ops_read(lambda c: c.execute(sql, [kind, osm_id, *area_ids]).fetchone()) is not None


def _scope_sql(area_ids: Optional[list[str]], area_id: AreaFilter, days: int, since: Optional[datetime] = None, until: Optional[datetime] = None) -> "tuple[list[str], list[Any]] | None":
    """WHERE parts shared by the changeset and editor lists; None when this person may see no area at all."""
    where, params = ["1=1"], []
    if area_ids is not None:
        if not area_ids:
            return None
        where.append(f"l.area_id IN ({','.join('?' for _ in area_ids)})"); params += area_ids
    if not _apply_area_filter(where, params, area_id):
        return None
    if since is not None:
        where.append("e.ts >= ?"); params.append(since)
    elif days > 0:
        where.append("e.ts >= ?"); params.append(now() - timedelta(days=days))
    if until is not None:
        where.append("e.ts < ?"); params.append(until)
    return where, params


def changesets(area_ids: Optional[list[str]], area_id: Optional[str], days: int, q: str, sensitive_only: bool, limit: int, since: Optional[datetime] = None, until: Optional[datetime] = None) -> list[dict[str, Any]]:
    """The stored edits grouped by changeset, newest first: who, comment, when, how many objects, how many sensitive, where."""
    ensure_schema()
    sc = _scope_sql(area_ids, area_id, days, since, until)
    if sc is None:
        return []
    where, params = sc
    where.append("COALESCE(e.changeset,'') <> ''")
    if sensitive_only:
        where.append("e.hits <> ''")
    if q:
        where.append("(COALESCE(e.changeset,'') || ' ' || COALESCE(e.editor,'') || ' ' || COALESCE(e.comment,'')) ILIKE ?"); params.append(f"%{q}%")
    sql = f"""SELECT e.changeset, ANY_VALUE(e.editor), ANY_VALUE(e.uid), ANY_VALUE(e.comment), MIN(e.ts), MAX(e.ts), COUNT(DISTINCT e.edit_key), COUNT(DISTINCT e.osm_type || e.osm_id),
                     COUNT(DISTINCT CASE WHEN e.hits <> '' THEN e.edit_key END), STRING_AGG(DISTINCT a.name, ', '),
                     MIN(e.lat), MIN(e.lon), MAX(e.lat), MAX(e.lon), MAX(e.displacement_m)
                FROM monitoring_osm_edits e JOIN monitoring_osm_edit_areas l ON l.edit_key = e.edit_key JOIN monitoring_osm_areas a ON a.area_id = l.area_id
               WHERE {' AND '.join(where)} GROUP BY e.changeset ORDER BY MAX(e.ts) DESC LIMIT ?"""
    rows = host.ops_read(lambda c: c.execute(sql, [*params, max(1, min(int(limit), 1000))]).fetchall())
    return [{"changeset": r[0], "editor": r[1] or "", "uid": r[2] or "", "comment": r[3] or "", "first": r[4].isoformat() + "Z", "last": r[5].isoformat() + "Z", "edits": r[6], "objects": r[7],
             "sensitive": r[8], "areas": r[9] or "", "bbox": [r[10], r[11], r[12], r[13]] if r[10] is not None else None, "max_move_m": r[14] or 0.0,
             "url": f"https://www.openstreetmap.org/changeset/{r[0]}"} for r in rows]


def editors(area_ids: Optional[list[str]], area_id: Optional[str], days: int, q: str, limit: int, since: Optional[datetime] = None, until: Optional[datetime] = None) -> list[dict[str, Any]]:
    """The stored edits grouped by editor: how much, how sensitive, in which areas, and since when the monitor has seen them (a first edit inside the window = new)."""
    ensure_schema()
    sc = _scope_sql(area_ids, area_id, 0, None, until)
    if sc is None:
        return []
    where, params = sc
    where.append("COALESCE(e.editor,'') <> ''")
    if q:
        where.append("e.editor ILIKE ?"); params.append(f"%{q}%")
    cutoff = since if since is not None else (now() - timedelta(days=days) if days > 0 else None)
    having = "HAVING MAX(e.ts) >= ?" if cutoff else ""
    if cutoff:
        params.append(cutoff)
    sql = f"""SELECT e.editor, ANY_VALUE(e.uid), COUNT(DISTINCT e.edit_key), COUNT(DISTINCT e.osm_type || e.osm_id), COUNT(DISTINCT e.changeset),
                     COUNT(DISTINCT CASE WHEN e.hits <> '' THEN e.edit_key END), MIN(e.ts), MAX(e.ts), STRING_AGG(DISTINCT a.name, ', '),
                     COUNT(DISTINCT CASE WHEN {'e.ts >= ?' if cutoff else '1=1'} THEN e.edit_key END)
                FROM monitoring_osm_edits e JOIN monitoring_osm_edit_areas l ON l.edit_key = e.edit_key JOIN monitoring_osm_areas a ON a.area_id = l.area_id
               WHERE {' AND '.join(where)} GROUP BY e.editor {having} ORDER BY 10 DESC, 3 DESC LIMIT ?"""
    args = ([cutoff] if cutoff else []) + params + [max(1, min(int(limit), 1000))]
    rows = host.ops_read(lambda c: c.execute(sql, args).fetchall())
    return [{"editor": r[0], "uid": r[1] or "", "edits": r[2], "objects": r[3], "changesets": r[4], "sensitive": r[5], "first": r[6].isoformat() + "Z", "last": r[7].isoformat() + "Z",
             "areas": r[8] or "", "in_window": r[9], "new": bool(cutoff and r[6] >= cutoff), "url": f"https://www.openstreetmap.org/user/{quote(r[0])}"} for r in rows]


def changeset_edits(changeset: str, area_ids: Optional[list[str]]) -> list[dict[str, Any]]:
    """The stored edits of one changeset that this person may see (empty = not found or not allowed)."""
    ensure_schema()
    where, params = ["e.changeset = ?"], [str(changeset)]
    if area_ids is not None:
        if not area_ids:
            return []
        where.append(f"l.area_id IN ({','.join('?' for _ in area_ids)})"); params += area_ids
    sql = f"""SELECT DISTINCT e.osm_type, e.osm_id, e.version, e.ts, e.name, e.tag_changes, e.hits, e.displacement_m FROM monitoring_osm_edits e
                JOIN monitoring_osm_edit_areas l ON l.edit_key = e.edit_key WHERE {' AND '.join(where)} ORDER BY e.ts LIMIT 2000"""
    rows = host.ops_read(lambda c: c.execute(sql, params).fetchall())
    return [{"type": r[0], "osm_id": r[1], "version": r[2], "ts": r[3].isoformat() + "Z", "name": r[4] or "", "tag_changes": r[5] or "", "hits": [h for h in (r[6] or "").split(",") if h],
             "displacement_m": r[7]} for r in rows]


# ------------------------------------------------------------------------------------------------------------ storage and retention
ROW_OVERHEAD = 90            # bytes a stored row costs beyond its text (keys, numbers, timestamps, index entries): an estimate
EDIT_TEXT = "COALESCE(octet_length(encode(e.edit_key)),0) + COALESCE(octet_length(encode(e.editor)),0) + COALESCE(octet_length(encode(e.uid)),0) + COALESCE(octet_length(encode(e.changeset)),0) + COALESCE(octet_length(encode(e.comment)),0) + COALESCE(octet_length(encode(e.name)),0) + COALESCE(octet_length(encode(e.tag_changes)),0) + COALESCE(octet_length(encode(e.changes_json)),0) + COALESCE(octet_length(encode(e.hits)),0)"


def storage_stats() -> dict[str, Any]:
    """What the monitor keeps: rows, an estimate of their size (the text they carry plus overhead), the oldest and newest edit, edits per day lately, and the cost per area."""
    ensure_schema()

    def read(c: Any) -> dict[str, Any]:
        n, text, oldest, newest = c.execute(f"SELECT COUNT(*), COALESCE(SUM({EDIT_TEXT}),0), MIN(e.ts), MAX(e.ts) FROM monitoring_osm_edits e").fetchone()
        links = c.execute("SELECT COUNT(*) FROM monitoring_osm_edit_areas").fetchone()[0]
        runs = c.execute("SELECT COUNT(*) FROM monitoring_osm_runs").fetchone()[0]
        last30 = c.execute("SELECT COUNT(*) FROM monitoring_osm_edits WHERE ts >= ?", [now() - timedelta(days=30)]).fetchone()[0]
        per_area = c.execute(f"""SELECT a.name, COUNT(DISTINCT e.edit_key), COALESCE(SUM({EDIT_TEXT}),0) FROM monitoring_osm_edit_areas l JOIN monitoring_osm_edits e ON e.edit_key = l.edit_key
                                  JOIN monitoring_osm_areas a ON a.area_id = l.area_id GROUP BY a.name ORDER BY 2 DESC""").fetchall()
        by_month = c.execute("SELECT strftime(ts, '%Y-%m'), COUNT(*) FROM monitoring_osm_edits GROUP BY 1 ORDER BY 1").fetchall()
        return {"n": n, "text": text, "oldest": oldest, "newest": newest, "links": links, "runs": runs, "last30": last30, "per_area": per_area, "by_month": by_month}
    r = host.ops_read(read)
    n = int(r["n"])
    est = int(r["text"]) + n * ROW_OVERHEAD + int(r["links"]) * 60
    avg_row = est / n if n else 0
    days_seen = max(1.0, (r["newest"] - r["oldest"]).total_seconds() / 86400) if n and r["oldest"] else 1.0
    return {"edits": n, "links": int(r["links"]), "runs": int(r["runs"]), "est_bytes": est, "avg_row_bytes": round(avg_row), "oldest": (r["oldest"].isoformat() + "Z") if r["oldest"] else None,
            "newest": (r["newest"].isoformat() + "Z") if r["newest"] else None, "span_days": round(days_seen, 1),
            "edits_last_30_days": int(r["last30"]), "edits_per_day_30": round(r["last30"] / 30, 1), "bytes_per_day_30": round(r["last30"] / 30 * avg_row),
            "per_area": [{"area": a, "edits": int(e), "est_bytes": int(t) + int(e) * ROW_OVERHEAD} for a, e, t in r["per_area"]],
            "by_month": [{"month": m, "edits": int(c_)} for m, c_ in r["by_month"]]}


def purge_older_than(days: int) -> dict[str, int]:
    """Delete the stored edits older than `days` (and their area links and old run records). The newest edit of nothing is kept back: this only ever removes history."""
    ensure_schema()
    cutoff = now() - timedelta(days=int(days))

    def write(c: Any) -> dict[str, int]:
        gone = c.execute("SELECT COUNT(*) FROM monitoring_osm_edits WHERE ts < ?", [cutoff]).fetchone()[0]
        links = c.execute("SELECT COUNT(*) FROM monitoring_osm_edit_areas WHERE edit_key IN (SELECT edit_key FROM monitoring_osm_edits WHERE ts < ?)", [cutoff]).fetchone()[0]
        c.execute("DELETE FROM monitoring_osm_edit_areas WHERE edit_key IN (SELECT edit_key FROM monitoring_osm_edits WHERE ts < ?)", [cutoff])
        c.execute("DELETE FROM monitoring_osm_edits WHERE ts < ?", [cutoff])
        runs = c.execute("SELECT COUNT(*) FROM monitoring_osm_runs WHERE received_at < ?", [cutoff]).fetchone()[0]
        c.execute("DELETE FROM monitoring_osm_runs WHERE received_at < ?", [cutoff])
        c.execute("DELETE FROM monitoring_osm_shapes WHERE fetched_at < ?", [cutoff])
        return {"edits": int(gone), "links": int(links), "runs": int(runs)}
    return _write(write)


# ------------------------------------------------------------------------------------------------------------ shapes kept in the database
SHAPE_MAX_BYTES = 3_000_000                    # a shape larger than this is not kept (a whole border relation drawn in full); it is read again when asked
SHAPE_FIELDS = ("kind", "osm_id", "found", "version", "timestamp", "user", "changeset", "tags", "features", "points", "detail", "note")


def shape_get(kind: str, osm_id: int, version: int) -> Optional[dict[str, Any]]:
    """The kept shape of one version of one object, or None."""
    ensure_schema()
    row = host.ops_read(lambda c: c.execute("SELECT shape_json FROM monitoring_osm_shapes WHERE shape_key = ?", [f"{kind}:{osm_id}:{int(version)}"]).fetchone())
    return json.loads(row[0]) if row else None


def shape_put(kind: str, osm_id: int, version: int, shape: dict[str, Any], source: str = "overpass") -> bool:
    """Keep a shape (without its raw XML) so it is never read from OpenStreetMap again. Returns whether it was kept."""
    if not shape.get("found") or not shape.get("features"):
        return False
    text = json.dumps({k: shape.get(k) for k in SHAPE_FIELDS}, separators=(",", ":"), default=str)
    if len(text) > SHAPE_MAX_BYTES or int(version) <= 0:
        return False
    ensure_schema()
    _write(lambda c: c.execute("INSERT INTO monitoring_osm_shapes (shape_key, osm_type, osm_id, version, shape_json, source, fetched_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT (shape_key) DO NOTHING",
                               [f"{kind}:{osm_id}:{int(version)}", kind, osm_id, int(version), text, source, now()]))
    return True


def outline_get(relation_id: int) -> Optional[dict[str, Any]]:
    """The kept outline + box of a watched relation ({bbox: [s, w, n, e], geometry}), or None."""
    ensure_schema()
    row = host.ops_read(lambda c: c.execute("SELECT shape_json FROM monitoring_osm_shapes WHERE shape_key = ?", [f"outline:{int(relation_id)}"]).fetchone())
    return json.loads(row[0]) if row else None


def outline_put(relation_id: int, outline: dict[str, Any]) -> None:
    ensure_schema()
    text = json.dumps({"bbox": outline["bbox"], "geometry": outline["geometry"]}, separators=(",", ":"))
    _write(lambda c: c.execute("INSERT OR REPLACE INTO monitoring_osm_shapes (shape_key, osm_type, osm_id, version, shape_json, source, fetched_at) VALUES (?,?,?,?,?,?,?)",
                               [f"outline:{int(relation_id)}", "outline", int(relation_id), 0, text, "osm-api", now()]))


def shape_stats() -> dict[str, int]:
    ensure_schema()
    n, b = host.ops_read(lambda c: c.execute("SELECT COUNT(*), COALESCE(SUM(octet_length(encode(shape_json))), 0) FROM monitoring_osm_shapes").fetchone())
    return {"shapes": int(n), "shape_bytes": int(b)}
