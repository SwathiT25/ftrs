"""Shared fixtures for backend tests.

No module-level stubs — each test file installs its own temporary stubs.

T48 discovery: several test files (test_index_profile.py,
test_guardrails.py, test_index_grain_pipeline_wiring.py,
test_index_grain_source_projection.py, test_bm25_grain_aware_fields.py,
test_trusted_channel_article_grain.py, test_trusted_bm25.py,
test_reload_index.py, test_metadata_prefilter.py) install
``sys.modules["pydantic"]``/``pydantic.main``/``pydantic.fields`` stubs
(a ``MagicMock()``, or in test_reload_index.py's case a hand-built fake
``ModuleType``) so ``rag_pipeline_updated.app_support``/``retrieval``/
``guardrails``/``chat`` can import offline without a real FastAPI/pydantic
install -- and never restore them. That "temporary" half of this file's own
docstring above has never actually been enforced anywhere. It stayed
invisible only by alphabetical luck: no test file importing real pydantic
under ``rag_pipeline_updated/`` sorted after one of the poisoners until
``rag_pipeline_updated/planner_v3.py`` (T48, the first such module) and its
two test files landed.

The failure mode when it collides: under pytest's default collection order,
whichever poisoner runs last leaves ``sys.modules["pydantic"]`` holding a
mock. A module importing real pydantic afterward binds its ``BaseModel``
classes to that mock and pydantic-core silently produces a broken model
(``PydanticSchemaGenerationError`` on a nested model field) instead of a
clean ImportError.

The fix belongs here, not in each poisoner, and not by having the
pydantic-needing test files "pop and reimport" pydantic themselves: this
conftest module is imported by pytest before any test module in this
directory, on an untouched ``sys.modules`` -- the only point in the whole
collection where "real pydantic" and "not yet stubbed" are both guaranteed
true. Popping and reimporting from a LATER-imported test file does not
recreate that guarantee: pydantic v2 caches internal state across many
submodules (``pydantic._internal._generate_schema``, ``._model_
construction``, ...), and a pop-and-reimport of only the top-level names
executes ``pydantic/__init__.py`` against those stale internals, producing
a hybrid module rather than a clean second generation -- which is exactly
what throws ``PydanticSchemaGenerationError``. Capturing once, here, and
unconditionally restoring the exact same objects before every module's
collection is the only placement that avoids ever creating a second
generation at all.
"""

from __future__ import annotations

import sys
import types

import pytest

def _is_pydantic_key(name: str) -> bool:
    # Also covers fastapi*: the same poisoner files stub ``sys.modules["fastapi"]``
    # (an empty ModuleType with only ``FastAPI``) and never restore it, so a later
    # module doing ``from fastapi import HTTPException`` (e.g.
    # news_backend/services/session_store.py) hit ImportError in a combined run.
    return (name == "pydantic" or name.startswith("pydantic.") or name.startswith("pydantic_core")
            or name == "fastapi" or name.startswith("fastapi."))


_real_pydantic_modules: dict[str, object] = {
    name: module for name, module in sys.modules.items() if _is_pydantic_key(name)
}
for _pkg in ("pydantic", "fastapi"):
    if _pkg not in _real_pydantic_modules:
        __import__(_pkg)
_real_pydantic_modules.update({
    name: module for name, module in sys.modules.items() if _is_pydantic_key(name)
})


def _is_real_module(module: object) -> bool:
    """True for a genuine pydantic submodule, False for a test's stub.

    The snapshot above can only capture what pydantic had imported by the time
    THIS file was imported. pydantic v2 imports a lot of its internals lazily, so
    a test module that builds a real model (e.g. importing ``app.agents.schemas``)
    pulls in further genuine submodules -- ``pydantic._internal._model_
    construction``, ``pydantic.main``, ... -- that are legitimately absent from it.

    Deleting those on the next module's collectstart is what the restore loop used
    to do, and it is worse than the problem it was written for: the top-level
    ``pydantic`` object survives (it IS in the snapshot) while its submodules are
    evicted, so the next import re-executes them into a SECOND generation with a
    fresh ``import_cached_base_model`` lru_cache. A class whose MRO holds
    generation-1 ``BaseModel`` then meets a cache returning generation-2, and
    pydantic raises ``ValueError: tuple.index(x): x not in tuple`` from
    ``_model_construction`` -- which reads like a pydantic bug, not a fixture one.

    Symptom it caused: ``test_scout_routing.py`` (whose scout/orchestrator imports
    are inside a fixture, i.e. at RUN time, after every collectstart has fired)
    passed when run alone and errored as soon as ANY second module was collected
    after it -- including an empty one. The full suite hid it, because an earlier
    module imports ``app.agents.scout`` while the module table is still coherent
    and the fixture's import is then just a cache hit.

    Stubs are distinguishable: the poisoners install ``MagicMock()`` (not a
    ModuleType at all) or a hand-built ``ModuleType`` with no loader, so neither
    carries both a ``__spec__`` and a ``__file__``.
    """
    return (isinstance(module, types.ModuleType)
            and getattr(module, "__spec__", None) is not None
            and getattr(module, "__file__", None) is not None)


