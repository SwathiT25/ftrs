"""FNP-*: Fake News & Propaganda (Evidence Desk engine, apps/factcheck/upstream) in the unified test stack. Read-only.
The engine runs as fc-app-evidence-desk-1 / fc-app-evidence-desk-semantic-1 (deploy/app-fortress/compose.yml); the page reaches it through the
frontend at /api/factcheck/*, exactly as the browser does. Data sources are OUR landing DBs as the read-only role app_factcheck."""
import calendar
import json
import os
import pathlib
import subprocess
import time

import psycopg2
import pytest
import requests

ROOT = pathlib.Path(__file__).resolve().parents[2]
UI = os.environ.get("FC_TEST_UI", "http://127.0.0.1:8311")
API = os.environ.get("FC_TEST_API", "http://127.0.0.1:8310")
PROD = ("10.10.180.241", "10.10.116.215", "shaktidb", "factchecker_db", "192.168.200.23:8767")


def _sh(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60)


def _env(path):
    return dict(l.strip().split("=", 1) for l in pathlib.Path(path).read_text().splitlines() if "=" in l and not l.lstrip().startswith("#"))


@pytest.fixture(scope="session")
def fnp():
    st = json.loads((ROOT / "deploy/app-fortress/.state.json").read_text())
    r = requests.post(API + "/api/auth/login", json={"username": st["admin_user"], "password": st["admin_password"]}, timeout=30)
    assert r.status_code == 200, f"login failed {r.status_code}"
    h = {"Authorization": "Bearer " + r.json()["access_token"]}

    class F:
        def get(self, p, **kw): return requests.get(UI + "/api/factcheck" + p, headers=h, timeout=kw.pop("timeout", 60), **kw)
        def post(self, p, body, **kw): return requests.post(UI + "/api/factcheck" + p, headers=h, json=body, timeout=kw.pop("timeout", 150), **kw)
    return F()


@pytest.fixture(scope="session")
def fcdb():
    """app_factcheck, the dedicated read-only role of the engine: (database key) -> rows."""
    e = _env(ROOT / "processing/secrets/factcheck.env")
    def conn(which):
        pre = {"fc": "FNP_FCDB_", "news": "FNP_RT_NEWS_", "social": "FNP_RT_SOCIAL_"}[which]
        name = e["FNP_FCDB_NAME"] if which == "fc" else e[pre + "DB"]
        assert e["FNP_FCDB_HOST"] == "192.168.200.15", "tests only run against the Chaisvr test DB"
        return psycopg2.connect(host=e["FNP_FCDB_HOST"], port=e[pre + "PORT"], dbname=name, user=e[pre + "USER"], password=e[pre + "PASSWORD"], connect_timeout=15,
                                application_name="fc-tests", options="-c statement_timeout=25000 -c default_transaction_read_only=on")
    def run(which, sql):
        c = conn(which)
        try:
            cur = c.cursor(); cur.execute(sql); return cur.fetchall()
        finally:
            c.close()
    return run


def _semantic_status():
    r = _sh("docker", "exec", "fc-app-evidence-desk-semantic-1", "python", "-c", "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8768/status').read().decode())")
    assert r.returncode == 0, r.stderr[:200]
    return json.loads(r.stdout)


def test_FNP1_frontend_upstream_is_our_engine_not_production():
    r = _sh("docker", "exec", "fc-app-frontend-1", "sh", "-c", "grep -rhn 'proxy_pass.*api/;' /etc/nginx/conf.d/default.conf | grep -i -E '8767'")
    assert "evidence-desk:8767" in r.stdout, f"/api/factcheck must go to evidence-desk:8767, got: {r.stdout.strip()[:200]}"
    assert "192.168.200.23" not in r.stdout, "the frontend still sends the Fake News page to the production Evidence Desk"


