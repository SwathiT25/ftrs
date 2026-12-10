import json

import pytest

from importer import imagery_forward as f

ENV = {"APPSIDE_ALLOWED_HOSTS": "app-pg,landing-pg,imagery-web", "PGHOST": "app-pg", "PGDATABASE": "app_imagery",
       "PGUSER": "u", "CONTROL_HOST": "landing-pg", "CONTROL_DB": "landing_imagery", "CONTROL_USER": "app_controller",
       "OWNER_BASE_URL": "http://imagery-web:8000"}


def test_targets_must_be_allowed():
    f.check_targets(ENV)
    with pytest.raises(f.TargetRefused, match="not in APPSIDE_ALLOWED_HOSTS"):
        f.check_targets({**ENV, "OWNER_BASE_URL": "http://10.10.1.5:8000"})
    with pytest.raises(f.TargetRefused, match="set CONTROL_HOST"):
        f.check_targets({k: v for k, v in ENV.items() if k != "CONTROL_HOST"})


class Cur:
    def __init__(self, db):
        self.db, self.rows = db, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        if "FROM imagery_in.units" in sql:
            pend = [(ep, k, p, h) for (ep, k), (p, h) in self.db.units.items() if self.db.sent.get((ep, k)) != h]
            self.rows = pend[: params[0]]
        elif "INSERT INTO control.reference" in sql:
            self.db.refs[params[0]] = json.loads(params[1])

    def executemany(self, sql, seq):
        for ep, k, h in seq:
            self.db.sent[(ep, k)] = h

    def fetchall(self):
        return self.rows


class DB:
    def __init__(self):
        self.units, self.sent, self.refs = {}, {}, {}

    def cursor(self):
        return Cur(self)

    def commit(self):
        pass


class FakeOwner:
    def __init__(self, fail=()):
        self.got, self.fail = [], set(fail)

    def ingest(self, ep, units):
        if ep in self.fail:
            raise RuntimeError("HTTP 503")
        self.got.append((ep, [u["key"] for u in units]))

    def get(self, path):
        if path.endswith("known-nights"):
            raise RuntimeError("HTTP 500")
        return {"path": path}


def test_forward_sends_new_and_changed_units_once():
    db = DB()
    db.units = {("mosaics", "a"): ({"x": 1}, "h1"), ("osm-events", "b"): ({"y": 2}, "h2")}
    owner = FakeOwner()
    assert f.forward(db, owner) == (2, 0)
    assert f.forward(db, owner) == (0, 0)                      # nothing twice
    db.units[("mosaics", "a")] = ({"x": 9}, "h9")              # changed upstream -> sent again
    assert f.forward(db, owner) == (1, 0)
    assert owner.got[-1] == ("mosaics", ["a"])


def test_a_failed_batch_stays_pending():
    db = DB()
    db.units = {("mosaics", "a"): ({}, "h1")}
    assert f.forward(db, FakeOwner(fail={"mosaics"})) == (0, 1)
    assert db.sent == {}
    assert f.forward(db, FakeOwner()) == (1, 0)


def test_reference_failure_keeps_the_previous_version():
    db = DB()
    db.refs["nightlight.known-nights"] = {"nights": {"2026-12-01": {}}}
    out = f.publish_reference(db, FakeOwner())
    assert out["imagery.known-mosaics"] == "ok" and "HTTP 500" in out["nightlight.known-nights"]
    assert db.refs["nightlight.known-nights"] == {"nights": {"2026-12-01": {}}}
    assert db.refs["osm.watch-areas"] == {"path": "/internal/v1/osm/watch-areas"}


def test_split_owner_routes_each_endpoint_to_its_service():
    env = {**ENV, "APPSIDE_ALLOWED_HOSTS": ENV["APPSIDE_ALLOWED_HOSTS"] + ",osm-web,nl-web",
           "OWNER_OSM_BASE_URL": "http://osm-web:8767", "OWNER_NIGHTLIGHT_BASE_URL": "http://nl-web:8766"}
    f.check_targets(env)
    with pytest.raises(f.TargetRefused, match="not in APPSIDE_ALLOWED_HOSTS"):
        f.check_targets({**ENV, "OWNER_OSM_BASE_URL": "http://10.10.1.5:8767"})

    class S:
        def __init__(self):
            self.calls, self.trust_env = [], True

        def post(self, url, json=None, headers=None, timeout=None):
            self.calls.append(("POST", url, headers))
            return type("R", (), {"status_code": 200, "text": ""})()

        def get(self, url, headers=None, timeout=None):
            self.calls.append(("GET", url, headers))
            return type("R", (), {"status_code": 200, "json": lambda self: {}})()

    s = S()
    o = f.Owners({**env, "OWNER_TOKEN": "t"}, session=s)
    for ep in ("mosaics", "annotations", "osm-events", "osm-status", "nightlight"):
        o.ingest(ep, [{"key": "k", "payload": {}}])
    for path in f.REFERENCE.values():
        o.get(path)
    got = {(m, u) for m, u, _ in s.calls}
    assert ("POST", "http://imagery-web:8000/internal/v1/ingest/mosaics") in got
    assert ("POST", "http://imagery-web:8000/internal/v1/ingest/annotations") in got
    assert ("POST", "http://osm-web:8767/internal/v1/ingest/osm-events") in got
    assert ("POST", "http://osm-web:8767/internal/v1/ingest/osm-status") in got
    assert ("POST", "http://nl-web:8766/internal/v1/ingest/nightlight") in got
    assert ("GET", "http://osm-web:8767/internal/v1/osm/watch-areas") in got
    assert ("GET", "http://nl-web:8766/internal/v1/nightlight/known-nights") in got
    assert ("GET", "http://imagery-web:8000/internal/v1/imagery/known-mosaics") in got
    assert all(h == {"Authorization": "Bearer t"} for _, _, h in s.calls)


def test_without_split_addresses_everything_goes_to_the_one_owner():
    o = f.Owners(ENV)
    assert not o.by_ep and not o.by_path