def pytest_collectstart(collector):
    """Re-point every pydantic* sys.modules entry at the one real
    generation this process ever imports, before collecting each module.

    Narrowed to module collectors only (review #038 finding 3): pytest
    calls this hook for every collector -- Session, Dir, Class, Function,
    not just Module -- and restoring mid-module (e.g. between a module's
    own class/function collectors) would change sys.modules under a
    poisoner's already-running test, not just before its next import. A
    poisoner's own module import (which installs its stub) happens during
    ITS OWN Module collector's collectstart-to-import span, so restoring
    only at Module boundaries still guarantees a clean slate before any
    module's top-level code runs, without touching runtime state the
    poisoner's own tests then rely on.

    Runs unconditionally, not just when a stub is detected: this also
    clears any stub-only submodule a poisoner added (e.g. ``pydantic.
    fields``) that was never present in the real package's own import, so
    a stale mock can't linger under a key the restore loop wouldn't
    otherwise touch. Poisoners themselves are unaffected -- they (re)assign
    their stubs during their own module's import, which happens after this
    hook runs for that same collection step.

    An unknown ``pydantic*`` key is only DELETED if it is actually a stub.
    A genuine submodule pydantic imported lazily after the snapshot was
    taken is absorbed into the snapshot instead -- deleting those was itself
    manufacturing the second generation this hook exists to prevent. See
    ``_is_real_module`` for the failure it produced.
    """

    if not isinstance(collector, pytest.Module):
        return
    for name in [name for name in sys.modules if _is_pydantic_key(name)]:
        if name in _real_pydantic_modules:
            continue
        module = sys.modules[name]
        if _is_real_module(module):
            # A genuine submodule pydantic imported lazily after the snapshot was
            # taken. Absorb it instead of evicting it -- see `_is_real_module`.
            _real_pydantic_modules[name] = module
        else:
            del sys.modules[name]
    for name, module in _real_pydantic_modules.items():
        sys.modules[name] = module


def pytest_addoption(parser):
    parser.addoption("--update-s2-golden", action="store_true", default=False,
                     help="regenerate tests/fixtures/s2_thematic_sql_golden.json (only when a thematic S2 change is intended)")


# Deployment feature flags that live in backend/.env on a running stack (the app loads that file at import) but that
# the tests assume are NOT set: they exercise the code defaults and set a flag themselves when they need one. Without
# this, adding a flag to .env (e.g. S2_SOURCE=v41, S2_ALERTS_V41=true) turned unrelated tests red on that
# machine. Cleared per test, so a test's own monkeypatch.setenv still wins.
_DEPLOYMENT_FLAGS = (
    "S2_SOURCE", "S2_ALERTS_V41", "S2_ALERTS_V41_EMAIL", "S2_ALERTS_V41_SCHEMA", "S2_ALERTS_ENABLED", "S2_DAY_TZ",
    "SUMMARIZER_SCHEDULERS_ENABLED",
)


@pytest.fixture(autouse=True)
def _no_deployment_flags(monkeypatch):
    for name in _DEPLOYMENT_FLAGS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_real_database(monkeypatch):
    """The suite is offline. With backend/.env present (which the app loads at import) a test that forgot to stub its
    store used to reach the REAL shared database: a read, or even idempotent DDL / upserts from ensure_schema and
    ensure_taxonomy_loaded. Every attempt now fails like an unreachable database (OperationalError), which is what the
    code under test already has to survive. A test that really needs a connection stubs it itself, and that wins."""
    try:
        import psycopg2
        import psycopg2.pool
    except ImportError:                                           # pragma: no cover
        psycopg2 = None
    if psycopg2 is not None:
        def _refuse2(*args, **kwargs):
            raise psycopg2.OperationalError("tests may not open real database connections")

        monkeypatch.setattr(psycopg2, "connect", _refuse2)
        monkeypatch.setattr(psycopg2.pool.ThreadedConnectionPool, "__init__", lambda self, *a, **k: _refuse2())
    try:
        import psycopg
    except ImportError:                                           # pragma: no cover
        return

    def _refuse3(*args, **kwargs):
        raise psycopg.OperationalError("tests may not open real database connections")

    monkeypatch.setattr(psycopg, "connect", _refuse3)