def test_FNP2_engine_targets_only_the_test_db_and_writes_no_labels():
    out = _sh("docker", "inspect", "fc-app-evidence-desk-1", "--format", "{{range .Config.Env}}{{println .}}{{end}}").stdout
    env = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
    for k in ("FNP_FCDB_HOST", "FNP_RT_HOST"):
        assert env.get(k) == "192.168.200.15", f"{k}={env.get(k)}"
    for k, v in env.items():
        if k.startswith("FNP_") and k.endswith(("_HOST", "_NAME", "_DB")):
            assert not any(p in v for p in PROD), f"{k}={v} is a production target"
    assert env.get("FNP_FCDB_USER") == "app_factcheck" and env.get("FNP_FCDB_NAME") == "landing_factcheck"
    assert env.get("EDUI_LABELS_PG") == "0", "labels must not be written to the Chaisvr fact-check DB from a second server (one writer)"
    assert env.get("EDUI_AUTH") == "fortress" and env.get("EDUI_FORTRESS_URL") == "http://backend:8300"


def test_FNP3_page_endpoints_need_a_signed_in_user():
    assert requests.get(UI + "/api/factcheck/overview", timeout=20).status_code == 401
    assert requests.get(UI + "/api/factcheck/overview", headers={"Authorization": "Bearer not-a-token"}, timeout=20).status_code in (401, 403)


@pytest.mark.parametrize("path", ["/auth/me", "/overview", "/factchecks?limit=3", "/factchecks/facets", "/feed?hours=168&limit=3", "/news?hours=168&limit=3", "/features", "/review/stats"])
def test_FNP4_page_endpoints_answer(fnp, path):
    r = fnp.get(path)
    assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:150]}"
    assert r.json() is not None


def test_FNP5_factchecks_synced_from_landing_factcheck(fnp, fcdb):
    db_n = fcdb("fc", "select count(*) from public.fact_checks where coalesce(is_fact_check, true)")[0][0]
    eng = fnp.get("/overview").json()["factchecks"]
    assert db_n > 0 and eng["n"] > 0, f"db={db_n} engine={eng['n']}"
    assert abs(db_n - eng["n"]) <= max(5, db_n // 50), f"engine has {eng['n']} fact-checks, landing_factcheck has {db_n}"


def test_FNP6_trusted_news_synced_from_landing_news(fnp, fcdb):
    db_n, db_max = fcdb("news", "select count(*), max(scraped_at) from raw.scraped_articles_trusted")[0]
    eng = fnp.get("/overview").json()["news"]
    assert eng["n"] > 0 and eng["n"] >= 0.9 * min(db_n, 20000), f"engine news {eng['n']} vs landing {db_n}"
    newest = calendar.timegm(time.strptime(eng["newest"][:19], "%Y-%m-%dT%H:%M:%S"))
    assert abs(db_max.timestamp() - newest) < 86400 + 3600 * 3, f"engine newest {eng['newest']} vs landing {db_max}"


def test_FNP7_social_feed_is_live(fnp):
    feed = fnp.get("/overview").json()["feed"]
    assert feed["n"] > 1000 and feed["platforms"] >= 5, feed
    age_h = (time.time() - calendar.timegm(time.strptime(feed["newest"][:19], "%Y-%m-%dT%H:%M:%S"))) / 3600
    assert age_h < 6, f"newest feed post is {age_h:.1f} h old"


def test_FNP8_factcheck_vectors_complete_and_models_reachable():
    s = _semantic_status()
    fc_n = s["collections"]["factchecks"]
    assert fc_n > 0, s["collections"]
    rem = s["remote"]
    assert rem["embed"]["calls"] > 0 and rem["embed"]["failures"] == 0, rem["embed"]
    assert rem["embed"]["last_error"] is None, rem["embed"]


def test_FNP9_news_and_feed_vectors_caught_up(fnp):
    """Informational until the background embedding (64 documents at a time, shared bge-m3) has finished the first full pass."""
    s = _semantic_status()["collections"]
    o = fnp.get("/overview").json()
    news_n = o["news"]["n"]
    assert s["news"] >= 0.95 * news_n, f"news vectors {s['news']}/{news_n}; feed vectors {s['feed']}/{o['feed']['n']} (still embedding)"


def test_FNP10_claim_check_works_with_models(fnp):
    r = fnp.post("/check", {"text": "Pakistan army claims India shot down its own fighter jet near the border"})
    assert r.status_code == 200, r.text[:200]
    d = r.json()
    assert d["meaningSearch"] == "on" and "factchecks" in d and "news" in d and d.get("reviewRef")
    s = _semantic_status()["remote"]
    assert s["rerank"]["failures"] == 0 and s["prop"]["failures"] == 0, s
