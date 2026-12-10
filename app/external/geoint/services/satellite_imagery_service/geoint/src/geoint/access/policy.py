"""Route policy registry: which permission (and region rule) each in-scope route requires.

Rules are keyed by (HTTP method, path *template*). The templates are normalised so that FastAPI's
``{change_run_id}`` and ``{id}`` compare equal, which lets the coverage test assert that EVERY route of
the assembled app has an explicit rule (deny by default).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence

from ..sdk import PolicySpec

_PARAM = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::path)?\}")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def normalise_template(template: str) -> str:
    """``/a/{x}/b/{y:path}`` -> ``/a/{}/b/{*}`` (names dropped; ``:path`` params keep a distinct marker)."""
    out = re.sub(r"\{[A-Za-z_][A-Za-z0-9_]*:path\}", "{*}", template)
    return re.sub(r"\{[A-Za-z_][A-Za-z0-9_]*\}", "{}", out)


@dataclass(frozen=True)
class Rule:
    methods: frozenset[str]
    template: str
    spec: PolicySpec
    regex: "re.Pattern[str]"
    param_names: tuple[str, ...]
    specificity: tuple[int, int]

    def match(self, method: str, path: str) -> Optional[dict[str, str]]:
        if method not in self.methods:
            return None
        m = self.regex.match(path)
        if not m:
            return None
        return dict(zip(self.param_names, m.groups()))


def _compile(template: str) -> tuple["re.Pattern[str]", tuple[str, ...]]:
    names: list[str] = []
    pattern = ""
    pos = 0
    for m in re.finditer(r"\{([A-Za-z_][A-Za-z0-9_]*)(:path)?\}", template):
        pattern += re.escape(template[pos:m.start()])
        names.append(m.group(1))
        pattern += "(.+)" if m.group(2) else "([^/]+)"
        pos = m.end()
    pattern += re.escape(template[pos:])
    return re.compile("^" + pattern + "/?$"), tuple(names)


class PolicyTable:
    def __init__(self, rules: Iterable[tuple[Iterable[str], str, PolicySpec]] = ()):
        self._rules: list[Rule] = []
        self._by_key: dict[tuple[str, str], Rule] = {}
        for methods, template, spec in rules:
            self.add(methods, template, spec)

    def add(self, methods: Iterable[str], template: str, spec: PolicySpec) -> None:
        methods = frozenset(m.upper() for m in methods)
        regex, names = _compile(template)
        literal = len(_PARAM.sub("", template))
        rule = Rule(methods, template, spec, regex, names, (-len(names), literal))
        for m in methods:
            key = (m, normalise_template(template))
            if key in self._by_key:
                raise ValueError(f"duplicate policy for {m} {template}")
            self._by_key[key] = rule
        self._rules.append(rule)
        # most specific first: fewer params, then more literal characters
        self._rules.sort(key=lambda r: r.specificity, reverse=True)

    def match(self, method: str, path: str) -> Optional[tuple[Rule, dict[str, str]]]:
        method = "GET" if method == "HEAD" else method
        for rule in self._rules:
            params = rule.match(method, path)
            if params is not None:
                return rule, params
        return None

    def for_template(self, method: str, template: str) -> Optional[Rule]:
        method = "GET" if method == "HEAD" else method
        return self._by_key.get((method, normalise_template(template)))

    def __len__(self) -> int:
        return len(self._rules)

    def templates(self) -> list[tuple[str, str]]:
        return sorted(self._by_key)


# --------------------------------------------------------------------------------------- the GeoInt table
def _spec(permission: Any = None, region: Optional[str] = None, *, public: bool = False, step_up: bool = False,
          restricted_ok: bool = False, roles_any: Optional[Sequence[str]] = None, nf: str = "Not Found") -> PolicySpec:
    return PolicySpec(permission=permission, region=region, public=public, step_up=step_up, restricted_ok=restricted_ok,
                      roles_any=tuple(roles_any) if roles_any else None, not_found=nf)


A = None  # shorthand: any authenticated caller


def geoint_rules(prefix: str) -> list[tuple[tuple[str, ...], str, PolicySpec]]:
    """Rules for every route GeoInt itself exposes. ``prefix`` is the module's public prefix (e.g. ``/fortress``)."""
    G, P, U, D = ("GET",), ("POST",), ("PUT",), ("DELETE",)
    adm_u, adm_r, adm_a, adm_s = "geoint.admin.users", "geoint.admin.regions", "geoint.admin.audit", "geoint.admin.system"
    scan_admin_roles = ("customer_admin", "platform_admin")
    ac = f"{prefix}/access"
    rules: list[tuple[tuple[str, ...], str, PolicySpec]] = [
        # ---------------------------------------------------------------- public / health / identity-free
        (G, "/health", _spec(public=True)), (G, "/api/v1/health", _spec(public=True)), (G, "/customer", _spec(public=True)), (G, "/customers", _spec(public=True)),
        (G, "/rag/health", _spec(public=True)), (G, "/rag/api/v1/health", _spec(public=True)),
        # ---------------------------------------------------------------- access routes (this module's own login)
        (P, f"{ac}/login", _spec(public=True)), (P, f"{ac}/sso/login", _spec(public=True)),
        (G, f"{ac}/sso/start", _spec(public=True)), (G, f"{ac}/sso/callback", _spec(public=True)), (P, f"{ac}/sso/complete", _spec(public=True)),
        (G, f"{ac}/session", _spec(public=True)), (P, f"{ac}/invite/accept", _spec(public=True)),
        (P, f"{ac}/reset/request", _spec(public=True)), (P, f"{ac}/reset/confirm", _spec(public=True)),
        (G, f"{ac}/assets/{{name}}", _spec(public=True)),
        (P, f"{ac}/logout", _spec(A, restricted_ok=True)),
        (P, f"{ac}/change-password", _spec(A, restricted_ok=True)),
        (P, f"{ac}/step-up", _spec(A)),
        (G, f"{ac}/my-regions", _spec(A)), (G, f"{ac}/sessions", _spec(A)), (D, f"{ac}/sessions/{{session_id}}", _spec(A)),
        # ---------------------------------------------------------------- access admin
        (G, f"{ac}/admin/users", _spec(adm_u)), (P, f"{ac}/admin/users", _spec(adm_u, step_up=True)),
        (G, f"{ac}/admin/users/{{user_id}}", _spec(adm_u)), (("PATCH",), f"{ac}/admin/users/{{user_id}}", _spec(adm_u, step_up=True)),
        (D, f"{ac}/admin/users/{{user_id}}", _spec(adm_u, step_up=True)),
        (P, f"{ac}/admin/users/{{user_id}}/status", _spec(adm_u, step_up=True)),
        (P, f"{ac}/admin/users/{{user_id}}/unlock", _spec(adm_u, step_up=True)),
        (P, f"{ac}/admin/users/{{user_id}}/reset", _spec(adm_u, step_up=True)),
        (D, f"{ac}/admin/users/{{user_id}}/sessions", _spec(adm_u, step_up=True)),
        (G, f"{ac}/admin/sessions", _spec(adm_s)), (D, f"{ac}/admin/sessions", _spec(adm_s, step_up=True)),
        (G, f"{ac}/admin/users/{{user_id}}/roles", _spec(adm_u)), (U, f"{ac}/admin/users/{{user_id}}/roles", _spec(adm_u, step_up=True)),
        (G, f"{ac}/admin/users/{{user_id}}/regions", _spec(adm_r)), (U, f"{ac}/admin/users/{{user_id}}/regions", _spec(adm_r, step_up=True)),
        # what an administrator can see: everything, or only themself and their assigned users (changing it is for platform administrators only, checked in the service)
        (G, f"{ac}/admin/users/{{user_id}}/scope", _spec(adm_u)), (U, f"{ac}/admin/users/{{user_id}}/scope", _spec(adm_u, step_up=True)),
        (G, f"{ac}/admin/roles", _spec(adm_u)), (P, f"{ac}/admin/roles", _spec(adm_u, step_up=True)),
        (U, f"{ac}/admin/roles/{{role_id}}", _spec(adm_u, step_up=True)), (P, f"{ac}/admin/roles/{{role_id}}/reset", _spec(adm_u, step_up=True)), (D, f"{ac}/admin/roles/{{role_id}}", _spec(adm_u, step_up=True)),
        (G, f"{ac}/admin/permissions", _spec(adm_u)),
        (G, f"{ac}/admin/role-requests", _spec(adm_u)), (P, f"{ac}/admin/role-requests/{{request_id}}", _spec(adm_u, step_up=True)),
        (G, f"{ac}/admin/snsf-links", _spec(adm_u)), (P, f"{ac}/admin/snsf-links", _spec(adm_u, step_up=True)),
        (P, f"{ac}/admin/snsf-links/sync", _spec(adm_u, step_up=True)), (P, f"{ac}/admin/snsf-accounts", _spec(adm_u, step_up=True)),
        (P, f"{ac}/admin/snsf-links/{{user_id}}", _spec(adm_u, step_up=True)),
        (G, f"{ac}/admin/regions", _spec(adm_r)), (P, f"{ac}/admin/regions/reconcile", _spec(adm_r, step_up=True)),
        (G, f"{ac}/admin/region-groups", _spec(adm_r)), (P, f"{ac}/admin/region-groups", _spec(adm_r, step_up=True)),
        (G, f"{ac}/admin/region-groups/{{group_id}}", _spec(adm_r)),
        (("PATCH",), f"{ac}/admin/region-groups/{{group_id}}", _spec(adm_r, step_up=True)),
        (D, f"{ac}/admin/region-groups/{{group_id}}", _spec(adm_r, step_up=True)),
        (G, f"{ac}/admin/audit", _spec(adm_a)), (G, f"{ac}/admin/audit/verify", _spec(adm_a)), (G, f"{ac}/admin/audit/export", _spec(adm_a, step_up=True)),
        (G, f"{ac}/admin/system", _spec(adm_s)), (G, f"{ac}/admin/security", _spec(adm_s)),
        (G, f"{ac}/admin/export", _spec(adm_s, step_up=True)),
        # ---------------------------------------------------------------- alerts
        (G, "/alerts/list", _spec("geoint.alerts.view")), (G, "/alerts/count", _spec("geoint.alerts.view")),
        (G, "/alerts/locations", _spec("geoint.alerts.view")), (G, "/alerts/unread-count", _spec("geoint.alerts.view")),
        (G, "/alerts/{alert_id}/export", _spec(("geoint.alerts.view", "geoint.export"), "alert:alert_id", nf="Alert not found")),
        (G, "/alerts/subscription", _spec("geoint.alerts.view")), (U, "/alerts/subscription", _spec("geoint.alerts.view")), (D, "/alerts/subscription", _spec("geoint.alerts.view")),
        (P, "/alerts/subscription/confirm", _spec("geoint.alerts.view")),
        (P, "/alerts/mark-read", _spec("geoint.alerts.ack")),
        (G, "/alerts/config", _spec("geoint.alerts.config")), (U, "/alerts/config", _spec("geoint.alerts.config")),
        (P, "/alerts/scan", _spec("geoint.alerts.config")), (P, "/alerts/send-email", _spec("geoint.alerts.email")),
        # ---------------------------------------------------------------- fortress (scan engine)
        (P, "/fortress/alerts/retry-email", _spec("geoint.alerts.email")),
        (G, "/fortress/change-runs/{change_run_id}", _spec("geoint.changes.view", "change_run:change_run_id", nf="Change run not found")),
        (G, "/fortress/change-runs/{change_run_id}/geojson", _spec(("geoint.changes.view", "geoint.export"), "change_run:change_run_id", nf="Change geometry is not available")),
        (G, "/fortress/change-runs/{change_run_id}/download", _spec(("geoint.changes.view", "geoint.export"), "change_run:change_run_id", nf="Change run not found")),
        (G, "/fortress/change-runs/{change_run_id}/artifacts/{artifact_kind:path}", _spec("geoint.changes.view", "change_run:change_run_id", nf="Change run not found")),
        (G, "/fortress/change-runs/{change_run_id}/tiles/{which}/info", _spec("geoint.changes.view", "change_run:change_run_id", nf="Change run not found")),
        (G, "/fortress/change-runs/{change_run_id}/tiles/{which}/{z}/{x}/{y}", _spec("geoint.changes.view", "change_run:change_run_id", nf="Change run not found")),
        # ---------------------------------------------------------------- nightlight (regions & dates live in fortress.modules.nightlight.api.policy)

        # ---------------------------------------------------------------- nightlight (regions & dates live in fortress.modules.nightlight.api.policy)
        (G, "/fortress/nightlight/alerts", _spec("geoint.nightlight.view")),
        (G, "/fortress/nightlight/morphology/{date}", _spec("geoint.nightlight.view")),
        (G, "/fortress/nightlight/morphology/{region_id}/{date}", _spec("geoint.nightlight.view")),
        (G, "/fortress/nightlight/dashboard/{region_id}/{timestamp}", _spec("geoint.nightlight.view")),
        # ----------------------------------------------------------------
        # one keyword-tagged store for change results and fixes (history + downloads + chatbot + quotas)
        (G, "/fortress/change-items", _spec("geoint.changes.view")), (P, "/fortress/change-items", _spec("geoint.changes.view")),
        (G, "/fortress/change-items/quota", _spec("geoint.changes.view")),
        (G, "/fortress/change-items/quotas", _spec("geoint.admin.system")), (P, "/fortress/change-items/quotas", _spec("geoint.admin.system")),
        (G, "/fortress/change-items/{item_id}", _spec("geoint.changes.view")),
        (P, "/fortress/change-items/{item_id}/fix", _spec("geoint.changes.view")),
        (G, "/fortress/change-items/{item_id}/download", _spec(("geoint.changes.view", "geoint.export"))),
        # the review viewer: one manifest per result, and the corrected samples people submit (admins see and export all of them)
        (G, "/fortress/review/runs/{change_run_id}", _spec("geoint.changes.view", "change_run:change_run_id", nf="Change run not found")),
        (G, "/fortress/review/outputs/{file_id}", _spec("geoint.changes.view", "cd_output:file_id", nf="No change-detection run found for this id.")),
        (P, "/fortress/review/samples", _spec("geoint.changes.review")),
        (G, "/fortress/review/samples", _spec("geoint.changes.review")),
        (P, "/fortress/review/edit-locks/acquire", _spec("geoint.changes.review")),
        (P, "/fortress/review/edit-locks/heartbeat", _spec("geoint.changes.review")),
        (P, "/fortress/review/edit-locks/release", _spec("geoint.changes.review")),
        (G, "/fortress/review/admin/samples", _spec("geoint.admin.audit")),
        (G, "/fortress/audit/events", _spec("geoint.admin.audit")),
        (G, "/fortress/review/admin/samples/export", _spec(("geoint.admin.audit", "geoint.export"))),
        (G, "/fortress/review/admin/samples/{sample_id}", _spec("geoint.admin.audit")),
        (P, "/fortress/review/admin/samples/{sample_id}/status", _spec("geoint.admin.audit")),
        (U, "/fortress/review/admin/samples/{sample_id}/annotations", _spec("geoint.admin.audit")),
        (P, "/fortress/review/admin/samples/{sample_id}/annotations/delete", _spec("geoint.admin.audit")),
        (P, "/fortress/review/admin/samples/{sample_id}/annotations/restore", _spec("geoint.admin.audit")),
        (P, "/fortress/review/admin/edit-locks/acquire", _spec("geoint.admin.audit")),
        (P, "/fortress/review/admin/edit-locks/heartbeat", _spec("geoint.admin.audit")),
        (P, "/fortress/review/admin/edit-locks/release", _spec("geoint.admin.audit")),
        (G, "/fortress/review/admin/flags", _spec("geoint.admin.audit")),
        (P, "/fortress/review/admin/flags", _spec("geoint.admin.audit")),
        (P, "/fortress/review/admin/flags/{flag_id}/status", _spec("geoint.admin.audit")),
        (G, "/fortress/imagery-runs/{imagery_run_id}/artifacts/{artifact_kind:path}", _spec("geoint.imagery.view", "imagery_run:imagery_run_id", nf="Imagery run not found")),
        (G, "/fortress/locations", _spec("geoint.imagery.view")),
        (G, "/fortress/locations/export", _spec(("geoint.locations.manage", "geoint.export"))),
        (G, "/fortress/locations/import/template", _spec("geoint.locations.create")),
        (P, "/fortress/locations/import/create-preview", _spec("geoint.locations.create")),
        (P, "/fortress/locations/import/create-commit", _spec("geoint.locations.create")),
        (G, "/fortress/locations/{location_id}", _spec("geoint.imagery.view", "location:location_id", nf="Location not found")),
        (U, "/fortress/locations/{location_id}", _spec("geoint.locations.manage")),
        (D, "/fortress/locations/{location_id}", _spec("geoint.locations.manage")),
        (D, "/fortress/locations/{location_id}/mine", _spec("geoint.locations.create")),
        (G, "/fortress/locations/{location_id}/aoi", _spec("geoint.imagery.view", "location:location_id", nf="Location not found")),
        (G, "/fortress/locations/{location_id}/scans", _spec("geoint.admin.audit", "location:location_id", nf="Location not found")),
        (G, "/fortress/scans", _spec("geoint.admin.audit")),
        (P, "/fortress/locations/{location_id}/aoi", _spec("geoint.locations.manage")),
        (P, "/fortress/locations/import/preview", _spec("geoint.locations.manage")), (P, "/fortress/locations", _spec("geoint.locations.create")), (P, "/fortress/locations/import/commit", _spec("geoint.locations.manage")),
        (U, "/fortress/locations/import/{import_id}", _spec("geoint.locations.manage")),
        # pictures people upload (a located one becomes the imagery of one of their places) and comparisons without a position
        (P, "/fortress/imagery/georeference/check", _spec("geoint.scan.run")),
        (P, "/fortress/imagery/inspect", _spec("geoint.scan.run")), (P, "/fortress/imagery/upload", _spec("geoint.scan.run")),
        (P, "/fortress/imagery/upload-new-place", _spec("geoint.locations.create")),
        # polygon places: drawn on the map or read from a GeoJSON / KML / Shapefile
        (P, "/fortress/locations/polygon/check", _spec("geoint.locations.create")), (P, "/fortress/locations/overlap/check", _spec("geoint.locations.create")), (P, "/fortress/locations/areas/preview", _spec("geoint.locations.create")),
        (P, "/fortress/locations/polygon", _spec("geoint.locations.create")), (P, "/fortress/locations/areas/commit", _spec("geoint.locations.create")),
        (G, "/fortress/imagery/uploads", _spec("geoint.scan.run")), (D, "/fortress/imagery/uploads/{upload_id}", _spec("geoint.scan.run")),
        (P, "/fortress/analysis/unlocated", _spec("geoint.changes.compare")), (G, "/fortress/analysis", _spec("geoint.changes.compare")),
        (P, "/fortress/analysis/area/check", _spec("geoint.changes.compare")), (P, "/fortress/analysis/area", _spec("geoint.changes.compare")),
        (G, "/fortress/analysis/{analysis_id}", _spec("geoint.changes.compare")), (G, "/fortress/analysis/{analysis_id}/review", _spec("geoint.changes.compare")), (G, "/fortress/analysis/{analysis_id}/files/{kind}", _spec("geoint.changes.compare")),
        (G, "/fortress/analysis/{analysis_id}/tiles/{side}/info", _spec("geoint.changes.compare")), (G, "/fortress/analysis/{analysis_id}/tiles/{side}/{z}/{x}/{y}", _spec("geoint.changes.compare")),
        (D, "/fortress/analysis/{analysis_id}", _spec("geoint.changes.compare")),
        (G, "/fortress/preingest/status", _spec("geoint.scan.view")), (P, "/fortress/preingest/sync", _spec("geoint.catalog.sync")),
        (G, "/fortress/preingest/sync/{job_id}", _spec("geoint.scan.view")),
        (G, "/fortress/runs", _spec("geoint.scan.view")), (G, "/fortress/runs/{run_id}", _spec("geoint.scan.view")),
        (P, "/fortress/scan/pause", _spec("geoint.scan.run", roles_any=scan_admin_roles)), (P, "/fortress/scan/resume", _spec("geoint.scan.run", roles_any=scan_admin_roles)),
        (P, "/fortress/scan/runs/{run_id}/pause", _spec("geoint.scan.run", roles_any=scan_admin_roles)), (P, "/fortress/scan/runs/{run_id}/cancel", _spec("geoint.scan.run", roles_any=scan_admin_roles)), (P, "/fortress/scan/runs/{run_id}/resume", _spec("geoint.scan.run", roles_any=scan_admin_roles)),
        (P, "/fortress/ingest/cancel", _spec("geoint.scan.run", roles_any=scan_admin_roles)),
        (P, "/fortress/scan/preflight", _spec("geoint.scan.run")), (P, "/fortress/scan/run-now", _spec("geoint.scan.run")),
        (G, "/fortress/data/summary", _spec("geoint.scan.view")), (G, "/fortress/data/places", _spec("geoint.scan.view")),
        (G, "/fortress/ingest/status", _spec("geoint.scan.view")), (G, "/fortress/ingest/checks/{check_id}", _spec("geoint.scan.view")),
        (P, "/fortress/ingest/auto", _spec("geoint.scan.configure")), (P, "/fortress/ingest/run-now", _spec("geoint.scan.run")),
        (P, "/fortress/scan/auto", _spec("geoint.scan.configure")),     # the automatic-scan switch (turning it on re-asks for the password)
        (G, "/fortress/scan/status", _spec("geoint.scan.run")), (G, "/fortress/scan/runs/{run_id}/timings", _spec("geoint.scan.run")),
        (G, "/fortress/settings", _spec("geoint.scan.configure")), (U, "/fortress/settings", _spec("geoint.scan.configure")),
        (P, "/fortress/settings/test-email", _spec("geoint.alerts.email")), (P, "/fortress/settings/validate-planet", _spec("geoint.scan.configure")),
        # ---------------------------------------------------------------- mosaics (customer mosaic backend)
        (G, "/mosaics/status", _spec("geoint.imagery.view")), (G, "/mosaics/locations", _spec("geoint.imagery.view")),
        (G, "/mosaics/locationsresolve", _spec("geoint.imagery.view")), (G, "/mosaics/dates", _spec("geoint.imagery.view")),
        (G, "/mosaics/sizes", _spec("geoint.imagery.view")),
        (G, "/mosaics/cog/{mosaic_id}", _spec("geoint.imagery.view", "mosaic:mosaic_id", nf="Mosaic not found")),
        (G, "/mosaics/image/{mosaic_id}", _spec("geoint.imagery.view", "mosaic:mosaic_id", nf="Mosaic not found")),
        (G, "/mosaics/tiles/{mosaic_id}/info", _spec("geoint.imagery.view", "mosaic:mosaic_id", nf="Mosaic not found")),
        (G, "/mosaics/tiles/{mosaic_id}/{z}/{x}/{y}", _spec("geoint.imagery.view", "mosaic:mosaic_id", nf="Mosaic not found")),
        (G, "/mosaics/bbox/{mosaic_id}", _spec("geoint.imagery.view", "mosaic:mosaic_id", nf="Mosaic not found")),
        # ---------------------------------------------------------------- trend
        (G, "/trend/locations", _spec("geoint.changes.view")), (G, "/trend/analyze", _spec("geoint.changes.view")),
        (G, "/trend/status", _spec("geoint.changes.view")),
        (G, "/trend/timeline", _spec("geoint.changes.view")),
        (G, "/trend/timeline/geometry", _spec("geoint.changes.view")),
        # ---------------------------------------------------------------- change detection engine
        (G, "/changedetect/models", _spec("geoint.changes.view")), (G, "/changedetect/status", _spec("geoint.changes.view")),
        (P, "/changedetect/predict/{model_name}", _spec("geoint.changes.run")), (P, "/changedetect/predict_paths/{model_name}", _spec("geoint.changes.run")),
        # change-detection outputs are addressed by a name that embeds the location: region-scoped like every other artifact
        (G, "/assistant/cd-outputs/{file_id}", _spec("geoint.changes.view", "cd_output:file_id", nf="No change-detection run found for this id.")),
        (G, "/assistant/cd-outputs/{file_id}/zip", _spec(("geoint.changes.view", "geoint.export"), "cd_output:file_id", nf="No change-detection run found for this id.")),
        (G, "/assistant/cd-outputs/{file_id}/{kind}", _spec("geoint.changes.view", "cd_output:file_id", nf="Not found for this change-detection run.")),
        # ---------------------------------------------------------------- NAS ingestion (writes the master DB)
        (G, "/duckdb-ingest/browse", _spec("geoint.catalog.sync")), (P, "/duckdb-ingest/run", _spec("geoint.catalog.sync")),
        (P, "/duckdb-ingest/validate", _spec("geoint.catalog.sync")), (G, "/duckdb-ingest/status", _spec("geoint.catalog.sync")),
        (G, "/duckdb-ingest/jobs/{job_id}", _spec("geoint.catalog.sync")),
        # ---------------------------------------------------------------- assistant
        (P, "/api/v1/query", _spec("geoint.assistant.use")), (G, "/api/v1/query/stream", _spec("geoint.assistant.use")),
        (P, "/api/v1/query/stream", _spec("geoint.assistant.use")),
        (P, "/query", _spec("geoint.assistant.use")), (G, "/query/stream", _spec("geoint.assistant.use")), (P, "/query/stream", _spec("geoint.assistant.use")),
        (P, "/chat", _spec("geoint.assistant.use")),
        (P, "/rag/query", _spec("geoint.assistant.use")), (G, "/rag/query/stream", _spec("geoint.assistant.use")), (P, "/rag/query/stream", _spec("geoint.assistant.use")),
        (P, "/rag/chat", _spec("geoint.assistant.use")), (P, "/rag/api/v1/query", _spec("geoint.assistant.use")),
        (G, "/rag/api/v1/query/stream", _spec("geoint.assistant.use")), (P, "/rag/api/v1/query/stream", _spec("geoint.assistant.use")),
        # Saved chats: any user who may use the assistant. Each chat belongs to its owner (modules/assistant/chat_store.py filters on it), so one user can
        # never read, rename, delete or stop another user's chat.
        (G, "/api/v1/chat/conversations", _spec("geoint.assistant.use")),
        (P, "/api/v1/chat/conversations", _spec("geoint.assistant.use")),
        (("PATCH",), "/api/v1/chat/conversations/{conversation_id}", _spec("geoint.assistant.use")),
        (D, "/api/v1/chat/conversations/{conversation_id}", _spec("geoint.assistant.use")),
        (G, "/api/v1/chat/conversations/{conversation_id}/messages", _spec("geoint.assistant.use")),
        (P, "/api/v1/chat/messages", _spec("geoint.assistant.use")),
        (P, "/api/v1/chat/messages/{message_id}/cancel", _spec("geoint.assistant.use")),
        (G, "/rag/api/v1/chat/conversations", _spec("geoint.assistant.use")),
        (P, "/rag/api/v1/chat/conversations", _spec("geoint.assistant.use")),
        (("PATCH",), "/rag/api/v1/chat/conversations/{conversation_id}", _spec("geoint.assistant.use")),
        (D, "/rag/api/v1/chat/conversations/{conversation_id}", _spec("geoint.assistant.use")),
        (G, "/rag/api/v1/chat/conversations/{conversation_id}/messages", _spec("geoint.assistant.use")),
        (P, "/rag/api/v1/chat/messages", _spec("geoint.assistant.use")),
        (P, "/rag/api/v1/chat/messages/{message_id}/cancel", _spec("geoint.assistant.use")),
        # ---------------------------------------------------------------- shared GIS (only guarded when protect_core_gis)
        (G, "/conversion/status", _spec(A)), (G, "/conversion/formats", _spec(A)),
        (G, "/vector/status", _spec(A)), (G, "/raster/status", _spec(A)), (G, "/sql/status", _spec(A)), (G, "/whitebox/status", _spec(A)),
        (G, "/postgis/status", _spec(A)), (G, "/ml/status", _spec(A)), (G, "/ml/models", _spec(A)),
        (G, "/stitching/status", _spec(A)), (G, "/stitching/options", _spec(A)), (G, "/algorithms", _spec(A)),
    ]
    gis = "geoint.gis.geoprocess"
    for m, path in [
        ("POST", "/conversion/auto-quick-add"), ("POST", "/conversion/csv-to-geoparquet"), ("POST", "/conversion/inspect-upload"),
        ("GET", "/conversion/jobs/{job_id}"), ("POST", "/conversion/quick-add"),
        ("POST", "/conversion/raster-quick-add"), ("POST", "/conversion/raster-to-cog"), ("POST", "/conversion/vector-layers"),
        ("POST", "/conversion/vector-to-flatgeobuf"), ("POST", "/conversion/vector-to-geopackage"), ("POST", "/conversion/vector-to-geoparquet"),
        ("POST", "/conversion/vector-to-pmtiles"), ("POST", "/conversion/vector-to-shapefile"), ("POST", "/conversion/vector-to-vector"),
        ("POST", "/vector/run"), ("POST", "/vector/write"), ("POST", "/raster/run"), ("POST", "/sql/run"),
        ("GET", "/whitebox/tools"), ("GET", "/whitebox/tools/{tool_id}"), ("POST", "/whitebox/run"), ("GET", "/whitebox/jobs/{job_id}"),
        ("POST", "/run"),
    ]:
        rules.append(((m,), path, _spec(gis)))
    rules.append((("GET",), "/conversion/jobs/{job_id}/result-file", _spec((gis, "geoint.export"))))
    rules.append((("GET",), "/whitebox/output", _spec((gis, "geoint.export"))))
    for m, path in [("POST", "/postgis/read"), ("POST", "/postgis/tables"), ("POST", "/postgis/write")]:
        rules.append(((m,), path, _spec("geoint.gis.postgis")))
    for m, path in [("POST", "/ml/segment/automatic"), ("POST", "/ml/segment/predict"), ("POST", "/ml/segment/text"),
                    ("POST", "/stitching/tasks"), ("GET", "/stitching/tasks/{task_uuid}"), ("POST", "/stitching/tasks/{task_uuid}/cancel"),
                    ("POST", "/stitching/tasks/{task_uuid}/remove")]:
        rules.append(((m,), path, _spec("geoint.gis.ml_stitching")))
    rules.append((("GET",), "/stitching/tasks/{task_uuid}/download", _spec(("geoint.gis.ml_stitching", "geoint.export"))))
    # process control and API documentation
    rules.append((("POST",), "/shutdown", _spec(adm_s, step_up=True)))
    for path in ("/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc", "/rag/docs", "/rag/docs/oauth2-redirect", "/rag/openapi.json", "/rag/redoc"):
        rules.append((("GET",), path, _spec(adm_s)))
    return rules


def build_policy_table(prefix: str, module_policies: Mapping[tuple[str, str], PolicySpec] | None = None) -> PolicyTable:
    table = PolicyTable(geoint_rules(prefix))
    for (method, template), spec in (module_policies or {}).items():
        table.add([method], template, spec)
    return table
