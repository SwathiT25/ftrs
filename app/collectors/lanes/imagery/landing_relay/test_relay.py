"""Offline tests: the relay over a real local HTTP socket, with an in-memory store."""
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

import relay


class MemStore:
    def __init__(self):
        self.units, self.refs, self.fail = {}, {}, False

    def put(self, endpoint, units):
        if self.fail:
            raise RuntimeError("db down")
        for k, p in units:
            self.units[(endpoint, k)] = json.loads(p)
        return len(units)

    def reference(self, name):
        return self.refs.get(name)


@pytest.fixture
def srv():
    store = MemStore()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), relay.make_handler(store, "t0ken-for-tests"))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield store, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def call(url, method="GET", body=None, token="t0ken-for-tests"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_units_land_idempotently(srv):
    store, base = srv
    body = {"units": [{"key": "osm:1:2026-12-02", "payload": {"n": 1}}]}
    assert call(base + "/internal/v1/ingest/osm-events", "POST", body) == (200, {"accepted": 1})
    assert call(base + "/internal/v1/ingest/osm-events", "POST", body)[0] == 200
    assert store.units == {("osm-events", "osm:1:2026-12-02"): {"n": 1}}


@pytest.mark.parametrize("path,body,token,status", [
    ("/internal/v1/ingest/osm-events", {"units": [{"key": "a", "payload": {}}]}, None, 401),
    ("/internal/v1/ingest/osm-events", {"units": [{"key": "a", "payload": {}}]}, "wrong", 401),
    ("/internal/v1/ingest/users", {"units": [{"key": "a", "payload": {}}]}, "t0ken-for-tests", 404),
    ("/internal/v1/ingest/mosaics", {"units": []}, "t0ken-for-tests", 400),
    ("/internal/v1/ingest/mosaics", {"units": [{"key": "a b;drop", "payload": {}}]}, "t0ken-for-tests", 400),
    ("/internal/v1/ingest/mosaics", {"units": [{"key": "a", "payload": [1]}]}, "t0ken-for-tests", 400),
    ("/internal/v1/ingest/mosaics", {"units": [{"key": "a", "payload": {}, "sql": "x"}]}, "t0ken-for-tests", 400),
])
def test_bad_requests_are_refused(srv, path, body, token, status):
    assert call(srv[1] + path, "POST", body, token)[0] == status


def test_db_failure_is_a_retryable_503(srv):
    store, base = srv
    store.fail = True
    assert call(base + "/internal/v1/ingest/mosaics", "POST", {"units": [{"key": "a", "payload": {}}]})[0] == 503


def test_reference_is_served_only_once_published(srv):
    store, base = srv
    assert call(base + "/internal/v1/imagery/known-mosaics")[0] == 503      # never an invented "nothing known"
    store.refs["imagery.known-mosaics"] = {"places": {"delhi": [["2026-12-01", 17]]}}
    assert call(base + "/internal/v1/imagery/known-mosaics") == (200, {"places": {"delhi": [["2026-12-01", 17]]}})
    assert call(base + "/internal/v1/imagery/known-mosaics", token=None)[0] == 401
    assert call(base + "/health/live", token=None) == (200, {"ok": True})
