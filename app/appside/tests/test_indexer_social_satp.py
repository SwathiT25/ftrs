import pytest
from indexer import social_satp as s

ENV = {"APPSIDE_ALLOWED_HOSTS": "app-pg,app-os,embed", "SOCIAL_PGHOST": "app-pg", "SOCIAL_PGPORT": "5432",
       "SOCIAL_PGDATABASE": "app_social", "SOCIAL_PGUSER": "appside_indexer", "SOCIAL_PGPASSWORD": "x" * 8,
       "SATP_DB_DSN": "postgresql://appside_indexer@app-pg:5432/app_news?options=-csearch_path%3Draw,public",
       "OPENSEARCH_URL": "https://app-os:9200", "OPENSEARCH_PASSWORD": "y" * 8, "EMBEDDING_URL": "http://embed:8080/v1/embeddings"}


def test_configure_points_the_script_at_our_files(tmp_path):
    s.configure(ENV, workdir=tmp_path, state=tmp_path)
    from dotenv import dotenv_values
    assert dotenv_values(s.sync.SOCIAL_ENV_PATH)["PG_HOST"] == "app-pg"
    assert dotenv_values(s.sync.PIPELINE_ENV_PATH)["OPENSEARCH_URL"] == "https://app-os:9200"
    assert s.sync.SATP_SYNC_PATH.name == "satp_index_sync.py" and s.sync.SATP_SYNC_PATH.exists()
    assert "/home/pazil" not in str(s.sync.SOCIAL_ENV_PATH) + str(s.sync.CHECKPOINT_PATH)
    assert s.sync.get_active_satp_dsn  # SATP_DB_DSN is required, so its /proc scan is never reached


@pytest.mark.parametrize("key", s.REQUIRED_ENV)
def test_missing_setting_refused(key):
    with pytest.raises(s.TargetRefused):
        s.check_targets({k: v for k, v in ENV.items() if k != key})


@pytest.mark.parametrize("key,value", [("SOCIAL_PGHOST", "10.10.116.215"),
                                       ("SATP_DB_DSN", "postgresql://u@10.10.180.241:13355/shaktidb_news"),
                                       ("OPENSEARCH_URL", "https://10.10.180.241:9200")])
def test_production_targets_refused(key, value):
    with pytest.raises(s.TargetRefused):
        s.check_targets({**ENV, key: value})


def test_scope_narrows_social_tables_and_halves(monkeypatch):
    monkeypatch.setattr(s.sync, "SOCIAL", dict(s.sync.SOCIAL))
    monkeypatch.setattr(s.sync, "process_satp", s.sync.process_satp)
    monkeypatch.setattr(s.sync, "process_social", s.sync.process_social)
    s.apply_scope({"SOCIAL_TABLES": "facebook_posts, reddit_posts", "INDEX_ONLY": "social"})
    assert list(s.sync.SOCIAL) == ["facebook_posts", "reddit_posts"]
    assert s.sync.process_satp(None) == {}                       # the SATP half is skipped
    assert s.sync.process_social is not None and s.sync.process_social.__name__ != "<lambda>"


def test_scope_satp_only_skips_social(monkeypatch):
    monkeypatch.setattr(s.sync, "process_social", s.sync.process_social)
    s.apply_scope({"INDEX_ONLY": "SATP"})
    assert s.sync.process_social(None) == {}


@pytest.mark.parametrize("env", [{"SOCIAL_TABLES": "facebook_posts,not_a_table"}, {"INDEX_ONLY": "both"}])
def test_scope_bad_values_refused(env, monkeypatch):
    monkeypatch.setattr(s.sync, "SOCIAL", dict(s.sync.SOCIAL))
    with pytest.raises(s.TargetRefused):
        s.apply_scope(env)


def test_scope_default_changes_nothing(monkeypatch):
    before = dict(s.sync.SOCIAL)
    monkeypatch.setattr(s.sync, "SOCIAL", dict(before))
    s.apply_scope({})
    assert s.sync.SOCIAL == before
