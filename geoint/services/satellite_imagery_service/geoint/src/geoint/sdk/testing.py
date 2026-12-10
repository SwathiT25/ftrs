"""SDK contract checks that any customer adapter must pass.

Usage in a customer module's CI::

    from geoint.sdk.testing import validate_mosaic_backend
    assert validate_mosaic_backend(MyBackend()) == []

The checks are structural and consistency checks; they do not need production data.
"""
from __future__ import annotations

from typing import Any

from .ports import AccessPolicy, MosaicBackend
from .types import HealthCheckResult, PermissionSpec, RoleTemplate

_LOCATION_KEYS = {"location_id", "location_name"}
_MOSAIC_KEYS = {"mosaic_id", "location_id", "acquisition_date", "zoom_level", "mosaic_path"}
_CHANGE_KEYS = {"change_id", "location_id"}
_SOURCES = ("historical", "live")


def _missing(row: Any, required: set[str]) -> set[str]:
    return required - set(row) if isinstance(row, dict) else required


def validate_mosaic_backend(backend: Any) -> list[str]:
    """Return a list of contract violations (empty list == conforming)."""
    problems: list[str] = []
    if not isinstance(backend, MosaicBackend):
        return ["object does not implement the MosaicBackend port (missing methods)"]

    try:
        backend.ensure_schema()
    except Exception as exc:
        problems.append(f"ensure_schema() raised {type(exc).__name__}: {exc}")
        return problems

    known_location_ids: set[int] = set()
    for source in _SOURCES:
        try:
            locations = backend.locations(source)  # type: ignore[arg-type]
        except Exception as exc:
            problems.append(f"locations({source!r}) raised {type(exc).__name__}: {exc}")
            continue
        if not isinstance(locations, list):
            problems.append(f"locations({source!r}) must return a list")
            continue
        for row in locations:
            miss = _missing(row, _LOCATION_KEYS)
            if miss:
                problems.append(f"locations({source!r}) row missing keys {sorted(miss)}")
                break
            known_location_ids.add(int(row["location_id"]))

        try:
            mosaics = backend.mosaics(source)  # type: ignore[arg-type]
            counts = backend.mosaic_counts(source)  # type: ignore[arg-type]
        except Exception as exc:
            problems.append(f"mosaics/mosaic_counts({source!r}) raised {type(exc).__name__}: {exc}")
            continue
        per_location: dict[int, int] = {}
        for row in mosaics:
            miss = _missing(row, _MOSAIC_KEYS)
            if miss:
                problems.append(f"mosaics({source!r}) row missing keys {sorted(miss)}")
                break
            per_location[int(row["location_id"])] = per_location.get(int(row["location_id"]), 0) + 1
        if per_location != {int(k): int(v) for k, v in counts.items()}:
            problems.append(f"mosaic_counts({source!r}) is inconsistent with mosaics({source!r})")
        for row in mosaics[:3]:
            single = backend.mosaic(int(row["mosaic_id"]))
            if not single or int(single["mosaic_id"]) != int(row["mosaic_id"]):
                problems.append(f"mosaic({row['mosaic_id']}) does not return the row listed by mosaics({source!r})")
            elif int(single["location_id"]) != int(row["location_id"]):
                problems.append(f"mosaic({row['mosaic_id']}) location_id differs from mosaics({source!r})")
        if mosaics:
            first_location = int(mosaics[0]["location_id"])
            filtered = backend.mosaics(source, first_location)  # type: ignore[arg-type]
            if any(int(r["location_id"]) != first_location for r in filtered):
                problems.append(f"mosaics({source!r}, location_id) returned rows of other locations")
        try:
            for row in backend.changes(source)[:5]:  # type: ignore[arg-type]
                miss = _missing(row, _CHANGE_KEYS)
                if miss:
                    problems.append(f"changes({source!r}) row missing keys {sorted(miss)}")
                    break
        except Exception as exc:
            problems.append(f"changes({source!r}) raised {type(exc).__name__}: {exc}")

    try:
        if backend.mosaic(-9_223_372_036_854_775_000) is not None:
            problems.append("mosaic(<unknown id>) must return None")
    except Exception as exc:
        problems.append(f"mosaic(<unknown id>) raised {type(exc).__name__}: {exc}")

    try:
        health = backend.health()
        if not isinstance(health, list) or not all(isinstance(h, HealthCheckResult) for h in health):
            problems.append("health() must return list[HealthCheckResult]")
    except Exception as exc:
        problems.append(f"health() raised {type(exc).__name__}: {exc}")
    return problems


def validate_access_policy(policy: Any, *, known_permissions: set[str]) -> list[str]:
    """Check an AccessPolicy's roles only reference known permissions and are well-formed."""
    problems: list[str] = []
    if not isinstance(policy, AccessPolicy):
        return ["object does not implement the AccessPolicy port"]
    own = set()
    for perm in policy.permissions():
        if not isinstance(perm, PermissionSpec):
            problems.append(f"permissions() must yield PermissionSpec, got {type(perm).__name__}")
            continue
        own.add(perm.permission_id)
    universe = known_permissions | own
    seen_roles: set[str] = set()
    for role in policy.roles():
        if not isinstance(role, RoleTemplate):
            problems.append(f"roles() must yield RoleTemplate, got {type(role).__name__}")
            continue
        if role.role_id in seen_roles:
            problems.append(f"duplicate role id {role.role_id!r}")
        seen_roles.add(role.role_id)
        for perm in role.permissions:
            if perm != "*" and perm not in universe:
                problems.append(f"role {role.role_id!r} references unknown permission {perm!r}")
        for perm in role.exclude:
            if perm not in universe:
                problems.append(f"role {role.role_id!r} excludes unknown permission {perm!r}")
    settings = policy.settings()
    if not isinstance(settings, dict):
        problems.append("settings() must return a dict")
    return problems
