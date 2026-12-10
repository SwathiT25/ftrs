"""The ``geoint.*`` permission catalog: permissions defined by GeoInt engines themselves.

Customer modules add their own ``<module_id>.*`` permissions through their AccessPolicy; their role
templates may reference both namespaces.
"""
from __future__ import annotations

from ..sdk import PermissionSpec, RoleTemplate

GEOINT_PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec("geoint.gis.workspace", "gis", "Full GIS Workstation persona (all menus)"),
    PermissionSpec("geoint.gis.geoprocess", "gis", "Shared GIS routes: /vector /raster /whitebox /sql /conversion"),
    PermissionSpec("geoint.gis.postgis", "gis", "PostGIS connections"),
    PermissionSpec("geoint.gis.ml_stitching", "gis", "ML segmentation and photogrammetry/stitching"),
    PermissionSpec("geoint.imagery.view", "imagery", "Mosaic catalog and imagery served through the customer mosaic backend"),
    PermissionSpec("geoint.changes.view", "changes", "Change runs, GeoJSON, artifacts and trend analysis"),
    PermissionSpec("geoint.changes.run", "changes", "Run on-demand change detection"),
    PermissionSpec("geoint.changes.compare", "changes", "Change detection on a drawn or uploaded area, or on your own two pictures (temporary results, nothing is saved)"),
    PermissionSpec("geoint.changes.review", "changes", "Open the review viewer, correct change polygons and submit corrected samples"),
    PermissionSpec("geoint.assistant.use", "assistant", "AI assistant queries"),
    PermissionSpec("geoint.alerts.view", "alerts", "Alert bell, list, count and single-alert export"),
    PermissionSpec("geoint.alerts.ack", "alerts", "Mark alerts read (own state)"),
    PermissionSpec("geoint.alerts.config", "alerts", "Alert thresholds and alert scan"),
    PermissionSpec("geoint.alerts.email", "alerts", "Send/retry/test alert email and SMTP"),
    PermissionSpec("geoint.export", "export", "GeoJSON / Shapefile / PNG / ZIP downloads"),
    PermissionSpec("geoint.scan.view", "scan", "Scan status and runs"),
    PermissionSpec("geoint.scan.run", "scan", "Run a scan now for assigned places; pause, cancel and resume stay administrator-only"),
    PermissionSpec("geoint.scan.configure", "scan", "Scan schedule, thresholds and model"),
    PermissionSpec("geoint.locations.create", "scan", "Add places by form or create-only spreadsheet import; remove your own additions with no scan history"),
    PermissionSpec("geoint.locations.manage", "scan", "Edit, enable, disable, export and remove unused places; import updates"),
    PermissionSpec("geoint.catalog.sync", "scan", "Pre-ingest sync and Data Store ingestion (writes the master database)"),
    PermissionSpec("geoint.admin.users", "admin", "Users and roles"),
    PermissionSpec("geoint.admin.regions", "admin", "Region groups and grants"),
    PermissionSpec("geoint.admin.audit", "admin", "Audit log"),
    PermissionSpec("geoint.admin.system", "admin", "Health, diagnostics, API docs, service accounts, security settings"),
)

GEOINT_PERMISSION_IDS: frozenset[str] = frozenset(p.permission_id for p in GEOINT_PERMISSIONS)

# Roles that, when granted, make the holder an administrator of the access domain.
ADMIN_ROLE_IDS = frozenset({"customer_admin", "platform_admin"})


def expand_role_permissions(role: RoleTemplate, universe: set[str]) -> set[str]:
    perms = set(universe) if "*" in role.permissions else set(role.permissions)
    perms -= set(role.exclude)
    unknown = perms - universe
    if unknown:
        raise ValueError(f"role {role.role_id!r} references unknown permissions: {sorted(unknown)}")
    return perms
