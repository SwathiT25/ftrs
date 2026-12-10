"""N1/M1: GeoInt without a customer module is the open workstation — no module routes, no identity."""
from __future__ import annotations

import json

from ..helpers import baseline_route_pairs, probe

_MODULE_PREFIXES = ("/fortress", "/change-runs", "/alerts", "/mosaics", "/trend", "/duckdb-ingest",
                    "/rag", "/query", "/chat", "/api/v1/query",
                    "/api/v1/satellite/fortress", "/api/v1/satellite/alerts", "/api/v1/satellite/mosaics",
                    "/api/v1/satellite/trend", "/api/v1/satellite/duckdb-ingest", "/api/v1/satellite/query",
                    "/api/v1/satellite/chat")

_SNIPPET = """
import json, sys
from fastapi.testclient import TestClient
from geoint.main import app
from geoint.platform.route_inventory import collect_routes
routes = sorted({(r.method, r.path) for r in collect_routes(app)})
with TestClient(app) as c:                      # runs the real lifespan (startup + shutdown)
    cust = c.get("/customer")
    health = c.get("/health")
    docs = c.get("/openapi.json")
    cookies = [h for h in cust.headers.raw if h[0].lower() == b"set-cookie"]
    out = {
        "routes": routes,
        "customer_status": cust.status_code, "customer_body": cust.json(),
        "health": health.status_code, "openapi": docs.status_code, "set_cookie": len(cookies),
        "identity_modules": sorted(m for m in sys.modules if m.startswith("geoint.access")),
        "fortress_threads": sorted(t.name for t in __import__("threading").enumerate() if "fortress" in t.name),
        "fortress_module_imported": any(m == "fortress" or m.startswith("fortress.") for m in sys.modules),
    }
print(json.dumps(out))
"""


def test_core_only_has_no_module_routes_and_no_identity(tmp_path):
    out = probe(_SNIPPET, {"GEOINT_CUSTOMER": "", "GEOINT_MASTER_DB_PATH": str(tmp_path / "m.duckdb"),
                           "GEOINT_MOSAIC_DB_PATH": str(tmp_path / "m.duckdb")})
    paths = [p for _, p in out["routes"]]
    leaked = [p for p in paths if p.startswith(_MODULE_PREFIXES)]
    assert leaked == [], f"module routes present without a module: {leaked[:8]}"
    assert out["customer_status"] == 200 and out["customer_body"] == {"customer": None}
    assert out["health"] == 200 and out["openapi"] == 200
    assert out["set_cookie"] == 0, "core must never set cookies"
    assert out["identity_modules"] == [], "core must not even import the access engine"
    assert out["fortress_threads"] == [], "no Fortress scheduler without the module"
    assert out["fortress_module_imported"] is False, "core-only boot must not import any Fortress code"
    # GIS surface is intact
    for needed in ("/conversion/formats", "/vector/run", "/raster/run", "/sql/run", "/whitebox/tools",
                   "/postgis/status", "/stitching/status", "/changedetect/status", "/shutdown"):
        assert needed in paths, f"core lost {needed}"
    # core-only is a strict subset of today's table
    assert {(m, p) for m, p in out["routes"]} - baseline_route_pairs() <= {("GET", "/customer"), ("GET", "/customers")}


def test_module_on_serves_customer_info(tmp_path):
    out = probe("""
        import json
        from fastapi.testclient import TestClient
        from geoint.main import app
        with TestClient(app) as c:
            r = c.get("/customer")
            threads = sorted(t.name for t in __import__("threading").enumerate() if "fortress" in t.name)
        print(json.dumps({"body": r.json(), "threads": threads}))
    """, {"GEOINT_MASTER_DB_PATH": str(tmp_path / "m.duckdb"), "GEOINT_MOSAIC_DB_PATH": str(tmp_path / "m.duckdb"),
          "FORTRESS_CATALOG_DB_PATH": str(tmp_path / "m.duckdb"), "FORTRESS_OPS_DB_PATH": str(tmp_path / "m.duckdb"),
          "GEOINT_ACCESS_MODE": "off"})
    cust = out["body"]["customer"]
    assert cust["id"] == "fortress_sicd" and cust["display_name"] == "Fortress_SICD"
    assert cust["access_mode"] == "off" and cust["api_prefix"] == "/fortress"
    assert cust["terminology"]["location"] == "Sector"
    assert "fortress-scheduler" in out["threads"], "the module's scheduler job must start"
