from tmc.ingest.os_articles import select_population

LONG = "x" * 300


def doc(i, content=LONG, h=None, table="scraped_articles", url="u"):
    return dict(source_table=table, article_id=str(i), content=content, content_hash=h or f"h{i}", url=url)


def test_intake_filters_and_order():
    docs = [doc(1), doc(2, content="short"), doc(3, h="h1"), doc(4), doc("x"), doc(5, url=""), doc(1), doc(6)]
    pop, c = select_population(docs, n=10, already={("scraped_articles", 4)})
    assert [d["article_id"] for d in pop] == ["1", "6"]
    assert c == dict(scanned=8, dropped_short_content=1, dropped_duplicate_content_hash=1,
                     skipped_already_labelled=1, dropped_bad_key=1, dropped_no_url=1, dropped_duplicate_key=1,
                     population=2)


def test_stops_at_n_without_consuming_more():
    consumed = []

    def gen():
        for i in range(100):
            consumed.append(i)
            yield doc(i)

    pop, c = select_population(gen(), n=3)
    assert len(pop) == 3 and c["population"] == 3 and len(consumed) == 4   # the 4th is pulled, then loop breaks


def test_same_article_id_in_two_tables_is_two_articles():
    pop, _ = select_population([doc(1, table="a"), doc(1, table="b", h="other")], n=5)
    assert len(pop) == 2


class _FakeClient:
    def __init__(self, docs):
        self.docs = docs

    def search(self, index, body, request_timeout=None):
        f = body["query"]["bool"]["filter"]
        t, ids = f[0]["term"]["source_table"], set(f[1]["terms"]["article_id"])
        return {"hits": {"hits": [{"_source": d} for d in self.docs if d["source_table"] == t and str(d["article_id"]) in ids]}}


def test_fetch_keys_collapses_only_identical_copies():
    import pytest
    from tmc.ingest.os_articles import fetch_keys
    a_old = dict(source_table="t", article_id=1, content_hash="h1", ingested_at="2026-09-08T10:00:00+05:30", content="old")
    a_new = dict(a_old, ingested_at="2026-10-09T16:56:00+05:30", content="new")
    b = dict(source_table="t", article_id=2, content_hash="h2", ingested_at="2026-10-08T09:00:00+05:30")
    c = _FakeClient([a_old, a_new, b])
    with pytest.raises(RuntimeError, match="do not resolve"):
        fetch_keys(c, "ix", [("t", 1), ("t", 2)])                                  # default: a doubled key aborts
    got = fetch_keys(c, "ix", [("t", 1), ("t", 2)], collapse_identical=True)
    assert [d["content"] if d["article_id"] == 1 else d["article_id"] for d in got] == ["new", 2] and fetch_keys.last_collapsed == 1
    diff = _FakeClient([a_old, dict(a_new, content_hash="other"), b])
    with pytest.raises(RuntimeError, match="do not resolve"):
        fetch_keys(diff, "ix", [("t", 1), ("t", 2)], collapse_identical=True)     # differing copies still abort


def test_fetch_keys_collapse_latest_resolves_differing_copies_to_the_newest():
    import pytest
    from tmc.ingest.os_articles import fetch_keys
    old = dict(source_table="t", article_id=1, content_hash="h-old", ingested_at="2026-09-01T10:00:00+05:30", content="v1")
    new = dict(old, content_hash="h-new", ingested_at="2026-10-09T16:56:00+05:30", content="v2")
    ok = dict(source_table="t", article_id=2, content_hash="h2", ingested_at="2026-10-08T09:00:00+05:30")
    c = _FakeClient([old, new, ok])
    with pytest.raises(RuntimeError, match="do not resolve"):
        fetch_keys(c, "ix", [("t", 1), ("t", 2)], collapse_identical=True)          # identical-only mode still aborts on differing copies
    got = fetch_keys(c, "ix", [("t", 1), ("t", 2)], collapse_latest=True)
    assert [d["content"] if d["article_id"] == 1 else d["article_id"] for d in got] == ["v2", 2]
    assert fetch_keys.last_collapsed_differing == 1 and fetch_keys.last_collapsed == 0
    with pytest.raises(RuntimeError, match="do not resolve"):
        fetch_keys(_FakeClient([ok]), "ix", [("t", 1)], collapse_latest=True)       # a missing key still raises
