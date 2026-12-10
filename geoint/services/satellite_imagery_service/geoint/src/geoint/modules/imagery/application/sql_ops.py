"""Spatial SQL sidecar endpoints (Apache Sedona / SedonaDB).

These endpoints back the "Apache Sedona" engine of the SQL Workspace. They run
Sedona spatial SQL on SedonaDB (``apache-sedona[db]``), the single-node Rust
engine, registering each loaded layer as a named view. SedonaDB is an optional
dependency (the ``sedona`` extra): when it is not installed, ``/sql/status``
reports ``available: false`` and the desktop app falls back to the in-browser
CereusDB (WebAssembly) engine.

The query logic lives in :mod:`geoint_server.sedona_ops`; this module is only
the HTTP boundary, mapping its exceptions to HTTP status codes.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

try:
    from geoint.modules.imagery.infrastructure import sedona_ops
    from geoint.modules.imagery.infrastructure.sedona_ops import SqlInputTooLarge
except ImportError:
    from geoint_server import sedona_ops
    from geoint_server.sedona_ops import SqlInputTooLarge

logger = logging.getLogger(__name__)


class SqlLayer(BaseModel):
    name: str
    geojson: Optional[dict] = None


class SqlRunRequest(BaseModel):
    sql: str
    layers: list[SqlLayer] = []


