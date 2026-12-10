"""Fail-closed check of the security switches that can silently weaken authentication.

With ``APP_ENV=production`` the process refuses to start when any of these is unsafe. Outside production the same
problems are logged loudly as warnings, so a mistake is never silent. Pure functions over a mapping: easy to test.
"""
from __future__ import annotations

import logging
from typing import Iterable, Mapping, Optional

logger = logging.getLogger(__name__)

_FALSE = {"0", "false", "no", "off", "disabled"}
_PROD = {"production", "prod"}
MIN_SECRET_LENGTH = 32


class UnsafeConfiguration(RuntimeError):
    """Raised at start-up in production when a security switch is unsafe."""


def is_production(env: Mapping[str, str]) -> bool:
    return (env.get("APP_ENV") or "").strip().lower() in _PROD


def _get(env: Mapping[str, str], name: str) -> str:
    return (env.get(name) or "").strip()


def find_problems(env: Mapping[str, str], *, effective_access_mode: Optional[str] = None) -> tuple[list[str], list[str]]:
    """Return ``(errors, warnings)``. Errors are fatal in production."""
    errors: list[str] = []
    warnings: list[str] = []

    if _get(env, "AUTH_ENFORCED").lower() in _FALSE:
        errors.append("AUTH_ENFORCED is switched off: every request would be treated as authenticated")

    if _get(env, "MEDIA_DEV_BEARER_TOKEN"):
        errors.append("MEDIA_DEV_BEARER_TOKEN is set: a development bearer token must never exist in production")

    mode = (effective_access_mode or _get(env, "GEOINT_ACCESS_MODE") or "enforce").lower()
    if mode != "enforce":
        errors.append(f"GEOINT_ACCESS_MODE is {mode!r}: access control must be 'enforce'")

    if "GEOINT_CUSTOMER" in env and not _get(env, "GEOINT_CUSTOMER"):
        errors.append("GEOINT_CUSTOMER is empty: that starts the open workstation with no login at all")

    roots = _get(env, "GEOINT_CONVERSION_ROOTS")
    if not roots:
        errors.append("GEOINT_CONVERSION_ROOTS is empty: file conversion could read or overwrite any path in the container")
    elif any(r.strip() in ("/", "") for r in roots.split(":")):
        errors.append("GEOINT_CONVERSION_ROOTS contains '/': it must name specific data folders")

    if _get(env, "GEOINT_SSO_MODE").lower() in ("production", "development"):
        secret = _get(env, "GEOINT_SSO_CLIENT_SECRET")
        if len(secret) < MIN_SECRET_LENGTH:
            errors.append("GEOINT_SSO_CLIENT_SECRET (SNSF_SSO_GEOINT_SECRET on the SNSF side) is required and must be "
                          f"{MIN_SECRET_LENGTH}+ characters when single sign-in is on")
        if _get(env, "GEOINT_SSO_MODE").lower() == "development":
            errors.append("GEOINT_SSO_MODE=development accepts SNSF passwords on GeoInt's own login screen; use 'production'")

    if not _get(env, "GEOINT_ACCESS_ALLOWED_ORIGINS") and not (_get(env, "GEOINT_PUBLIC_BASE_URL") or _get(env, "FORTRESS_PUBLIC_BASE_URL")):
        errors.append("GEOINT_ACCESS_ALLOWED_ORIGINS is empty: the browser-origin (CSRF) check needs the list of addresses users open GeoInt at")

    for name in ("GEOINT_EMBED_ORIGINS", "API_CORS_ORIGINS", "GEOINT_RAG_CORS_ORIGINS"):
        if _get(env, name) == "*":
            warnings.append(f"{name}=* trusts every website; list the real origins instead")

    return errors, warnings


def enforce(env: Mapping[str, str], *, effective_access_mode: Optional[str] = None, log: Optional[Iterable] = None) -> None:
    """Refuse to start (production) or warn (anywhere else) on unsafe security switches."""
    errors, warnings = find_problems(env, effective_access_mode=effective_access_mode)
    for w in warnings:
        logger.warning("SECURITY CONFIG: %s", w)
    if not errors:
        return
    if is_production(env):
        message = "Refusing to start with APP_ENV=production: " + "; ".join(errors)
        logger.critical(message)
        raise UnsafeConfiguration(message)
    for e in errors:
        logger.warning("SECURITY CONFIG (would be fatal with APP_ENV=production): %s", e)
