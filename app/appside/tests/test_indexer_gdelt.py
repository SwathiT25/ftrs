import pytest
from indexer import gdelt

ENV = {"APPSIDE_ALLOWED_HOSTS": "app-pg,app-os,embed", "PGHOST": "app-pg", "PGPORT": "5432", "PGDATABASE": "app_news",
       "PGUSER": "appside_indexer", "OPENSEARCH_URL": "https://app-os:9200", "EMBEDDING_URL": "http://embed/v1/embeddings"}


def test_allowed_targets_pass():
    assert gdelt.check_targets(ENV, ["--source-table", "scraped_articles"]) == ["app-pg", "app-os", "embed"]


@pytest.mark.parametrize("key", gdelt.REQUIRED_ENV)
def test_missing_target_refused(key):
    with pytest.raises(gdelt.TargetRefused):
        gdelt.check_targets({k: v for k, v in ENV.items() if k != key}, [])


def test_production_host_refused():
    with pytest.raises(gdelt.TargetRefused, match="10.10.180.241"):
        gdelt.check_targets({**ENV, "OPENSEARCH_URL": "https://10.10.180.241:9200"}, [])


@pytest.mark.parametrize("flag", ["--host=10.10.180.241", "--opensearch-url", "--embedding-url"])
def test_target_flags_refused(flag):
    with pytest.raises(gdelt.TargetRefused):
        gdelt.check_targets(ENV, [flag, "x"])


def test_query_reads_clean_rows_only():
    sql = gdelt.build_clean_query("scraped_articles")
    assert "JOIN clean.news_articles c ON c.source_url = s.sourceurl" in sql
    assert "c.content AS article_content" in sql and "s.globaleventid" in sql
    assert "FROM raw.scraped_articles sa" not in sql
    # the rest of the vendored query (GKG/events/mentions joins, ordering) is untouched
    assert "LEFT JOIN raw.article_publication_metadata pub" in sql and sql.rstrip().endswith("LIMIT %(limit)s")


def test_trusted_table_has_no_globaleventid():
    sql = gdelt.build_clean_query("scraped_articles_trusted", article_ids=[1])
    assert "s.globaleventid" not in sql and "sa.id = ANY(%(article_ids)s)" in sql
