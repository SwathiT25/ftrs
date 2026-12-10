"""Scope-gate switch (config/gates.py, scripts/relabel_gate.py): the owner's 'show only high-confidence D01-D09' rule."""
import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pytest

from config import gates
from tmc import schema
from tmc.events import aggregate

spec = importlib.util.spec_from_file_location("relabel_gate", Path(__file__).resolve().parent.parent / "scripts" / "relabel_gate.py")
rg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rg)

MV = "A0r-test"
T0 = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)


def test_registry_accepts_only_exact_registered_gates():
    assert gates.is_known(gates.G0) and gates.is_known(gates.G1)
    assert gates.G1["min_confidence"] == 0.8 and gates.G1["excluded_domains"] == ["D00"]        # D00 handling unchanged
    assert not gates.is_known(dict(gates.G1, min_confidence=0.7))                                 # a silently edited threshold is refused
    assert not gates.is_known(dict(gates.G1, excluded_domains=[]))
    assert not gates.is_known(dict(gates.G1, gate_version="g1-other"))
    assert gates.is_known(dict(gate_version="g1-conf80", min_confidence=0.800000011920929, min_margin=0.0, excluded_domains=["D00"]))   # REAL round trip


def test_in_scope_reference_matches_the_view_definition():
    g = gates.G1
    assert gates.in_scope("D03", 0.80, 0.0, g) and not gates.in_scope("D03", 0.799, 0.5, g)
    assert not gates.in_scope("D00", 0.99, 0.9, g)                                                # D00 stays out at any confidence
    assert gates.in_scope("D05", 0.05, 0.0, gates.G0)                                             # g0: no floor


def _setup(conn, probe):
    schema.apply(conn, probe)
    with conn.cursor() as cur:
        cur.execute(f"INSERT INTO {probe}.run_log (stage, status) VALUES ('classify', 'ok') RETURNING run_id")
        return cur.fetchone()[0]


def _article(conn, probe, run, aid, event, category, conf):
    with conn.cursor() as cur:
        cur.execute(f"""INSERT INTO {probe}.article_label (source_table, article_id, model_version, url, run_id, category_id, topic_id, domain_id,
                        subtopic_id, category_confidence, category_margin, subtopic_confidence, top3, embedding_source, taxonomy_version,
                        gate_version_at_run, classified_at)
                        VALUES ('t', %s, %s, %s, %s, %s, %s, %s, %s, %s, 0.3, 0.5, '[]'::jsonb, 'opensearch', 'v4.1', 'g0-uncalibrated', %s)""",
                    (aid, MV, f"https://x/{aid}", run, category, category[:7], category[:3], category + ".S01", conf, T0))
        cur.execute(f"INSERT INTO {probe}.article_event_map (source_table, article_id, globaleventid, mentionidentifier, link_kind) VALUES ('t', %s, %s, %s, 'mention')",
                    (aid, event, f"https://x/{aid}"))


def _rows(conn, probe, gate):
    with conn.cursor() as cur:
        cur.execute(f"SELECT globaleventid, category_id, n_articles, n_in_scope FROM {probe}.event_label WHERE gate_version = %s ORDER BY 1", (gate,))
        return cur.fetchall()


@pytest.mark.live_db
def test_gate_switch_relabels_events_keeps_old_rows_and_verifies_against_the_active_gate(dsn, probe_schema):
    p = probe_schema
    with psycopg.connect(dsn) as conn:
        try:
            run = _setup(conn, p)
            _article(conn, p, run, 1, 101, "D01.T01.C01", 0.90)                  # event 101: one confident article
            _article(conn, p, run, 2, 102, "D01.T01.C01", 0.60)                  # event 102: only a weak article
            _article(conn, p, run, 3, 103, "D02.T04.C01", 0.85)                  # event 103: one confident, one weak
            _article(conn, p, run, 4, 103, "D02.T04.C02", 0.50)
            _article(conn, p, run, 5, 104, "D00.T01.C01", 0.99)                  # event 104: D00 only
            aggregate.upsert(conn, p, [run], MV)
            assert [r[0] for r in _rows(conn, p, "g0-uncalibrated")] == [101, 102, 103]

            assert rg.activate(conn, p, gates.G1) == ["g0-uncalibrated"]
            with conn.cursor() as cur:
                cur.execute(f"SELECT array_agg(gate_version) FROM {p}.gate_config WHERE is_active")
                assert cur.fetchone()[0] == ["g1-conf80"]
            aggregate.upsert(conn, p, [run], MV)

            assert _rows(conn, p, "g1-conf80") == [(101, "D01.T01.C01", 1, 1), (103, "D02.T04.C01", 2, 1)]   # event 102 gets no label; 103 votes with its confident article only
            assert [r[0] for r in _rows(conn, p, "g0-uncalibrated")] == [101, 102, 103]                          # rollback material is kept
            assert aggregate.unsupported_event_labels(conn, p, MV) == 0                                           # judged against the ACTIVE gate only

            with conn.cursor() as cur:                                                                            # a stray g1 row with no confident article behind it is caught ...
                cur.execute(f"""INSERT INTO {p}.event_label (globaleventid, model_version, gate_version, category_id, topic_id, domain_id, n_articles, n_in_scope,
                                agreement_share, label_entropy, first_labelled_at) VALUES (102, %s, 'g1-conf80', 'D01.T01.C01', 'D01.T01', 'D01', 1, 1, 1, 0, %s)""", (MV, T0))
            assert aggregate.unsupported_event_labels(conn, p, MV) == 1
            res = aggregate.refresh_for_articles(conn, p, [("t", 2)], MV)                                         # ... and removed by the refresh, without touching g0 rows
            assert res["deleted"] == 1
            assert [r[0] for r in _rows(conn, p, "g1-conf80")] == [101, 103]
            assert [r[0] for r in _rows(conn, p, "g0-uncalibrated")] == [101, 102, 103]

            assert rg.activate(conn, p, gates.G1) == ["g1-conf80"]                                                # idempotent
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_activate_refuses_a_gate_row_whose_parameters_differ_from_the_registry(dsn, probe_schema):
    p = probe_schema
    with psycopg.connect(dsn) as conn:
        try:
            _setup(conn, p)
            with conn.cursor() as cur:
                cur.execute(f"INSERT INTO {p}.gate_config (gate_version, min_confidence, min_margin, excluded_domains, is_active) VALUES ('g1-conf80', 0.7, 0, ARRAY['D00'], FALSE)")
            with pytest.raises(SystemExit):
                rg.activate(conn, p, gates.G1)
        finally:
            conn.rollback()
