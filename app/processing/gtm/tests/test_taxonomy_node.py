import copy

import psycopg
import pytest

from config.settings import EXPECTED_TIER_COUNTS
from tmc import assets, schema, taxonomy_node as tn


@pytest.fixture(scope="module")
def real_rows():
    nodes, _ = assets.load_taxonomy()
    return tn.rows_from_nodes(nodes, "v4.1")


def test_real_taxonomy_loads_with_sound_hierarchy(real_rows):
    counts = {t: sum(r["tier"] == t for r in real_rows) for t in tn.TIERS}
    assert counts == dict(EXPECTED_TIER_COUNTS) and len(real_rows) == 450
    assert tn.check_hierarchy(real_rows) == []
    assert {r["code"] for r in real_rows if not r["in_scope"]} == {c for c in (r["code"] for r in real_rows) if c.startswith("D00")}
    assert sum(r["is_catch_all"] for r in real_rows) == 20
    # parents come before children, so a row-by-row insert never meets a missing parent
    seen = set()
    for r in real_rows:
        assert r["parent"] is None or r["parent"] in seen
        seen.add(r["code"])


def test_rows_are_deterministic_and_sort_order_is_unique(real_rows):
    nodes, _ = assets.load_taxonomy()
    assert tn.rows_from_nodes(nodes, "v4.1") == real_rows                       # repeatable: a reload reproduces identical rows
    orders = [r["sort_order"] for r in real_rows]
    assert len(set(orders)) == len(orders) == 450
    by_code = sorted(real_rows, key=lambda r: r["code"])
    assert [r["sort_order"] for r in by_code] == list(range(450))               # sort_order follows the code order


@pytest.mark.parametrize("mutate,expect", [
    (lambda rows: rows[-1].update(parent="D01.T01"), "expected a category"),                     # sub-topic under a topic
    (lambda rows: rows[-1].update(parent="D99.T01.C01"), "missing parent"),                      # orphan
    (lambda rows: next(r for r in rows if r["tier"] == "category").update(code="D01.T01.C1"), "does not match the category pattern"),
    (lambda rows: rows[0].update(name="   "), "empty name"),
    (lambda rows: rows[0].update(parent="D01"), "a domain has no parent"),
    (lambda rows: next(r for r in rows if r["tier"] == "topic" and r["code"].startswith("D03")).update(parent="D02"), "not under parent"),
    (lambda rows: next(r for r in rows if r["code"] == "D00").update(in_scope=True), "in_scope must be false"),
    (lambda rows: rows.append(dict(rows[0])), "duplicate codes"),
])
def test_hierarchy_checker_rejects_broken_taxonomies(real_rows, mutate, expect):
    rows = copy.deepcopy(real_rows)
    mutate(rows)
    assert any(expect in p for p in tn.check_hierarchy(rows)), tn.check_hierarchy(rows)[:3]


def test_load_refuses_an_unsound_hierarchy():
    bad = [dict(code="D01", tier="domain", name="x", parent=None, in_scope=True, sort_order=0, is_catch_all=False, taxonomy_version="v")]
    bad.append(dict(code="D01.T01.C01", tier="category", name="y", parent="D01", in_scope=True, sort_order=1, is_catch_all=False, taxonomy_version="v"))
    with pytest.raises(ValueError, match="not sound"):
        tn.load(object(), "tmc", bad)                                            # rejected before any SQL is attempted


def _apply(conn, probe):
    schema.apply(conn, probe)


@pytest.mark.live_db
def test_database_constraints_trigger_and_idempotent_reload(dsn, probe_schema, real_rows):
    with psycopg.connect(dsn) as conn:
        try:
            _apply(conn, probe_schema)
            assert tn.load(conn, probe_schema, real_rows) == 450
            first = _dump(conn, probe_schema)
            assert tn.load(conn, probe_schema, real_rows) == 450                   # reload: no duplicates, identical content
            assert [r[:7] for r in _dump(conn, probe_schema)] == [r[:7] for r in first] and len(first) == 450
            assert tn.verify(conn, probe_schema, EXPECTED_TIER_COUNTS)["problems"] == []
            ins = f"INSERT INTO {probe_schema}.taxonomy_node (code, tier, name, parent, sort_order, in_scope, taxonomy_version) VALUES (%s, %s, %s, %s, 999, %s, 'v')"
            cases = [
                (("D01.T01.C99", "category", "c", "D01", True), "taxonomy_node_parent_tier|tier above"),   # trigger: category under a domain
                (("D01.T01.C99", "category", "c", "D77.T01", True), "must hang under|foreign key"),       # orphan parent (the trigger fires before the FK check)
                (("D1.T01", "topic", "t", "D01", True), "taxonomy_node_code_matches_tier"),               # code shape
                (("D01.T98", "topic", "  ", "D01", True), "violates check"),                              # blank name
                (("D01.T98", "topic", "t", "D01", False), "taxonomy_node_in_scope_matches_d00"),          # in_scope flag vs D00 branch
                (("D00.T98", "topic", "t", "D00", True), "taxonomy_node_in_scope_matches_d00"),
            ]
            for params, needle in cases:
                with conn.cursor() as cur:
                    cur.execute("SAVEPOINT s")
                    with pytest.raises(psycopg.Error) as e:
                        cur.execute(ins, params)
                    assert any(n in str(e.value) for n in needle.split("|")), (params, str(e.value)[:160])
                    cur.execute("ROLLBACK TO SAVEPOINT s")
        finally:
            conn.rollback()


def _dump(conn, probe):
    with conn.cursor() as cur:
        cur.execute(f"SELECT code, tier, name, parent, sort_order, is_catch_all, in_scope FROM {probe}.taxonomy_node ORDER BY code")
        return cur.fetchall()
