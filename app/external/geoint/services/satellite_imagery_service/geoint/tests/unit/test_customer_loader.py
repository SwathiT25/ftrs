"""Customer-module loader: discovery, validation and failure modes."""
from __future__ import annotations

import sys
import textwrap

import pytest

from geoint import sdk
from geoint.platform import modules_loader as loader


def _write_module(tmp_path, name, body):
    pkg = tmp_path / name
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "module.py").write_text(textwrap.dedent(body))
    sys.path.insert(0, str(tmp_path))
    return name


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("GEOINT_CUSTOMER", raising=False)
    monkeypatch.delenv("GEOINT_CUSTOMER_MODULE", raising=False)
    monkeypatch.delenv("GEOINT_ACCESS_MODE", raising=False)
    yield
    sdk.reset()


def test_empty_customer_is_null_runtime(monkeypatch):
    monkeypatch.setenv("GEOINT_CUSTOMER", "")
    rt = loader.load_customer_runtime()
    assert rt.active is False
    assert rt.id == ""
    assert rt.mosaic_backend is None and rt.access_policy is None
    assert rt.public_info() is None
    assert rt.access_mode == "off"


def test_default_loads_fortress_sicd():
    rt = loader.load_customer_runtime()
    assert rt.active and rt.id == "fortress_sicd"
    assert rt.manifest.display_name == "Fortress_SICD"
    assert rt.mosaic_backend is not None and rt.access_policy is not None
    assert [r.name for r in rt.manifest.routers] == ["fortress-borders", "fortress-osm", "fortress-flight", "fortress-feeds", "fortress-nightlight", "fortress-osm-monitor", "fortress-weather", "fortress-satellite-basemap", "fortress-help", "fortress-osm-internal", "fortress-imagery-internal", "fortress-nightlight-internal", "mosaics", "assistant", "ingestion", "alerts", "trend_analysis", "fortress"]
    assert rt.access_mode == "enforce", "the shipped access.json requires a sign-in (GEOINT_ACCESS_MODE can still override it)"
    info = rt.public_info()
    assert info.id == "fortress_sicd" and info.sdk == sdk.SDK_VERSION and info.access_mode == "enforce"


def test_name_is_normalised(monkeypatch):
    monkeypatch.setenv("GEOINT_CUSTOMER", "fortress-sicd")
    assert loader.load_customer_runtime().id == "fortress_sicd"


def test_unknown_customer_fails_with_precise_message(monkeypatch):
    monkeypatch.setenv("GEOINT_CUSTOMER", "Nobody_Corp")
    with pytest.raises(loader.CustomerModuleError, match="not installed"):
        loader.load_customer_runtime()


def test_access_mode_env_overrides_policy(monkeypatch):
    monkeypatch.setenv("GEOINT_ACCESS_MODE", "enforce")
    assert loader.load_customer_runtime().access_mode == "enforce"


def test_invalid_access_mode_rejected(monkeypatch):
    monkeypatch.setenv("GEOINT_ACCESS_MODE", "sometimes")
    with pytest.raises(loader.CustomerModuleError, match="Invalid access mode"):
        loader.load_customer_runtime()


def test_incompatible_sdk_refused(monkeypatch, tmp_path):
    name = _write_module(tmp_path, "badsdk_mod", """
        from geoint.sdk import ModuleManifest
        def build_manifest():
            return ModuleManifest(id="badsdk_mod", display_name="X", version="1", requires_sdk=">=2.0")
    """)
    monkeypatch.setenv("GEOINT_CUSTOMER", name)
    with pytest.raises(loader.CustomerModuleError, match="requires SDK"):
        loader.load_customer_runtime()


def test_id_mismatch_refused(monkeypatch, tmp_path):
    name = _write_module(tmp_path, "mismatch_mod", """
        from geoint.sdk import ModuleManifest
        def build_manifest():
            return ModuleManifest(id="someone_else", display_name="X", version="1", requires_sdk=">=1.0,<2")
    """)
    monkeypatch.setenv("GEOINT_CUSTOMER", name)
    with pytest.raises(loader.CustomerModuleError, match="id mismatch"):
        loader.load_customer_runtime()


def test_duplicate_router_slots_refused(monkeypatch, tmp_path):
    name = _write_module(tmp_path, "dupes_mod", """
        from geoint.sdk import ModuleManifest, RouterSpec
        def build_manifest():
            return ModuleManifest(id="dupes_mod", display_name="X", version="1", requires_sdk=">=1.0,<2",
                                  routers=(RouterSpec("a", object()), RouterSpec("a", object())))
    """)
    monkeypatch.setenv("GEOINT_CUSTOMER", name)
    with pytest.raises(loader.CustomerModuleError, match="duplicate router slots"):
        loader.load_customer_runtime()


def test_non_conforming_mosaic_backend_refused(monkeypatch, tmp_path):
    name = _write_module(tmp_path, "badport_mod", """
        from geoint.sdk import ModuleManifest
        class Bad: pass
        def build_manifest():
            return ModuleManifest(id="badport_mod", display_name="X", version="1", requires_sdk=">=1.0,<2", mosaic_backend=Bad())
    """)
    monkeypatch.setenv("GEOINT_CUSTOMER", name)
    with pytest.raises(loader.CustomerModuleError, match="MosaicBackend"):
        loader.load_customer_runtime()


def test_real_import_error_inside_module_is_not_hidden(monkeypatch, tmp_path):
    name = _write_module(tmp_path, "broken_mod", """
        import a_package_that_does_not_exist_xyz
        def build_manifest(): ...
    """)
    monkeypatch.setenv("GEOINT_CUSTOMER", name)
    with pytest.raises(ModuleNotFoundError, match="a_package_that_does_not_exist_xyz"):
        loader.load_customer_runtime()


def test_module_cannot_shadow_core_router_slot():
    from geoint.api.router import resolve_slots

    with pytest.raises(ValueError, match="core router slot"):
        resolve_slots({"geoprocessing": object()})
