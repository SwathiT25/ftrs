"""The one keyword-tagged store for change results and their fixes.

Every processing output (a region, a scan, a border corridor, an SCN product ...)
and every fix made to one is saved here with the same shape: a ``keyword`` says
what it is, ``owner`` says who produced it, and ``payload_json`` / ``geojson`` /
``artifact_path`` hold the result itself. A fix points at the result it corrects
through ``parent_item_id``. Keeping results and fixes in one table is what lets
the admin history, the download API and the chatbot all read the same record.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Any, Optional

from .schema import new_id, with_ops_read, with_ops_write

# The familiar kinds. Not a closed list: a caller may tag a new product with a
# different short keyword and it still works everywhere.
KEYWORDS = ("processing", "region", "scan", "border", "scn", "fix")

_COLUMNS = (
    "item_id", "keyword", "owner", "location_id", "location_name", "title", "summary",
    "payload_json", "geojson", "artifact_path", "parent_item_id", "created_at", "updated_at",
)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _json(value: Any) -> Optional[str]:
    if value is None:
        return None
    return json.dumps(value, separators=(",", ":"), default=str)


def _row(row: Any) -> dict[str, Any]:
    return dict(zip(_COLUMNS, row))


def normalize_keyword(value: Any) -> str:
    keyword = str(value or "processing").strip().lower()
    return "".join(ch for ch in keyword if ch.isalnum() or ch in "_-")[:40] or "processing"


def store_item(
    *,
    keyword: str,
    owner: Optional[str] = None,
    location_id: Optional[int] = None,
    location_name: Optional[str] = None,
    title: str = "",
    summary: str = "",
    payload: Any = None,
    geojson: Any = None,
    artifact_path: Optional[str] = None,
    parent_item_id: Optional[str] = None,
    item_id: Optional[str] = None,
) -> dict[str, Any]:
    """Write (or update, when ``item_id`` is given) one result or fix. Returns the stored row."""
    identifier = str(item_id or new_id())
    now = _now()
    values = [
        normalize_keyword(keyword), owner, location_id, location_name, str(title or "")[:200],
        str(summary or ""), _json(payload), _json(geojson), artifact_path, parent_item_id, now,
    ]

    def write(conn: Any) -> None:
        if conn.execute("SELECT 1 FROM monitoring_change_items WHERE item_id = ?", [identifier]).fetchone():
            conn.execute(
                """UPDATE monitoring_change_items SET keyword = ?, owner = ?, location_id = ?, location_name = ?,
                          title = ?, summary = ?, payload_json = ?, geojson = ?, artifact_path = ?,
                          parent_item_id = ?, updated_at = ? WHERE item_id = ?""",
                [*values, identifier],
            )
        else:
            conn.execute(
                """INSERT INTO monitoring_change_items
                       (item_id, keyword, owner, location_id, location_name, title, summary, payload_json,
                        geojson, artifact_path, parent_item_id, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [identifier, *values, now],
            )

    with_ops_write(write)
    return get_item(identifier)  # type: ignore[return-value]


def add_fix(parent_item_id: str, *, owner: Optional[str] = None, title: str = "", summary: str = "",
            payload: Any = None, geojson: Any = None, artifact_path: Optional[str] = None) -> dict[str, Any]:
    """Store a fix against an existing result, inheriting its place so the history stays together."""
    parent = get_item(parent_item_id)
    if parent is None:
        raise LookupError(f"Change item {parent_item_id} not found")
    return store_item(
        keyword="fix", owner=owner, location_id=parent["location_id"], location_name=parent["location_name"],
        title=title or f"Fix for {parent['title'] or parent['keyword']}", summary=summary, payload=payload,
        geojson=geojson, artifact_path=artifact_path, parent_item_id=parent_item_id,
    )


def get_item(item_id: str) -> Optional[dict[str, Any]]:
    row = with_ops_read(lambda conn: conn.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM monitoring_change_items WHERE item_id = ?", [item_id],
    ).fetchone())
    return _row(row) if row else None


def list_items(
    *, keyword: Optional[str] = None, owner: Optional[str] = None, location_id: Optional[int] = None,
    limit: int = 50, offset: int = 0, visible: Optional[frozenset[int]] = None,
) -> dict[str, Any]:
    """Newest first, with the filters pushed into SQL so paging never leaks an out-of-scope row."""
    where: list[str] = []
    params: list[Any] = []
    if keyword:
        where.append("keyword = ?")
        params.append(normalize_keyword(keyword))
    if owner is not None:
        where.append("owner IS NOT DISTINCT FROM ?")
        params.append(owner)
    if location_id is not None:
        where.append("location_id = ?")
        params.append(location_id)
    if visible is not None:
        # A person's own history also includes place-independent results (no
        # location_id). Those have no region to leak, so keep them in view.
        unlocated = " OR location_id IS NULL" if owner is not None else ""
        if not visible:
            where.append(f"location_id IS NULL" if owner is not None else "1 = 0")
        else:
            ids = sorted(visible)
            where.append(f"(location_id IN ({','.join('?' for _ in ids)}){unlocated})")
            params.extend(ids)
    clause = f" WHERE {' AND '.join(where)}" if where else ""

    def read(conn: Any) -> dict[str, Any]:
        total = conn.execute(f"SELECT COUNT(*) FROM monitoring_change_items{clause}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM monitoring_change_items{clause} ORDER BY created_at DESC, item_id LIMIT ? OFFSET ?",
            [*params, max(1, min(int(limit), 200)), max(0, int(offset))],
        ).fetchall()
        return {"total": int(total), "items": [_row(row) for row in rows]}

    return with_ops_read(read)
