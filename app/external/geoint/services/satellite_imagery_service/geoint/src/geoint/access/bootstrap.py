"""Assembles one AccessEngine for the loaded customer module.

``build_access_engine(runtime)`` is the ONLY entry point core uses, and only when the module's access mode is
not ``off`` -- so a GeoInt-only deployment (or ``off``) never imports this package.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hmac
import logging
import os
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlparse

from ..platform.guards import Guard
from ..sdk import CustomerRuntime
from . import crypto
from .db import Store
from .errors import ConfigurationError
from .middleware import AccessGuard
from .models import Principal
from .policy import PolicyTable, build_policy_table
from .service import AccessService
from .settings import AccessSettings, parse_access_settings
from .util import parse_cidrs

logger = logging.getLogger("geoint.access")

MAINTENANCE_INTERVAL_SECONDS = 6 * 3600

# Default UI profiles. They mirror frontend/fortress/admin-profile.json (the locked tactical cockpit) and the
# unrestricted GIS workstation. A module may override them through ``module.defaults.json -> ui``.
_TACTICAL_MENUS = ["project", "edit", "view", "addData", "processing", "controls", "plugins"]
_ADMIN_PERMS = ("geoint.admin.users", "geoint.admin.regions", "geoint.admin.audit", "geoint.admin.system")


def _origin(url: str) -> str:
    p = urlparse(url.strip())
    return f"{p.scheme}://{p.netloc}".lower() if p.scheme and p.netloc else ""


class AccessEngine:
    def __init__(self, *, runtime: CustomerRuntime, settings: AccessSettings, service: AccessService,
                 policies: PolicyTable, secure_cookie_default: bool = False):
        self.runtime = runtime
        self.manifest = runtime.manifest
        self.module_id = runtime.manifest.id
        self.settings = settings
        self.service = service
        self.policies = policies
        self.region_resolvers: Mapping[str, Callable[[str], Optional[int]]] = dict(runtime.manifest.region_resolvers)
        self.cookie_names = (f"__Host-{self.module_id}_session", f"{self.module_id}_session")
        self.trusted_proxies = parse_cidrs(
            [c.strip() for c in os.environ.get("GEOINT_TRUSTED_PROXIES", "").split(",") if c.strip()]
            or ["127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"])
        self.allowlist_networks = parse_cidrs(settings.ip_allowlist)
        self._configured_origins = {o for o in (_origin(x) for x in os.environ.get("GEOINT_ACCESS_ALLOWED_ORIGINS", "").split(",")) if o}
        public = os.environ.get("GEOINT_PUBLIC_BASE_URL") or os.environ.get("FORTRESS_PUBLIC_BASE_URL") or ""
        if public and _origin(public):
            self._configured_origins.add(_origin(public))
        self._warned_origins = False
        self.router = None
        self._maintenance_task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------------------------------- helpers
    @staticmethod
    def csrf_equal(a: str, b: str) -> bool:
        return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))

    def allowed_origins(self, scope: Mapping[str, Any]) -> set[str]:
        """Browser origins allowed to make unsafe requests. When addresses are configured
        (GEOINT_ACCESS_ALLOWED_ORIGINS / the public base URL) ONLY those are trusted: ``X-Forwarded-Host`` and ``Host``
        are client-supplied, so they are never trusted then. With nothing configured (development) the request's own
        host is accepted, as before, and a warning is logged once."""
        if self._configured_origins:
            return set(self._configured_origins)
        if not self._warned_origins:
            self._warned_origins = True
            logger.warning("GEOINT_ACCESS_ALLOWED_ORIGINS is not set: trusting the request's own Host/X-Forwarded-Host for the origin check")
        out: set[str] = set()
        hdr = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        proto = hdr.get("x-forwarded-proto", scope.get("scheme", "http")).split(",")[0].strip()
        for host in (hdr.get("x-forwarded-host"), hdr.get("host")):
            if host:
                out.add(f"{proto}://{host.split(',')[0].strip()}".lower())
        return out

    def guard(self) -> Guard:
        # The module's own URL prefix (it hosts /access/*) is always in scope: a module cannot forget to protect its
        # own admin API, whatever else its manifest declares.
        scope = self.manifest.guard_scope
        prefix = (self.manifest.api_prefix or "").rstrip("/")
        if prefix and prefix not in scope.prefixes:
            scope = dataclasses.replace(scope, prefixes=(*scope.prefixes, prefix))
        return Guard(domain_id=self.module_id, scope=scope, middleware=lambda app: AccessGuard(app, self),
                     include_shared_gis=self.settings.protect_core_gis)

    # ------------------------------------------------------------------------------------- UI profile
    def ui_profile(self, p: Principal) -> dict[str, Any]:
        perms = p.permissions
        override = (self.runtime.defaults or {}).get("ui", {})
        gis = "geoint.gis.workspace" in perms
        tactical = any(x.endswith(".workspace.tactical") for x in perms)
        persona = "gis" if gis else "tactical" if tactical else "viewer"
        admin_entry = any(x in perms for x in _ADMIN_PERMS)
        if gis:
            profile = {"enabled": False, "hiddenMenus": [], "layout": {"layerPanelVisible": True, "stylePanelVisible": True, "browserPanelVisible": True,
                                                                         "quickToolbarVisible": True, "settingsVisible": True, "fortressVisible": True}}
        else:
            profile = {"enabled": True, "hiddenMenus": list(_TACTICAL_MENUS),
                       "layout": {"layerPanelVisible": True, "stylePanelVisible": False, "browserPanelVisible": False,
                                  "quickToolbarVisible": False, "settingsVisible": False, "fortressVisible": True}}
        profile.update({k: v for k, v in override.get(persona, {}).items() if k != "layout"})
        profile["layout"] = {**profile["layout"], **override.get(persona, {}).get("layout", {}), "adminEntry": admin_entry}
        return {"persona": persona, "ui": profile}

    def session_manifest(self, p: Principal) -> dict[str, Any]:
        info = self.runtime.public_info()
        manifest = {"authenticated": True, "mode": self.settings.mode, "csrf": p.csrf,
                    **self.service.principal_summary(p), **self.ui_profile(p),
                    "protectsSharedGis": self.settings.protect_core_gis, "externalEmailRecipients": self.settings.external_email_recipients,
                    "stepUpMinutes": self.settings.step_up_minutes, "stepUpUntil": p.step_up_until,
                    "sso": {**self.service.sso_info(), "snsfUserId": self.service.sso_subject(p.subject) if p.kind == "user" else None}}
        if info:
            manifest["customer"] = {"id": info.id, "displayName": info.display_name, "branding": info.branding,
                                    "terminology": info.terminology, "features": info.features}
        return manifest

    # ------------------------------------------------------------------------------------- engine <-> SDK wiring
    def _register_sdk_hooks(self) -> None:
        """Expose per-user alert read state and the recipient policy to GeoInt engines through the neutral SDK."""
        from ..sdk import scope

        svc = self.service

        class _ReadState(scope.ReadStateProvider):
            def read_ids(self, user_id: str) -> set[str]:
                return svc.all_read_alert_ids(user_id)

            def mark_read(self, user_id: str, alert_ids) -> int:
                return svc.mark_alerts_read(user_id, [str(a) for a in alert_ids])

        scope.set_read_state_provider(_ReadState())
        scope.set_password_confirmer(svc.confirm_password)
        if self.settings.external_email_recipients:
            scope.set_recipient_validator(None)
        else:
            def not_allowed(emails: list[str]) -> list[str]:
                known = svc.active_user_emails()
                return [e for e in emails if e.strip().lower() not in known]

            scope.set_recipient_validator(not_allowed)

    def _unregister_sdk_hooks(self) -> None:
        from ..sdk import scope

        scope.set_read_state_provider(None)
        scope.set_recipient_validator(None)
        scope.set_password_confirmer(None)

    # ------------------------------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self.service.start()
        self._register_sdk_hooks()
        email = os.environ.get("GEOINT_BOOTSTRAP_ADMIN_EMAIL", "").strip()
        password = os.environ.get("GEOINT_BOOTSTRAP_ADMIN_PASSWORD", "")
        if email and password and self.service._bootstrap_needed():
            try:
                self.service.bootstrap_admin(email, password)
                logger.warning("Bootstrapped the first administrator %s from the environment. REMOVE "
                               "GEOINT_BOOTSTRAP_ADMIN_EMAIL/GEOINT_BOOTSTRAP_ADMIN_PASSWORD now; the account must change its password at first login.", email)
            except Exception as exc:
                logger.error("Bootstrap administrator could not be created: %s (use `python -m geoint.access.cli create-admin`)", exc)
        elif self.service._bootstrap_needed():
            logger.warning("Access engine has no users yet: create the first administrator with "
                           "`python -m geoint.access.cli create-admin --email ...` (or set GEOINT_BOOTSTRAP_ADMIN_*).")
        try:
            result = self.service.maintenance()
            if not result["audit_ok"]:
                logger.error("AUDIT CHAIN VERIFICATION FAILED at startup: %s", result["audit_problems"][:5])
        except Exception:
            logger.exception("Access maintenance failed at startup")
        if not self.settings.protect_core_gis:
            logger.warning("access.protect_core_gis is false: the shared GIS APIs (/sql, /conversion, /postgis, ...) are OPEN by customer choice")

    async def _maintenance_loop(self) -> None:
        while True:
            await asyncio.sleep(MAINTENANCE_INTERVAL_SECONDS)
            try:
                result = await asyncio.to_thread(self.service.maintenance)
                if not result["audit_ok"]:
                    logger.error("AUDIT CHAIN VERIFICATION FAILED: %s", result["audit_problems"][:5])
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Access maintenance failed")

    def start_background(self) -> None:
        self._maintenance_task = asyncio.create_task(self._maintenance_loop())

    async def stop_background(self) -> None:
        self._unregister_sdk_hooks()
        self.service.sso_stop()
        if self._maintenance_task:
            self._maintenance_task.cancel()
            try:
                await self._maintenance_task
            except asyncio.CancelledError:
                pass
        self.service.store.close()


def _mailer() -> Callable[[str, str, list[str]], tuple[bool, str]]:
    def send(subject: str, body: str, to: list[str]) -> tuple[bool, str]:
        from ..infrastructure.email.smtp import send_smtp_email

        sender = os.environ.get("GEOINT_SMTP_USERNAME", "") or os.environ.get("GEOINT_SMTP_FROM", "")
        return send_smtp_email(subject, body, sender, to)

    return send


def _location_lookup(runtime: CustomerRuntime) -> Callable[[], list[dict[str, Any]]]:
    def lookup() -> list[dict[str, Any]]:
        backend = runtime.mosaic_backend
        if backend is None:
            return []
        rows: dict[int, dict[str, Any]] = {}
        for source in ("historical", "live"):
            try:
                for r in backend.locations(source):  # type: ignore[arg-type]
                    rows.setdefault(int(r["location_id"]), {"location_id": int(r["location_id"]), "location_name": r.get("location_name")})
            except Exception:
                logger.exception("location registry (%s) unavailable", source)
        return list(rows.values())

    return lookup


def make_store(runtime: CustomerRuntime, settings: Any, env: Mapping[str, str]) -> Store:
    """The module's access store. DuckDB (default) lives in the customer's own database, in the ``access`` schema."""
    data_dir = Path(runtime.data_dir or "/data/customer")
    engine = settings.store.engine
    if engine == "postgres":
        return Store("postgres", dsn=env.get("GEOINT_ACCESS_DSN", "").strip())
    if engine == "sqlite":
        return Store("sqlite", path=data_dir / settings.store.path)
    if settings.store.path:
        return Store("duckdb", path=data_dir / settings.store.path)
    declared = runtime.manifest.database_path() if runtime.manifest.database_path else None
    explicit = (env.get("GEOINT_ACCESS_DB_PATH") or "").strip()
    if explicit:
        return Store("duckdb", path=Path(explicit).expanduser())
    if declared:
        return Store("duckdb", path=Path(declared).expanduser())
    from ..platform.master_db import master_db_path

    return Store("duckdb", path=master_db_path())


def build_access_engine(runtime: CustomerRuntime, *, force: bool = False, env: Optional[Mapping[str, str]] = None) -> Optional[AccessEngine]:
    if not runtime.active or runtime.access_policy is None:
        return None
    env = os.environ if env is None else env
    mode_override = "shadow" if force and runtime.access_mode == "off" else None
    settings = parse_access_settings(runtime.access_settings, mode_override=mode_override)
    if settings.mode == "off" and not force:
        return None

    store = make_store(runtime, settings, env)
    secrets_ = crypto.load_secrets(env)

    info = runtime.public_info()
    service = AccessService(
        module_id=runtime.manifest.id, customer_id=runtime.manifest.id, policy=runtime.access_policy, settings=settings, store=store,
        secrets_=secrets_, data_dir=Path(runtime.data_dir or "/data/customer"), mailer=_mailer(), location_lookup=_location_lookup(runtime),
        public_base_url=(env.get("GEOINT_PUBLIC_BASE_URL") or env.get("FORTRESS_PUBLIC_BASE_URL") or ""),
        app_name=(info.branding.get("app_name") if info and info.branding else None) or (info.display_name if info else "GeoInt"),
    )
    policies = build_policy_table(runtime.manifest.api_prefix, runtime.manifest.route_policies)
    engine = AccessEngine(runtime=runtime, settings=settings, service=service, policies=policies)
    from .routes import build_router

    engine.router = build_router(engine)
    runtime.access_engine = engine
    return engine
