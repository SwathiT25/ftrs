"""Customer registry: discovery, listing, failure isolation and the public /customers route."""
from __future__ import annotations

import pytest

from geoint import sdk
from geoint.platform import customer_registry as cr
from geoint.platform.customer_registry import CustomerModuleError, CustomerRegistry, normalise


def _manifest(id_="acme", name="Acme", sdk_range=">=1.0,<2"):
    return sdk.ModuleManifest(id=id_, display_name=name, version="2.1.0", requires_sdk=sdk_range)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("GEOINT_CUSTOMER_MODULE", raising=False)
    yield
    sdk.reset()


def test_normalise_matches_the_loader_rules():
    assert normalise(" Fortress-SICD ") == "fortress_sicd" == normalise("fortress_sicd")


def test_registered_builder_is_found_by_any_spelling():
    reg = CustomerRegistry()
    reg.register("Acme Corp", lambda: _manifest("acme_corp", "Acme Corp"))
    assert reg.builder_for("acme-corp")().display_name == "Acme Corp"


def test_unknown_customer_raises_the_install_message():
    with pytest.raises(CustomerModuleError, match="not installed"):
        CustomerRegistry().builder_for("Nobody_Corp")


def test_list_reports_active_and_incompatible_modules():
    reg = CustomerRegistry()
    reg.register("acme", lambda: _manifest("acme", "Acme"))
    reg.register("old", lambda: _manifest("old", "Old Co", ">=9.0"))
    by_id = {c.id: c for c in reg.list(active_id="ACME")}
    assert by_id["acme"].active and by_id["acme"].compatible and by_id["acme"].display_name == "Acme"
    assert not by_id["old"].active and not by_id["old"].compatible


def test_a_broken_module_is_listed_with_its_error_not_raised():
    def boom():
        raise RuntimeError("bad config")

    reg = CustomerRegistry()
    reg.register("broken", boom)
    reg.register("fine", lambda: _manifest("fine", "Fine"))
    by_id = {c.id: c for c in reg.list()}
    assert "bad config" in (by_id["broken"].error or "") and not by_id["broken"].compatible
    assert by_id["fine"].error is None


def test_manifest_is_built_once():
    calls = []
    reg = CustomerRegistry()
    reg.register("acme", lambda: calls.append(1) or _manifest())
    reg.manifest_for("acme"); reg.manifest_for("ACME"); reg.list()
    assert len(calls) == 1


def test_reregistering_replaces_the_cached_manifest():
    reg = CustomerRegistry()
    reg.register("acme", lambda: _manifest(name="One"))
    assert reg.manifest_for("acme").display_name == "One"
    reg.register("acme", lambda: _manifest(name="Two"))
    assert reg.manifest_for("acme").display_name == "Two"


def test_fortress_is_discoverable_through_the_global_registry():
    ids = {c.id: c for c in cr.registry.list(active_id="fortress_sicd")}
    assert ids["fortress_sicd"].active and ids["fortress_sicd"].display_name == "Fortress_SICD"


def test_customers_route_is_public_and_identity_free():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from geoint.platform.customer_api import router

    app = FastAPI()
    app.include_router(router)
    body = TestClient(app).get("/customers").json()
    assert set(body) == {"active", "customers"}
    assert body["active"] is None                       # no runtime set in this process
    assert all(not {"users", "secrets", "permissions"} & set(c) for c in body["customers"])
