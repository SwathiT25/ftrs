"""SDK contract suite: it must reject a non-conforming backend (the Fortress adapters are checked in services/satellite_imagery_service/fortress/tests)."""
from __future__ import annotations

from geoint.sdk.testing import validate_mosaic_backend


def test_contract_suite_catches_a_bad_backend():
    class Bad:
        def ensure_schema(self): ...
        def locations(self, source): return [{"nope": 1}]
        def mosaics(self, source, location_id=None): return []
        def mosaic(self, mosaic_id): return None
        def mosaic_counts(self, source): return {}
        def changes(self, source, location_id=None): return []
        def resolve_path(self, mosaic_id): return ''
        def sync_live(self, *a, **k): ...
        def database_path(self): return ""
        def register_live_mosaic(self, **k): return 0
        def register_live_change(self, change, *, location_id): ...
        def sync_historical(self, l, m, c): return {}
        def register_location(self, **k): ...
        def unregister_location(self, i): ...
        def ingestion(self): return None
        def health(self): return ["not a HealthCheckResult"]

    problems = validate_mosaic_backend(Bad())
    assert any("missing keys" in p for p in problems)
    assert any("HealthCheckResult" in p for p in problems)


def test_contract_suite_rejects_object_missing_port_methods():
    class Incomplete:
        def ensure_schema(self): ...

    assert validate_mosaic_backend(Incomplete()) == ["object does not implement the MosaicBackend port (missing methods)"]
