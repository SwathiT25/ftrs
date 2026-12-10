"""PostGIS read/write sidecar endpoints (psycopg).

These endpoints back the second phase of database write-back (issue #1070):
loading a PostGIS table as an editable WGS84 GeoJSON layer and committing the
edits back to the source table with per-row parameterized ``INSERT`` /
``UPDATE`` / ``DELETE`` statements keyed on the table's primary key, all inside
a single transaction.

psycopg (v3) is an optional dependency (the ``postgis`` extra): when it is not
installed, ``/postgis/status`` reports ``available: false`` and the desktop app
hides the editable-layer path, leaving the read-only Martin vector-tile flow.

Security posture:

- All identifiers (schema, table, columns) are resolved against the database
  catalogs and quoted with ``psycopg.sql.Identifier``; all values are bound as
  query parameters. Nothing from the request body is interpolated into SQL.
- Connection strings are used only for the duration of one request and are
  never logged or echoed back; error details are scrubbed of anything that
  looks like a password before they leave the sidecar.
- Writes are transactional: any failure rolls the whole commit back.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

try:
    from geoint.modules.imagery.domain import vector_ops
except ImportError:
    from geoint_server import vector_ops

logger = logging.getLogger(__name__)

# Statement timeout applied to every sidecar-issued session so a bad query or
# an unresponsive server cannot pin a FastAPI worker thread indefinitely.
_STATEMENT_TIMEOUT_MS = 60_000

# Username is optional (postgresql://:pw@host relies on PGUSER), so the group
# is zero-or-more: an empty username must not let the password through. The
# password segment matches greedily to the LAST @ in the token so an unescaped
# literal @ inside a pasted password is fully redacted (leaning toward
# over-redaction of the host rather than a partial password leak).
_PASSWORD_URL_RE = re.compile(r"(://[^:/\s@]*:)[^\s]+@")
_PASSWORD_KV_RE = re.compile(r"(password\s*=\s*)('[^']*'|[^\s]+)", re.IGNORECASE)


def psycopg_import_error() -> Optional[str]:
    """Return the psycopg import error message, or None if it imports cleanly.

    Mirrors :func:`geoint_server.vector_ops.geopandas_import_error` so callers
    can log *why* the PostGIS runtime is unavailable.
    """
    try:
        import psycopg  # noqa: F401
    except Exception as exc:  # noqa: BLE001 - report any import failure
        return str(exc)
    return None


def _import_psycopg() -> Any:
    import psycopg
    import psycopg.types.json  # noqa: F401 - make psycopg.types.json.Json reachable

    return psycopg


def _sanitize_error(message: str) -> str:
    """Scrub password material from an error message before returning it.

    psycopg errors normally do not include credentials, but a malformed
    connection string can be echoed back verbatim by the URL parser, so every
    outbound detail is scrubbed of ``user:password@`` URL segments and
    ``password=...`` keyword pairs.
    """
    scrubbed = _PASSWORD_URL_RE.sub(r"\1****@", message)
    return _PASSWORD_KV_RE.sub(r"\1****", scrubbed)


class PostgisTablesRequest(BaseModel):
    """Request body for listing the editable spatial tables of a database."""

    connection: str


class PostgisReadRequest(BaseModel):
    """Request body for reading one PostGIS table as WGS84 GeoJSON."""

    connection: str
    schema_name: str = "public"
    table: str


class PostgisWriteRequest(BaseModel):
    """Request body for committing edited features back to a PostGIS table."""

    connection: str
    schema_name: str = "public"
    table: str
    geojson: dict
    # Primary-key values the edit session started from (the last read). When
    # provided, deletions are scoped to these keys, so rows inserted by another
    # session between the read and this save survive. When omitted, every row
    # absent from the payload is deleted (full-table diff).
    baseline_keys: Optional[list] = None


def _connect(connection: str) -> Any:
    """Open a psycopg connection with a bounded statement timeout.

    Args:
        connection: A libpq connection string (URI or keyword/value form).

    Returns:
        An open psycopg connection.

    Raises:
        HTTPException: The connection string is empty or the connection fails.
    """
    if not connection or not connection.strip():
        raise HTTPException(status_code=400, detail="connection is required")
    psycopg = _import_psycopg()
    try:
        return psycopg.connect(
            connection.strip(),
            connect_timeout=10,
            options=f"-c statement_timeout={_STATEMENT_TIMEOUT_MS}",
        )
    except Exception as exc:  # noqa: BLE001 - surface a stable, scrubbed error
        raise HTTPException(
            status_code=400,
            detail=f"Could not connect to PostgreSQL: {_sanitize_error(str(exc))}",
        ) from exc


def _table_info(conn: Any, schema: str, table: str) -> dict[str, Any]:
    """Resolve geometry column, SRID, primary key and columns from the catalogs.

    The client only names the schema and table; every identifier used in the
    generated SQL comes from the database's own catalogs, so a request cannot
    smuggle SQL through column names.

    Args:
        conn: An open psycopg connection.
        schema: Schema name as stored in ``geometry_columns``.
        table: Table name as stored in ``geometry_columns``.

    Returns:
        A dict with ``geometry_column``, ``srid``, ``primary_key`` (None when
        the table has no usable single-column key), ``pk_is_generated`` and
        ``columns`` (non-geometry column names, in table order).

    Raises:
        HTTPException: The table is not a registered spatial table.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT f_geometry_column, srid
            FROM geometry_columns
            WHERE f_table_schema = %s AND f_table_name = %s
            ORDER BY f_geometry_column
            """,
            (schema, table),
        )
        geom_rows = cur.fetchall()
        if not geom_rows:
            raise HTTPException(
                status_code=404,
                detail=f"Spatial table not found: {schema}.{table}",
            )
        geometry_column, srid = geom_rows[0][0], int(geom_rows[0][1] or 0)
        # A table can register several geometry columns; the layer edits only
        # the first, and the others must not leak into the attribute list (they
        # would be read as WKB hex and written back as text).
        all_geometry_columns = {row[0] for row in geom_rows}

        # Single-column primary key, if any. Composite keys are unsupported for
        # write-back (reported as no key), matching the issue's MVP scope.
        cur.execute(
            """
            SELECT a.attname,
                   (a.attidentity <> '' OR a.atthasdef) AS has_default,
                   a.attidentity = 'a' AS always_identity
            FROM pg_index i
            JOIN pg_class c ON c.oid = i.indrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY(i.indkey)
            WHERE i.indisprimary AND n.nspname = %s AND c.relname = %s
            """,
            (schema, table),
        )
        pk_rows = cur.fetchall()
        primary_key = pk_rows[0][0] if len(pk_rows) == 1 else None
        pk_is_generated = bool(pk_rows[0][1]) if len(pk_rows) == 1 else False
        pk_always_identity = bool(pk_rows[0][2]) if len(pk_rows) == 1 else False

        cur.execute(
            """
            SELECT column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = %s AND table_name = %s
            ORDER BY ordinal_position
            """,
            (schema, table),
        )
        column_rows = [row for row in cur.fetchall() if row[0] not in all_geometry_columns]
        columns = [name for name, _ in column_rows]
        # data_type distinguishes native arrays ('ARRAY') from json/jsonb, so
        # the write path can bind a Python list correctly for each.
        column_types = dict(column_rows)

    return {
        "geometry_column": geometry_column,
        "srid": srid,
        "primary_key": primary_key,
        "pk_is_generated": pk_is_generated,
        "pk_always_identity": pk_always_identity,
        "columns": columns,
        "column_types": column_types,
    }


def _require_psycopg() -> None:
    import_error = psycopg_import_error()
    if import_error is not None:
        logger.info("psycopg runtime unavailable: %s", import_error)
        raise HTTPException(
            status_code=503,
            detail="psycopg is not installed in the sidecar.",
        )


def _json_safe(value: Any) -> Any:
    """Convert a database cell to a JSON-serializable value.

    Recurses into containers so e.g. a ``date[]`` array column serializes as a
    list of ISO strings rather than failing JSON encoding.
    """
    if value is None or isinstance(value, (bool, float, str)):
        return value
    if isinstance(value, int):
        # Integers beyond JavaScript's safe range would be silently rounded by
        # the client's JSON.parse — fatal for a bigint primary key, whose
        # rounded value would no longer match any row on write-back. Serialize
        # such values as strings (like uuid/date already are).
        return value if -(2**53) < value < 2**53 else str(value)
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (bytes, memoryview)):
        return bytes(value).hex()
    # datetime/date/time/Decimal/UUID and anything else stringify cleanly.
    return str(value)


def _geometry_param(sql: Any, srid: int) -> Any:
    """Build the SQL expression that binds a GeoJSON geometry parameter.

    The bound value is GeoJSON text (WGS84). For a projected table the geometry
    is transformed back into the stored SRID so the source keeps its CRS,
    mirroring the GeoPackage write-back behavior.
    """
    if srid in (0, 4326):
        # ST_GeomFromGeoJSON yields SRID 4326; an srid-0 column needs the
        # geometry re-stamped as "unknown" or the typmod check rejects it.
        return sql.SQL("ST_SetSRID(ST_GeomFromGeoJSON(%s), {srid})").format(srid=sql.Literal(srid))
    return sql.SQL("ST_Transform(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326), {srid})").format(
        srid=sql.Literal(srid)
    )


