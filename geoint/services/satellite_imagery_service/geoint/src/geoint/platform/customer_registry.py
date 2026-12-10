"""Customer registry: every customer module this GeoInt install knows about.

GeoInt is the master platform; each customer is a module that plugs into it. The registry is the one place that
finds those modules, validates them against the SDK, and answers "which customers exist, and which one is active".

A module is registered, in order of precedence, through
(1) the ``geoint.modules`` entry-point group (what ``pip install services/<customer>`` provides),
(2) the explicit dotted path in ``GEOINT_CUSTOMER_MODULE`` (``package.module:function``),
(3) ``register()`` called by code (tests, future runtime loading),
(4) the conventional import ``<normalised_name>.module:build_manifest`` for the configured customer only.

Only the *active* customer (``GEOINT_CUSTOMER``) has its routes, jobs and login mounted today. Listing the others is
read-only and side-effect free: a customer that fails to import is reported with its error, never raised.
"""
from __future__ import annotations

import importlib
import logging
import os
import re
import threading
from dataclasses import dataclass
from importlib import metadata
from typing import Callable, Optional

from ..sdk import SDK_VERSION, ModuleManifest

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "geoint.modules"
Builder = Callable[[], ModuleManifest]


class CustomerModuleError(RuntimeError):
    """A configured customer module is missing, incompatible or invalid."""


def normalise(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")


def sdk_satisfies(spec: str) -> bool:
    spec = (spec or "").strip()
    if not spec:
        return True
    try:
        from packaging.specifiers import SpecifierSet
        from packaging.version import Version

        return Version(SDK_VERSION) in SpecifierSet(spec)
    except Exception:  # pragma: no cover - packaging is always present with pip
        major = int(SDK_VERSION.split(".")[0])
        return f"<{major + 1}" in spec.replace(" ", "") or f">={major}" in spec.replace(" ", "")


@dataclass(frozen=True)
class RegisteredCustomer:
    """Identity-free description of one registered customer module (safe to show before login)."""

    id: str
    display_name: str
    version: str
    requires_sdk: str
    source: str                 # entry_point | environment | registered | conventional
    compatible: bool            # the module's SDK range accepts this GeoInt
    active: bool
    error: Optional[str] = None


class CustomerRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._registered: dict[str, tuple[Builder, str]] = {}   # normalised id -> (builder, source)
        self._manifests: dict[str, ModuleManifest] = {}
        self._errors: dict[str, str] = {}

    # ------------------------------------------------------------------ registration
    def register(self, name: str, builder: Builder, *, source: str = "registered") -> None:
        key = normalise(name)
        if not key:
            raise CustomerModuleError("A customer module needs a non-empty name")
        with self._lock:
            self._registered[key] = (builder, source)
            self._manifests.pop(key, None)
            self._errors.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._registered.clear()
            self._manifests.clear()
            self._errors.clear()

    # ------------------------------------------------------------------ discovery
    def _entry_points(self) -> dict[str, metadata.EntryPoint]:
        try:
            eps = metadata.entry_points(group=ENTRY_POINT_GROUP)
        except TypeError:  # pragma: no cover - very old importlib.metadata
            eps = metadata.entry_points().get(ENTRY_POINT_GROUP, [])
        return {normalise(ep.name): ep for ep in eps}

    def _builder_from_environment(self) -> Optional[Builder]:
        explicit = os.environ.get("GEOINT_CUSTOMER_MODULE", "").strip()
        if not explicit:
            return None
        mod_name, _, func = explicit.partition(":")
        return getattr(importlib.import_module(mod_name), func or "build_manifest")

    def builder_for(self, name: str) -> Builder:
        """The builder for ``name``; raises ``CustomerModuleError`` if the customer is not installed."""
        wanted = normalise(name)
        with self._lock:
            if wanted in self._registered:
                return self._registered[wanted][0]
        entry = self._entry_points().get(wanted)
        if entry is not None:
            return entry.load()
        explicit = self._builder_from_environment()
        if explicit is not None:
            return explicit
        conventional = f"{wanted}.module"
        try:
            module = importlib.import_module(conventional)
        except ModuleNotFoundError as exc:
            if exc.name not in {wanted, conventional}:
                raise  # a real import error *inside* the module: do not hide it
            raise CustomerModuleError(
                f"Customer module {name!r} is configured (GEOINT_CUSTOMER) but not installed. "
                f"Install it (pip install services/<customer>) or set GEOINT_CUSTOMER= (empty) "
                f"to run GeoInt without a customer module."
            ) from exc
        return getattr(module, "build_manifest")

    def manifest_for(self, name: str) -> ModuleManifest:
        """Build (once) and return the manifest for ``name``."""
        key = normalise(name)
        with self._lock:
            cached = self._manifests.get(key)
        if cached is not None:
            return cached
        manifest = self.builder_for(name)()
        with self._lock:
            self._manifests[key] = manifest
        return manifest

    # ------------------------------------------------------------------ listing
    def known_ids(self) -> list[str]:
        with self._lock:
            ids = set(self._registered)
        ids |= set(self._entry_points())
        return sorted(ids)

    def list(self, active_id: str = "") -> list[RegisteredCustomer]:
        """Every discoverable customer. Never raises: a broken module is listed with its error."""
        active = normalise(active_id)
        out: list[RegisteredCustomer] = []
        for key in self.known_ids():
            with self._lock:
                source = self._registered[key][1] if key in self._registered else "entry_point"
            try:
                manifest = self.manifest_for(key)
                out.append(RegisteredCustomer(
                    id=manifest.id, display_name=manifest.display_name, version=manifest.version,
                    requires_sdk=manifest.requires_sdk, source=source,
                    compatible=sdk_satisfies(manifest.requires_sdk), active=normalise(manifest.id) == active,
                ))
            except Exception as exc:  # noqa: BLE001 - listing must survive any one bad module
                logger.warning("Customer module %s could not be inspected: %s", key, exc)
                out.append(RegisteredCustomer(
                    id=key, display_name=key, version="", requires_sdk="", source=source,
                    compatible=False, active=key == active, error=f"{type(exc).__name__}: {exc}"[:300],
                ))
        return out


registry = CustomerRegistry()

__all__ = ["CustomerModuleError", "CustomerRegistry", "RegisteredCustomer", "normalise", "registry", "sdk_satisfies"]
