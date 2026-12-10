"""Shared door for the ingestion container's machine routes (/internal/v1/*): its own bearer token, fail closed, no person signs in here.

They are public to the access guard ONLY because each route depends on `collector_only`; they sit outside every guarded URL prefix and behind the
front-end proxy's /internal block, so they are reachable only on the private network.
"""
from __future__ import annotations

import hmac
import os
from typing import Any

from fastapi import Header, HTTPException
from pydantic import BaseModel, Field

MAX_UNITS = 500


def collector_only(authorization: str = Header(default="")) -> None:
    want = os.environ.get("GEOINT_INGEST_TOKEN", "")
    got = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    if not want or not hmac.compare_digest(got.encode(), want.encode()):
        raise HTTPException(status_code=401, detail="collector token required")


class Units(BaseModel):
    units: list[dict[str, Any]] = Field(..., max_length=MAX_UNITS)
