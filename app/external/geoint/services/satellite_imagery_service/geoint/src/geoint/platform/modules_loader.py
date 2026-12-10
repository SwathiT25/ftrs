"""Customer-module discovery and validation.

``GEOINT_CUSTOMER`` selects the customer module for this deployment:

* unset            -> ``Fortress_SICD`` (today's behaviour)
* empty string     -> no module: GeoInt runs as the open, login-free workstation
* any other value  -> that module

A module is found, in order, through (1) the ``geoint.modules`` entry-point
group, (2) the explicit dotted path in ``GEOINT_CUSTOMER_MODULE``
(``package.module:function``), (3) the conventional import
``<normalised_name>.module:build_manifest`` (dev checkouts put
``services/<name>/src`` on ``PYTHONPATH``).

A configured module that cannot be loaded aborts startup with a precise
message: refusing to start is safer than silently serving a half-working app.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Callable

from ..sdk import SDK_VERSION, CustomerRuntime, ModuleManifest
from .customer_registry import (  # noqa: F401  (re-exported: callers and tests import these from here)
    ENTRY_POINT_GROUP,
    CustomerModuleError,
    normalise,
    registry,
    sdk_satisfies as _sdk_satisfies,
)

logger = logging.getLogger(__name__)

DEFAULT_CUSTOMER = "Fortress_SICD"
VALID_ACCESS_MODES = ("off", "shadow", "enforce")


def configured_customer() -> str:
    raw = os.environ.get("GEOINT_CUSTOMER")
    if raw is None:
        return DEFAULT_CUSTOMER
    return raw.strip()


def _find_builder(name: str) -> Callable[..., ModuleManifest]:
    return registry.builder_for(name)


def _validate(manifest: ModuleManifest, requested: str) -> None:
    if not isinstance(manifest, ModuleManifest):
        raise CustomerModuleError(f"Customer module {requested!r} did not return a ModuleManifest")
    if normalise(manifest.id) != normalise(requested):
        raise CustomerModuleError(
            f"Customer module id mismatch: GEOINT_CUSTOMER={requested!r} but the module declares {manifest.id!r}"
        )
    if not _sdk_satisfies(manifest.requires_sdk):
        raise CustomerModuleError(
            f"Customer module {manifest.id!r} requires SDK {manifest.requires_sdk!r} but GeoInt provides {SDK_VERSION}"
        )
    names = [r.name for r in manifest.routers]
    if len(set(names)) != len(names):
        raise CustomerModuleError(f"Customer module {manifest.id!r} declares duplicate router slots: {names}")
    if manifest.mosaic_backend is not None:
        from ..sdk import MosaicBackend

        if not isinstance(manifest.mosaic_backend, MosaicBackend):
            raise CustomerModuleError(f"Customer module {manifest.id!r}: mosaic_backend does not implement the MosaicBackend port")
    if manifest.access_policy is not None:
        from ..sdk import AccessPolicy

        if not isinstance(manifest.access_policy, AccessPolicy):
            raise CustomerModuleError(f"Customer module {manifest.id!r}: access_policy does not implement the AccessPolicy port")


def resolve_access_mode(raw_settings: dict[str, Any]) -> str:
    env = os.environ.get("GEOINT_ACCESS_MODE", "").strip().lower()
    mode = env or str(raw_settings.get("mode", "off")).strip().lower() or "off"
    if mode not in VALID_ACCESS_MODES:
        raise CustomerModuleError(f"Invalid access mode {mode!r}; expected one of {VALID_ACCESS_MODES}")
    return mode


def load_customer_runtime() -> CustomerRuntime:
    """Return the runtime for this process (the null runtime for GeoInt-only)."""
    name = configured_customer()
    data_dir = os.environ.get("GEOINT_CUSTOMER_DATA_DIR", "/data/customer")
    if not name:
        logger.info("GEOINT_CUSTOMER is empty: starting GeoInt without a customer module (open workstation)")
        return CustomerRuntime(data_dir=data_dir)

    manifest = _find_builder(name)()
    _validate(manifest, name)
    from .engines import expand_engines

    manifest = expand_engines(manifest)

    raw_settings: dict[str, Any] = {}
    if manifest.access_policy is not None:
        raw_settings = dict(manifest.access_policy.settings())
    settings = dict(raw_settings)
    settings["mode"] = resolve_access_mode(raw_settings)

    runtime = CustomerRuntime(manifest=manifest, access_settings=settings, data_dir=data_dir)
    logger.info("Customer module %s %s loaded (access mode: %s)", manifest.id, manifest.version, settings["mode"])
    return runtime
