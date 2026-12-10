import pytest

from enrich import social_embed as se

ENV = {"APPSIDE_ALLOWED_HOSTS": "app-pg,embed", "PG_HOST": "app-pg", "PG_DBNAME": "app_social", "PG_USER": "appside_embed",
       "EMBEDDING_URL": "http://embed:8080/v1/embeddings"}


def test_targets_from_env_and_allowed():
    se.check(ENV)
    with pytest.raises(se.Refused, match="set PG_HOST"):
        se.check({k: v for k, v in ENV.items() if k != "PG_HOST"})
    with pytest.raises(se.Refused, match="not in APPSIDE_ALLOWED_HOSTS"):
        se.check({**ENV, "EMBEDDING_URL": "http://10.10.180.48:8080/v1/embeddings"})
    with pytest.raises(se.Refused, match="not in APPSIDE_ALLOWED_HOSTS"):   # optional endpoints are checked too
        se.check({**ENV, "RERANK_URL": "https://rerank.example.com/r"})


def test_vendored_code_is_the_servers_and_has_no_prod_defaults():
    cfg = (se.VENDOR / "app" / "config.py").read_text(encoding="utf-8")
    assert 'os.environ.get("PG_HOST", "")' in cfg and 'os.environ.get("EMBEDDING_URL", "")' in cfg
    assert (se.VENDOR / "app" / "ingestion" / "embed_ingest.py").is_file()
    assert (se.VENDOR / "app" / "ingestion" / "update_faiss_index.py").is_file()


def test_workdir_points_data_at_state(tmp_path):
    try:
        d = se.workdir(str(tmp_path / "state"), str(tmp_path))
    except OSError as e:
        pytest.skip(f"symlinks unavailable here: {e}")
    assert (d / "app" / "config.py").is_file()
    assert (d / "data").resolve() == (tmp_path / "state").resolve()
