"""Fortress_SICD access policy: customer-defined permissions, role templates and settings.

The Access Engine (GeoInt) supplies the mechanics; this module supplies the *policy*:
which roles exist, what they may do, and the tunable security settings (``access.json``).
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from geoint.sdk import PermissionSpec, RoleTemplate

from .._config import access_settings

MODULE_ID = "fortress_sicd"

# Only permissions the *customer* defines live here. ``geoint.*`` permissions are defined by
# the GeoInt engines themselves and are referenced by the role templates below.
_PERMISSIONS: tuple[PermissionSpec, ...] = (
    PermissionSpec(f"{MODULE_ID}.workspace.tactical", "workspace", "Tactical cockpit persona (Fortress_SICD major UI)"),
    # the OpenStreetMap border monitor: its own capabilities, so a person can be given it (the "OSM analyst" role) without anything else
    PermissionSpec(f"{MODULE_ID}.osm.view", "osm", "See the OSM monitor on the map: changes, changesets, editors, past against now, alerts, exports"),
    PermissionSpec(f"{MODULE_ID}.osm.areas", "osm", "Add, pause and remove the OpenStreetMap areas this person watches (their own areas)"),
    PermissionSpec(f"{MODULE_ID}.nightlight.view", "nightlight", "See the night-light panel on the map: nightly light pictures, a place's light history, outages and surges"),
    PermissionSpec(f"{MODULE_ID}.nightlight.manage", "nightlight", "Run the night-light collector and the NASA download, switch regions on for alerts, edit and remove regions, change the alert rules"),
    PermissionSpec(f"{MODULE_ID}.weather.view", "weather", "Toggle current-hour weather overlay layers on top of the active basemap"),
)
OSM_VIEW, OSM_AREAS = f"{MODULE_ID}.osm.view", f"{MODULE_ID}.osm.areas"
NIGHTLIGHT_VIEW = f"{MODULE_ID}.nightlight.view"
NIGHTLIGHT_MANAGE = f"{MODULE_ID}.nightlight.manage"
WEATHER_VIEW = f"{MODULE_ID}.weather.view"

_WATCHSTANDER = (
    f"{MODULE_ID}.workspace.tactical",
    "geoint.imagery.view",
    "geoint.changes.view",
    "geoint.changes.review",
    "geoint.changes.compare",
    "geoint.assistant.use",
    "geoint.alerts.view",
    "geoint.alerts.ack",
    "geoint.export",
    "geoint.locations.create",
    WEATHER_VIEW,
)                                                                   # (night light is its own role: nightlight_viewer / nightlight_manager)

# One standard role per module, picked from a module list in User management: satellite imagery (watchstander), GIS, OSM, night light, and the admin levels.
_NIGHTLIGHT_VIEWER = (f"{MODULE_ID}.workspace.tactical", "geoint.imagery.view", "geoint.alerts.view", "geoint.alerts.ack", "geoint.export", NIGHTLIGHT_VIEW, WEATHER_VIEW)
_GIS_USER = (f"{MODULE_ID}.workspace.tactical", "geoint.imagery.view", "geoint.gis.workspace", "geoint.gis.geoprocess", "geoint.export", WEATHER_VIEW)

_ROLES: tuple[RoleTemplate, ...] = (
    RoleTemplate(
        "watchstander", "watchstander", _WATCHSTANDER,
        label="User", description="Sees assigned places and can add places anywhere; can compare pictures and areas (temporary results); cannot start scans",
        region_scope="granted",
    ),
    RoleTemplate(
        "osm_analyst", "osm_analyst", (*_WATCHSTANDER, OSM_VIEW, OSM_AREAS),
        label="OSM analyst", description="A User who also works with the OpenStreetMap border monitor: sees every change, changeset, editor and alert in the areas they watch, adds their own areas, exports; cannot start scans or change the schedule",
        region_scope="granted",
    ),
    RoleTemplate(
        "gis_user", "gis_user", _GIS_USER,
        label="GIS user", description="The GIS workstation: vector, raster and geoprocessing tools on their own data; sees assigned places only",
        region_scope="granted",
    ),
    RoleTemplate(
        "nightlight_viewer", "nightlight_viewer", _NIGHTLIGHT_VIEWER,
        label="Night-light viewer", description="Sees the night-light workspace: nightly light, region trends, border monitoring, RGB composites, alerts; can add areas to look at; cannot run the collector or switch regions on for alerts",
        region_scope="granted",
    ),
    RoleTemplate(
        "nightlight_manager", "nightlight_manager", (*_NIGHTLIGHT_VIEWER, NIGHTLIGHT_MANAGE),
        label="Night-light manager", description="A night-light viewer who also runs the collector and the NASA download, edits and removes regions, switches regions on for alerts and sets the alert rules",
        region_scope="granted",
    ),
    RoleTemplate(
        "customer_admin", "customer_admin", ("*",),
        label="Admin",
        description="Everything: users and sector assignments, daily scan, alerts and e-mail, locations, audit, GIS tools",
        region_scope="all",
        exclude=("geoint.gis.postgis", "geoint.gis.ml_stitching"),
    ),
    RoleTemplate(
        "platform_admin", "platform_admin", ("*",),
        label="Super admin", description="Admin plus the vendor-only tools; can also manage Admin accounts",
        region_scope="all",
    ),
)


class FortressAccessPolicy:
    def permissions(self) -> Sequence[PermissionSpec]:
        return _PERMISSIONS

    def roles(self) -> Sequence[RoleTemplate]:
        return _ROLES

    def retired_roles(self) -> Mapping[str, str]:
        """Roles that no longer exist, and the role their people move to."""
        return {"analyst": "watchstander", "regional_operator": "watchstander"}

    def implied_roles(self) -> Mapping[str, Sequence[str]]:
        """A role that already includes the permissions of lower roles: someone holding it keeps no separate lower role (one role per person)."""
        everything = ("osm_analyst", "watchstander", "gis_user", "nightlight_manager", "nightlight_viewer")
        return {"osm_analyst": ("watchstander",), "nightlight_manager": ("nightlight_viewer",), "customer_admin": everything, "platform_admin": ("customer_admin", *everything)}

    def settings(self) -> Mapping[str, Any]:
        return access_settings()
