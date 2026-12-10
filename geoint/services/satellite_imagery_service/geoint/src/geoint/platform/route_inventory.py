"""Version-tolerant enumeration of every HTTP route of an assembled app.

FastAPI >= 0.14x stores ``include_router`` results lazily as ``_IncludedRouter``
objects, so ``app.routes`` alone hides almost everything. Older versions store
flat ``APIRoute`` objects. This walker handles both, plus Starlette ``Mount``
(the legacy ``/rag`` sub-app) and plain ``Route`` objects.

It is used by the access-control policy coverage test and ``tools/dump_routes.py``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator

_SKIP_METHODS = {"HEAD", "OPTIONS"}


@dataclass(frozen=True)
class RouteInfo:
    method: str
    path: str          # path template, e.g. /fortress/change-runs/{change_run_id}
    name: str
    endpoint: str      # dotted module.function (diagnostics only)


def _endpoint_name(endpoint: Any) -> str:
    return f"{getattr(endpoint, '__module__', '?')}.{getattr(endpoint, '__name__', repr(endpoint))}"


def iter_routes(routes: Any, prefix: str = "") -> Iterator[RouteInfo]:
    for route in routes:
        kind = type(route).__name__
        if kind == "_IncludedRouter":
            ctx_prefix = getattr(getattr(route, "include_context", None), "prefix", "") or ""
            yield from iter_routes(route.original_router.routes, prefix + ctx_prefix)
        elif kind == "Mount":
            inner = getattr(route.app, "routes", None)
            if inner is not None:
                yield from iter_routes(inner, prefix + route.path)
            else:
                yield RouteInfo("*", prefix + route.path + "/{path:path}", "mount", repr(route.app))
        else:
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None)
            if path is None or not methods:
                continue
            for method in sorted(methods):
                if method in _SKIP_METHODS:
                    continue
                yield RouteInfo(method, prefix + path, getattr(route, "name", ""), _endpoint_name(getattr(route, "endpoint", None)))


def collect_routes(app: Any) -> list[RouteInfo]:
    rows = list(iter_routes(app.routes))
    rows.sort(key=lambda r: (r.path, r.method))
    return rows
