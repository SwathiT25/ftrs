"""RBAC route policies for /fortress/help/*."""
from __future__ import annotations

from geoint.sdk import PolicySpec

_VIEW = "geoint.imagery.view"
_MANAGE = "geoint.admin.system"


def route_policies() -> dict[tuple[str, str], PolicySpec]:
    s = lambda perm: PolicySpec(permission=perm)  # noqa: E731
    return {
        ("GET", "/fortress/help/docs"): s(_VIEW),
        ("GET", "/fortress/help/can-manage"): s(_MANAGE),
        ("GET", "/fortress/help/docs/{doc_id}/download"): s(_VIEW),
        ("POST", "/fortress/help/docs"): s(_MANAGE),
        ("DELETE", "/fortress/help/docs/{doc_id}"): s(_MANAGE),
    }
