"""Offline tests for POST /admin/reload-index.

Each handler test uses a context manager that saves/restores sys.modules
and app package attributes, installs identity FastAPI/pydantic/app stubs,
imports the real app.api, assigns a vector_search mock, yields the real
handler, and restores everything in finally.  No global sys.modules
contamination at module-collection time.

The /admin assertions on deployment configs are file-level and require no
stub machinery.
"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from types import ModuleType
from unittest.mock import MagicMock


# --------------------------------------------------------------------------- #
# Minimal FastAPI stub with identity route decorators (no side effects)
# --------------------------------------------------------------------------- #

class _IdentityDecorator:
    """Return the wrapped function unchanged so the real handler stays callable."""

    def __call__(self, func):
        return func


class _FastAPIStrict:
    """Minimal FastAPI that preserves route-decorator chains."""

    def __init__(self, **kwargs):
        pass

    def _route_decorator(self, *args, **kwargs):
        return _IdentityDecorator()

    get = _route_decorator
    post = _route_decorator
    delete = _route_decorator
    put = _route_decorator
    # app.api registers a ConfigError handler so an unconfigured social
    # pipeline answers 503 + JSON instead of a plain-text 500. Missing it here
    # made importing app.api raise AttributeError under this stub, which the
    # fixture's finally then papered over by restoring sys.modules -- leaving
    # `app` without its `session_store` attribute and failing every later test
    # that monkeypatches it. Anything app.api calls on its FastAPI instance has
    # to exist here.
    exception_handler = _route_decorator

    def add_middleware(self, *args, **kwargs):
        pass


class _BaseModel:
    """Minimal BaseModel that supports class annotations."""

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)

    def __init__(self, **data):
        for k, v in data.items():
            object.__setattr__(self, k, v)

    @property
    def model_fields(self):
        return {}


def _make_fastapi_module():
    """Build a fake fastapi module with FastAPI class as an attribute."""
    mod = ModuleType("fastapi")
    mod.FastAPI = _FastAPIStrict
    # app.api decorates its authenticated routes with
    # dependencies=[Depends(require_user)]. The stub only has to be callable -
    # nothing here ever resolves a dependency.
    mod.Depends = lambda dependency=None: dependency
    return mod


def _make_fastapi_responses_module():
    """`from fastapi.responses import JSONResponse`, for the ConfigError handler.

    A submodule import needs its own sys.modules entry -- putting the attribute
    on the parent stub is not enough.
    """
    mod = ModuleType("fastapi.responses")
    mod.JSONResponse = MagicMock()
    return mod


def _make_pydantic_module():
    """Build a fake pydantic module with BaseModel."""
    mod = ModuleType("pydantic")
    mod.BaseModel = _BaseModel
    return mod


# --------------------------------------------------------------------------- #
# Per-test context manager — no globals, safe isolation
# --------------------------------------------------------------------------- #
_KEYS_TO_SAVE = (
    "app",
    "app.api",
    "app.agents",
    "app.agents.orchestrator",
    "app.config",
    "app.retrieval",
    "app.retrieval.vector_search",
    "app.session_store",
    "auth",
    "auth.deps",
    "auth.user_store",
    "fastapi",
    "fastapi.middleware.cors",
    "fastapi.responses",
    "pydantic",
    "pydantic.main",
    "pydantic.fields",
)


@contextmanager
def _reload_index_fixture():
    """Yield (real_reload_index, app_api_module) with isolated stubs."""
    # --- Save current state ---
    _saved: dict[str, object | None] = {}
    for _key in _KEYS_TO_SAVE:
        _saved[_key] = sys.modules.pop(_key, None)

    # --- Install stubs ---
    sys.modules["fastapi"] = _make_fastapi_module()
    sys.modules["fastapi.middleware.cors"] = MagicMock()
    sys.modules["fastapi.responses"] = _make_fastapi_responses_module()
    sys.modules["pydantic"] = _make_pydantic_module()
    sys.modules["pydantic.main"] = MagicMock()
    sys.modules["pydantic.fields"] = MagicMock()
    sys.modules["app.agents"] = MagicMock()
    sys.modules["app.agents.orchestrator"] = MagicMock()
    sys.modules["app.config"] = MagicMock()
    sys.modules["app.retrieval"] = MagicMock()
    sys.modules["app.retrieval.vector_search"] = MagicMock()
    sys.modules["app.session_store"] = MagicMock()
    # Shared login/RBAC layer. Stubbed like app.config above so importing
    # app.api here never opens a Postgres pool.
    sys.modules["auth"] = MagicMock()
    sys.modules["auth.deps"] = MagicMock()
    sys.modules["auth.user_store"] = MagicMock()

    # Force re-import of app.api (with stubs now in place).
    sys.modules.pop("app.api", None)

    import app.api as _api_mod  # noqa: E402

    yield _api_mod.reload_index, _api_mod

    # --- Restore / remove every stub ---
    for _key, _orig in _saved.items():
        if _orig is None:
            sys.modules.pop(_key, None)
        else:
            sys.modules[_key] = _orig


# --------------------------------------------------------------------------- #
# Endpoint tests
# --------------------------------------------------------------------------- #

class TestReloadIndexSuccess:
    """The actual handler returns vector_counts, total_vectors, success=True."""

    def test_reload_index_success_payload(self):
        """On success: returns vector_counts, total_vectors, success=True."""
        with _reload_index_fixture() as (handler, api_mod):
            mock_vs = MagicMock()
            mock_vs.reload.return_value = None
            mock_vs.platform_vector_counts.return_value = {
                "twitter_posts": 12000,
                "facebook_posts": 8500,
            }
            api_mod.vector_search = mock_vs
            result = handler()

            assert result.success is True
            assert result.vector_counts == {
                "twitter_posts": 12000,
                "facebook_posts": 8500,
            }
            assert result.total_vectors == 20500
            assert result.error is None
            mock_vs.reload.assert_called_once()

    def test_reload_index_calls_vector_search_reload(self):
        """The endpoint calls vector_search.reload() to force-disk reload."""
        with _reload_index_fixture() as (handler, api_mod):
            mock_vs = MagicMock()
            mock_vs.reload.return_value = None
            mock_vs.platform_vector_counts.return_value = {"snapchat_posts": 10}
            api_mod.vector_search = mock_vs

            handler()

            mock_vs.reload.assert_called_once()
            mock_vs.platform_vector_counts.assert_called_once()


class TestReloadIndexFailure:
    """The actual handler returns success=False on failure, without leaking internals."""

    def test_reload_index_failure_payload(self):
        """On failure: returns success=False, error string, no internal details."""
        with _reload_index_fixture() as (handler, api_mod):
            mock_vs = MagicMock()
            mock_vs.reload.side_effect = FileNotFoundError("index.faiss not found")
            api_mod.vector_search = mock_vs

            result = handler()

            assert result.success is False
            assert result.error == "Index reload failed"
            assert result.vector_counts == {}
            assert result.total_vectors == 0

    def test_reload_index_failure_does_not_leak_traceback(self):
        """Failure payload must not contain raw exception text (no internal paths)."""
        with _reload_index_fixture() as (handler, api_mod):
            mock_vs = MagicMock()
            mock_vs.reload.side_effect = RuntimeError(
                "segmentation fault in faiss::IndexFlatIP"
            )
            api_mod.vector_search = mock_vs

            result = handler()

            assert result.error == "Index reload failed"
            assert "segmentation" not in result.error
            assert "faiss" not in result.error


# --------------------------------------------------------------------------- #
# Deployment-config assertions — no stubs, file-only checks
# --------------------------------------------------------------------------- #

class TestReloadIndexInternalOnly:
    """The /admin route is not proxied by nginx.

    proxy.cjs used to be checked here too -- it was the ADS-B iframe's
    standalone proxy/API shim (see backend/adsb_backend's own CLAUDE.md entry
    and proxy.cjs's former header comment), unrelated to this platform's own
    /admin/reload-index route, and it forwarded nothing under /admin either
    way. It was deleted when ADS-B was ported in-tree and no longer exists.
    """

    def test_nginx_has_no_admin_route(self):
        """nginx.conf contains no /admin location block."""
        nginx_conf_path = os.path.join(
            os.path.dirname(__file__), "..", "..", "nginx.conf"
        )
        with open(nginx_conf_path) as f:
            content = f.read()
        assert "location /admin" not in content, (
            "nginx.conf should not expose /admin to the public proxy"
        )