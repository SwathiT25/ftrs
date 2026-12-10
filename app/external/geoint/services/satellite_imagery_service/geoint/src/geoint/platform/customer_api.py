"""Identity-free customer-module discovery endpoint (public by design).

``GET /customer`` (browser path ``/sidecar/customer``) tells the shell which customer module, if any,
is active so it can load the matching UI and brand the login screen. ``GET /customers`` lists every
customer registered with this GeoInt (see ``customer_registry``). Neither returns users, secrets or permissions.
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter

from .. import sdk
from .customer_registry import registry

router = APIRouter(tags=["customer"])


@router.get("/customer")
def customer_info() -> dict[str, Any]:
    runtime = sdk.current()
    info = runtime.public_info()
    if info is None:
        return {"customer": None}
    return {"customer": asdict(info)}


@router.get("/customers")
def customer_registry() -> dict[str, Any]:
    """Every customer module registered with this GeoInt, and which one is active (identity-free, public)."""
    active = sdk.current().id
    return {
        "active": active or None,
        "customers": [asdict(item) for item in registry.list(active)],
    }
