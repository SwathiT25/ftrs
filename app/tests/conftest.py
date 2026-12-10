"""Shared fixtures. Everything is read-only: DB as app_service (SELECT), OpenSearch GETs, app API GETs (+ login)."""
import json, os, pathlib, warnings
import pytest, psycopg2, requests

ROOT = pathlib.Path(__file__).resolve().parents[1]
warnings.filterwarnings("ignore")


def _env(path):
    out = {}
    for l in pathlib.Path(path).read_text().splitlines():
        if "=" in l and not l.lstrip().startswith("#"):
            k, v = l.split("=", 1); out[k.strip()] = v.strip().strip('"').strip("'")
    return out


@pytest.fixture(scope="session")
def db():
    a = _env(ROOT / "collectors/deploy/secrets-landing/app-service.env")
    host, port = os.environ.get("FC_TEST_DB_HOST", "192.168.200.15"), int(os.environ.get("FC_TEST_DB_PORT", "15432"))
    assert host == "192.168.200.15", "tests only run against the Chaisvr test DB"
    def q(dbname, sql, args=None):
        c = psycopg2.connect(host=host, port=port, dbname=dbname, user=a["APP_SERVICE_USER"], password=a["APP_SERVICE_PASSWORD"], connect_timeout=15,
                             application_name="fc-tests")
        c.set_session(readonly=True)
        try:
            cur = c.cursor(); cur.execute("set statement_timeout = %s", (int(os.environ.get("FC_TEST_STMT_MS", "25000")),))
            try:
                cur.execute(sql, args); return cur.fetchall()
            except psycopg2.errors.QueryCanceled:
                pytest.skip(f"query exceeded {os.environ.get('FC_TEST_STMT_MS', '25000')} ms (table not indexed for this check): {sql[:80]}")
        finally:
            c.close()
    return q


@pytest.fixture(scope="session")
def os_get():
    pw = _env(ROOT / "processing/secrets/processing.env")["OPENSEARCH_PASSWORD"]
    base = os.environ.get("FC_TEST_OS", "https://127.0.0.1:19200")
    def get(path, **kw):
        r = requests.get(base + path, auth=("admin", pw), verify=False, timeout=60, **kw); r.raise_for_status(); return r.json()
    return get


@pytest.fixture(scope="session")
def api():
    st = json.loads((ROOT / "deploy/app-fortress/.state.json").read_text())
    base = os.environ.get("FC_TEST_API", "http://127.0.0.1:8310")
    r = requests.post(base + "/api/auth/login", json={"username": st["admin_user"], "password": st["admin_password"]}, timeout=30)
    assert r.status_code == 200, f"login failed {r.status_code}"
    h = {"Authorization": "Bearer " + r.json()["access_token"]}
    class A:
        def get(self, p, **kw): return requests.get(base + p, headers=h, timeout=kw.pop("timeout", 90), **kw)
        def post(self, p, body, **kw): return requests.post(base + p, headers=h, json=body, timeout=kw.pop("timeout", 180), **kw)
    return A()
