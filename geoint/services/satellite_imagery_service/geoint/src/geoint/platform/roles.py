"""Which job does this process do? (`web`, `worker`, or `all`).

The SNSF layout runs the web API and the long jobs in separate containers from ONE image. `GEOINT_ROLE` picks the role:

  all     (default) today's behaviour: serve the API and run every background job in one process.
  web     serve the API only; start NO background job, repair thread, backup or NAS watch.
  worker  run the background jobs (scheduler, alert scan, regrid, repair, backup, NAS watch, SSO sync); the API is not routed to it.

IMPORTANT: `web` and `worker` as two containers need a database both can open. DuckDB lets one process own the file, so until the
store moves to a server database (plan phase 1b) run `all`. This switch only makes the split possible; it changes nothing by default.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ROLES = ("all", "web", "worker")


def role(env: Optional[Mapping[str, str]] = None) -> str:
    value = ((env if env is not None else os.environ).get("GEOINT_ROLE") or "all").strip().lower()
    if value not in ROLES:
        raise ValueError(f"GEOINT_ROLE={value!r} is not one of {ROLES}")
    return value


def runs_jobs(env: Optional[Mapping[str, str]] = None) -> bool:
    return role(env) in ("all", "worker")


def serves_api(env: Optional[Mapping[str, str]] = None) -> bool:
    return role(env) in ("all", "web")


SCOPES = ("all", "mrs", "nightlight", "osm")


def service_scope(env: Optional[Mapping[str, str]] = None) -> str:
    """Which domain routers this backend process serves (`all`, `mrs`, `nightlight`, or `osm`)."""
    value = ((env if env is not None else os.environ).get("GEOINT_SERVICE_SCOPE") or "all").strip().lower()
    if value not in SCOPES:
        raise ValueError(f"GEOINT_SERVICE_SCOPE={value!r} is not one of {SCOPES}")
    return value
