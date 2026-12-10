import pathlib, subprocess, requests

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_ENV1_guard_rejects_production_db():
    r = subprocess.run(["bash", "-c", f'PGHOST=10.10.180.241 PROC_ALLOWED_DB_HOSTS=192.168.200.15 . {ROOT}/processing/jobs/_common.sh'], capture_output=True, text=True)
    assert r.returncode != 0, "processing guard accepted the production DB host"


def test_ENV2_secrets_gitignored():
    ig = (ROOT / ".gitignore").read_text()
    for p in ("processing/secrets/", "deploy/app-fortress/backend.env", "deploy/app-fortress/.state.json"):
        assert p in ig, p


def test_ENV3_app_service_can_read_pipeline_schemas(db):
    for dbname, sql in (("landing_news", "select count(*) from tmc.m_event_base"), ("landing_news", "select count(*) from evg_implementation_testing.events"),
                        ("landing_news", "select count(*) from unified_chat_sessions")):
        assert db(dbname, sql)[0][0] >= 0


def test_ENV4_opensearch_indices_and_vectors(os_get):
    for ix in ("full-articles", "social-posts", "satp-v1"):
        m = os_get(f"/{ix}/_mapping"); props = next(iter(m.values()))["mappings"]["properties"]
        assert props["embedding"]["type"] == "knn_vector" and props["embedding"]["dimension"] == 1024, ix
    assert os_get("/_cluster/health")["status"] in ("green", "yellow")


def test_ENV5_indices_writable(os_get):
    for ix in ("full-articles-v1", "social-posts", "satp-v1"):
        s = os_get(f"/{ix}/_settings/index.blocks*?flat_settings").get(ix, {}).get("settings", {})
        assert not s.get("index.blocks.read_only_allow_delete"), f"{ix} is read-only (disk flood-stage?)"
