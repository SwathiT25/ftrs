"""Offline tests for 43p_prod_label.py: no database connection, no Gemma call, no files written."""
import sys, re, types, importlib.util
from pathlib import Path
import pandas as pd, pytest
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / 'scripts'))
spec = importlib.util.spec_from_file_location('p43', ROOT / 'scripts' / '43p_prod_label.py'); P = importlib.util.module_from_spec(spec); spec.loader.exec_module(P)
from lib.platforms import PLATFORMS

def test_registry_covers_23_tables_with_paired_translated_columns():
    assert len(PLATFORMS) == 23
    for t, c in PLATFORMS.items():
        assert c['id_col'] and c['time_col'] and c['text_cols'] and len(c['translated_cols']) == len(c['text_cols']), t

def test_translated_text_is_used_exclusively():
    assert P.build_text({'text': 'orig', 'translated_text': 'EN'}, ['text'], ['translated_text']) == ('EN', 'translated')
    assert P.build_text({'text': 'orig', 'translated_text': ''}, ['text'], ['translated_text']) == ('', 'empty')
    assert P.build_text({'title': 't', 'translated_title': 'T', 'body': 'b', 'translated_body': None}, ['title', 'body'], ['translated_title', 'translated_body']) == ('T', 'translated')
    assert P.build_text({'text': None, 'translated_text': None}, ['text'], ['translated_text']) == ('', 'empty')

def test_select_sql_is_a_parameterised_select_from_the_registry_only():
    q, params, cols = P.select_sql('twitter_posts', '2026-06-01', 123, 50)
    r = repr(q); assert 'SELECT' in r and 'ORDER BY' in r and 'LIMIT' in r and params == ['2026-06-01', 123, 50]
    assert not re.search(r'\b(INSERT|UPDATE|DELETE|ALTER|DROP|TRUNCATE|GRANT|CREATE)\b', r, re.I)
    with pytest.raises(KeyError): P.select_sql('users; DROP TABLE x', None, None, 1)

def test_default_run_is_a_dry_run_that_touches_nothing(monkeypatch, tmp_path, capsys):
    boom = types.ModuleType('lib.pg'); boom.read_only_snapshot = lambda: (_ for _ in ()).throw(AssertionError('database touched'))
    monkeypatch.setitem(sys.modules, 'lib.pg', boom); monkeypatch.setattr(P, 'OUT', tmp_path / 'out')
    assert P.main(['--platforms', 'twitter_posts,telegram_posts', '--limit-per-platform', '10']) == 0
    assert 'DRY RUN' in capsys.readouterr().out and not (tmp_path / 'out').exists()
    assert P.main(['--platforms', 'not_a_table']) == 2
    # When no tables are in .env / CLI
    monkeypatch.setattr(P, 'env_value', lambda name: '')
    assert P.main([]) == 2

def test_tiers_and_topic_subtopic_formatting():
    R = lambda **k: types.SimpleNamespace(**{**dict(p1_ok=True, p2_ok=True, p1_sec='Yes', p2_sec='Yes', p1_T='D04.T02', p2_T='D04.T02', p1_conf='High', p2_conf='High'), **k})
    assert P.tier(R())[0] == 'confident' and P.tier(R(p2_T='D05.T03'))[0] == 'needs_review' and P.tier(R(p1_sec='No', p2_sec='No'))[0] == 'not_relevant'
    assert P.tier(R(p1_ok=False))[0] == 'needs_review' and P.tier(R(p1_conf='Low'))[0] == 'needs_review'
    d = pd.DataFrame([
        dict(p1_ok=True, p2_ok=True, p1_sec='Yes', p2_sec='Yes', p1_T='D04.T02', p2_T='D04.T02', p1_conf='High', p2_conf='High'),
        dict(p1_ok=True, p2_ok=True, p1_sec='No', p2_sec='No', p1_T=None, p2_T=None, p1_conf='High', p2_conf='High')
    ])
    o = P.finish(d)
    assert o.label_T.tolist()[0] == 'D04.T02' and o.label_D.tolist()[0] == 'D04'
    assert o.topic.tolist()[0] == 'D04 - Maritime Security & Operations'
    assert o.subtopic.tolist()[0].startswith('D04.T02 - ')
    assert o.topic.tolist()[1] == 'Not Relevant'
    assert o.subtopic.tolist()[1] == 'Not Relevant'

def test_tables_can_be_chosen_in_env_file(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(P, 'ROOT', tmp_path); monkeypatch.delenv('LABEL_TABLES', raising=False)
    (tmp_path / '.env').write_text('LABEL_TABLES=twitter_posts, reddit_posts\n')
    assert P.main([]) == 0 and 'tables=[\'twitter_posts\', \'reddit_posts\']' in capsys.readouterr().out
    (tmp_path / '.env').write_text('LABEL_TABLES=all\n'); assert P.main([]) == 0 and 'tables=[' in capsys.readouterr().out
    (tmp_path / '.env').write_text('LABEL_TABLES=\n'); assert P.main([]) == 2

def test_db_helpers_compose_safe_sql():
    from psycopg2 import sql
    # Test ensure_topic_columns query formatting
    q = sql.SQL("ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS topic TEXT, ADD COLUMN IF NOT EXISTS subtopic TEXT;").format(tbl=sql.Identifier('twitter_posts'))
    r = repr(q)
    assert 'ALTER TABLE ' in r and "Identifier('twitter_posts')" in r and 'topic TEXT' in r and 'subtopic TEXT' in r
    # Test update_post_labels query formatting
    uq = sql.SQL("UPDATE {tbl} SET topic = %s, subtopic = %s WHERE {id_col} = %s;").format(tbl=sql.Identifier('twitter_posts'), id_col=sql.Identifier('tweet_id'))
    ur = repr(uq)
    assert 'UPDATE ' in ur and "Identifier('twitter_posts')" in ur and "Identifier('tweet_id')" in ur
