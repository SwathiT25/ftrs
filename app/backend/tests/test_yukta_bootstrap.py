"""T60: yukta bootstrap must patch EVERY Yukta-backed factory, planner v3 included.

The bug this file pins: ``planner_v3.CompactQueryPlannerFactory`` (T47/T48)
copied ``planner.YuktaQueryPlannerFactory``'s hardcoded
``YUKTA_ROOT = Path("/data/keshav/yukta")`` guard but was never added to
``yukta_bootstrap._FACTORY_LOCATIONS``. Bootstrap logged success while that
one factory kept the original deployment host's path, so on any other host
``RAG_PLANNER_V3_ENABLED=true`` made every plan fail inside ``build()`` with
"Yukta must be supplied through PYTHONPATH=..." -- an error that reads like a
missing Yukta install but was really missing registration.

These tests deliberately assert against the real factory classes rather than
mocks: a mock registry would have passed happily while the shipped one was
short an entry.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from news_backend.services import yukta_bootstrap
from news_backend.services.yukta_bootstrap import (
    _FACTORY_LOCATIONS,
    YuktaBootstrapError,
    _patch_factory_roots,
    configure_yukta_root,
)


@pytest.fixture
def restore_factory_roots():
    """Save/restore every registered factory's YUKTA_ROOT plus module state.

    ``_patch_factory_roots`` mutates real class attributes; without this the
    patched root leaks into every later test in the session.
    """
    import importlib

    saved = []
    for module_name, class_name in _FACTORY_LOCATIONS:
        factory_class = getattr(importlib.import_module(module_name), class_name)
        saved.append((factory_class, factory_class.YUKTA_ROOT))
    saved_configured = yukta_bootstrap._configured_root
    saved_path = list(sys.path)
    yield
    for factory_class, original_root in saved:
        factory_class.YUKTA_ROOT = original_root
    yukta_bootstrap._configured_root = saved_configured
    sys.path[:] = saved_path


# ===================================================================== #
# 1. The registry itself
# ===================================================================== #


class TestFactoryRegistry:
    def test_planner_v3_factory_is_registered(self):
        """The exact T60 regression: the v3 factory must be in the registry."""
        assert (
            "rag_pipeline_updated.planner_v3",
            "CompactQueryPlannerFactory",
        ) in _FACTORY_LOCATIONS

    def test_every_registered_entry_resolves_to_a_real_class_with_the_guard(self):
        """A registration is only meaningful if the class owns YUKTA_ROOT."""
        import importlib

        for module_name, class_name in _FACTORY_LOCATIONS:
            factory_class = getattr(importlib.import_module(module_name), class_name)
            assert "YUKTA_ROOT" in vars(factory_class), (
                f"{module_name}.{class_name} has no YUKTA_ROOT of its own"
            )

    def test_registry_has_no_duplicate_entries(self):
        assert len(set(_FACTORY_LOCATIONS)) == len(_FACTORY_LOCATIONS)

    def test_no_yukta_root_class_in_rag_pipeline_is_left_unregistered(self):
        """Guard against the next T60: any rag_pipeline_updated class that
        hardcodes YUKTA_ROOT must appear in the registry.

        This sweep imports every ``rag_pipeline_updated`` submodule *during
        the test phase*, which is the one hazard conftest.py's pydantic
        guard cannot cover: that guard re-points ``sys.modules["pydantic"]``
        at collection time, but several test files install pydantic mocks
        while running and never restore them. Importing under one of those
        mocks would cache a module whose models were built against the mock,
        breaking every later test that imports it. So anything this loop adds
        to ``sys.modules`` is rolled back afterwards -- the sweep observes,
        it never leaves a new generation of these modules behind.
        """
        import importlib
        import pkgutil

        import rag_pipeline_updated

        registered = set(_FACTORY_LOCATIONS)
        preexisting = set(sys.modules)
        unregistered: list[str] = []
        try:
            for info in pkgutil.iter_modules(rag_pipeline_updated.__path__):
                module_name = f"rag_pipeline_updated.{info.name}"
                try:
                    module = importlib.import_module(module_name)
                except Exception:  # optional/heavy deps -- not this test's concern
                    continue
                for attr_name, attr in vars(module).items():
                    if not isinstance(attr, type) or "YUKTA_ROOT" not in vars(attr):
                        continue
                    if getattr(attr, "__module__", None) != module_name:
                        continue  # re-export, registered under its defining module
                    if (module_name, attr_name) not in registered:
                        unregistered.append(f"{module_name}.{attr_name}")
        finally:
            for name in set(sys.modules) - preexisting:
                del sys.modules[name]
        assert not unregistered, (
            "these factories hardcode YUKTA_ROOT but are not in "
            f"_FACTORY_LOCATIONS: {unregistered}"
        )


# ===================================================================== #
# 2. _patch_factory_roots
# ===================================================================== #


class TestPatchFactoryRoots:
    def test_patches_planner_v3_factory_root(self, restore_factory_roots):
        from rag_pipeline_updated.planner_v3 import CompactQueryPlannerFactory

        root = Path("/tmp/t60-yukta-root")
        _patch_factory_roots(root)
        assert CompactQueryPlannerFactory.YUKTA_ROOT == root

    def test_returns_every_patched_name_including_v3(self, restore_factory_roots):
        patched = _patch_factory_roots(Path("/tmp/t60-yukta-root"))
        assert "rag_pipeline_updated.planner_v3.CompactQueryPlannerFactory" in patched
        assert len(patched) == len(_FACTORY_LOCATIONS)

    def test_patches_all_registered_factories_not_just_some(self, restore_factory_roots):
        import importlib

        root = Path("/tmp/t60-yukta-root")
        _patch_factory_roots(root)
        for module_name, class_name in _FACTORY_LOCATIONS:
            factory_class = getattr(importlib.import_module(module_name), class_name)
            assert factory_class.YUKTA_ROOT == root, f"{class_name} not patched"

    def test_stale_registration_raises_distinguishable_bootstrap_error(
        self, monkeypatch, restore_factory_roots
    ):
        """Diagnostics: a registry mistake must NOT look like a missing Yukta
        install. YuktaBootstrapError is a RuntimeError subclass, so existing
        callers still catch it, but the type and message name the real cause."""
        monkeypatch.setattr(
            yukta_bootstrap,
            "_FACTORY_LOCATIONS",
            (("rag_pipeline_updated.planner_v3", "NoSuchFactoryClass"),),
        )
        with pytest.raises(YuktaBootstrapError) as excinfo:
            _patch_factory_roots(Path("/tmp/t60-yukta-root"))
        message = str(excinfo.value)
        assert "NoSuchFactoryClass" in message
        assert "registration error" in message
        assert isinstance(excinfo.value, RuntimeError)


# ===================================================================== #
# 3. Application bootstrap end to end
# ===================================================================== #


class TestConfigureYuktaRootPatchesV3:
    def test_bootstrap_points_v3_factory_at_configured_root(
        self, tmp_path, monkeypatch, restore_factory_roots
    ):
        """The application's real startup call (news_backend/main.py:44) must
        leave the v3 factory pointed at the configured root."""
        from rag_pipeline_updated.planner_v3 import CompactQueryPlannerFactory

        checkout = tmp_path / "yukta-checkout"
        (checkout / "yukta").mkdir(parents=True)
        (checkout / "yukta" / "__init__.py").write_text("")
        monkeypatch.setenv("PYTHONPATH", str(checkout))
        monkeypatch.delenv("YUKTA_ROOT", raising=False)

        root = configure_yukta_root()

        assert root == checkout
        assert CompactQueryPlannerFactory.YUKTA_ROOT == checkout

    def test_enabled_v3_build_passes_the_sys_path_guard_after_bootstrap(
        self, tmp_path, monkeypatch, restore_factory_roots
    ):
        """The user-visible half of T60: with v3 enabled, ``build()`` must get
        past its ``root not in sys.path`` guard once bootstrap has run.

        Before the fix this raised "Yukta must be supplied through
        PYTHONPATH=/data/keshav/yukta". Yukta itself is not installed offline,
        so the call still fails at the *next* step (the real import) -- that
        genuine runtime fallback is intentionally preserved and asserted here,
        distinct from the registration failure.
        """
        from rag_pipeline_updated.planner_v3 import CompactQueryPlannerFactory

        checkout = tmp_path / "yukta-checkout"
        (checkout / "yukta").mkdir(parents=True)
        (checkout / "yukta" / "__init__.py").write_text("")
        monkeypatch.setenv("PYTHONPATH", str(checkout))
        monkeypatch.delenv("YUKTA_ROOT", raising=False)
        # Order-independence: an earlier test module may have imported the real
        # yukta, which would let build() get past the import and fail later on
        # unrelated config. Evict it (monkeypatch restores it) so the empty
        # checkout above is the only yukta this test can see.
        for _name in [n for n in sys.modules if n == "yukta" or n.startswith("yukta.")]:
            monkeypatch.delitem(sys.modules, _name)
        configure_yukta_root()

        assert str(CompactQueryPlannerFactory.YUKTA_ROOT) in sys.path

        with pytest.raises(RuntimeError) as excinfo:
            CompactQueryPlannerFactory().build(_planner_config())
        message = str(excinfo.value)
        assert "must be supplied through PYTHONPATH" not in message, (
            "T60 regression: the sys.path guard rejected the bootstrapped root"
        )
        assert "Yukta is unavailable" in message

    def test_unbootstrapped_v3_build_still_fails_on_the_guard(self, restore_factory_roots):
        """The guard itself is preserved: a factory pointed at a root that is
        not on sys.path must still refuse to build."""
        from rag_pipeline_updated.planner_v3 import CompactQueryPlannerFactory

        _patch_factory_roots(Path("/nonexistent/t60/never-on-sys-path"))
        with pytest.raises(RuntimeError, match="must be supplied through PYTHONPATH"):
            CompactQueryPlannerFactory().build(_planner_config())


def _planner_config():
    from rag_pipeline_updated.planner import QueryPlannerConfig

    return QueryPlannerConfig(
        endpoint="http://localhost:8000/v1",
        model="test-model",
    )
