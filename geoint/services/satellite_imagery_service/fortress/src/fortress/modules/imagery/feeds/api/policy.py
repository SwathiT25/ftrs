"""Who may call /fortress/feeds: administrators only (the same permission as starting a scan by hand). Deny by default."""
from __future__ import annotations

from geoint.sdk import PolicySpec

_ADMINS = ("customer_admin", "platform_admin")


def route_policies() -> dict[tuple[str, str], PolicySpec]:
    run = lambda: PolicySpec(permission="geoint.scan.run", roles_any=_ADMINS)
    p = "/fortress/feeds"
    machine = lambda: PolicySpec(public=True, note="collector token, see feeds/api/machine.py")
    return {
        ("GET", "/internal/v1/imagery/known-mosaics"): machine(), ("POST", "/internal/v1/ingest/mosaics"): machine(),
        ("GET", "/internal/v1/imagery/known-annotations"): machine(), ("POST", "/internal/v1/ingest/annotations"): machine(),
        ("GET", p): run(),
        ("POST", p + "/{feed}/run"): run(), ("POST", p + "/{feed}/backfill"): run(),
        ("POST", p + "/{feed}/pause"): run(), ("POST", p + "/{feed}/resume"): run(),
        ("GET", p + "/requests/{request_id}"): run(), ("POST", p + "/requests/{request_id}/cancel"): run(),
        ("GET", p + "/runs"): run(), ("GET", p + "/runs/{run_id}"): run(), ("POST", p + "/runs/{run_id}/cancel"): run(),
        ("GET", p + "/dead-letters"): run(), ("POST", p + "/dead-letters/{dl_id}/retry"): run(),
    }
