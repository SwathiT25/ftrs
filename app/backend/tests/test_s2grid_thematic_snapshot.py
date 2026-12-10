"""SQL snapshot of the thematic (current) S2 path.

The taxonomy-v4.1 work adds a second source next to service.py. service.py must stay byte-for-byte what it is today
until the thematic path is removed on purpose (plan Phase 6), because it is the server-side rollback.
(One intended exception, 2026-11-12: the raw GDELT tables are read from shaktidb_news -- raw.gdelt_gkg/gdelt_mentions --
instead of the `gdelt` database's raw.gkg/raw.mentions, so the title lookup is a separate query rather than a join
on filtered_table; golden regenerated for the events_point, events_cell and news entries only.) This test records
every (whitespace-normalised SQL, params) that the read endpoints issue for a fixed request corpus, with the database
monkeypatched to return empty result sets, and compares it with a golden file.

  pytest tests/test_s2grid_thematic_snapshot.py                 # compare
  pytest tests/test_s2grid_thematic_snapshot.py --update-s2-golden   # regenerate (only when the change is intended)
"""

import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from s2grid_backend import service  # noqa: E402

GOLDEN = os.path.join(os.path.dirname(__file__), "fixtures", "s2_thematic_sql_golden.json")
WS = re.compile(r"\s+")

CORPUS = {
    "meta": ("api_meta", {}),
    "meta_goldstein": ("api_meta", {"color_mode": ["goldstein"], "goldstein_red": ["-3"], "goldstein_green": ["3"]}),
    "roots_all": ("api_roots", {"all": ["1"]}),
    "roots_date": ("api_roots", {"date": ["2026-10-08"]}),
    "codes": ("api_codes", {"roots": ["14", "19"], "date": ["2026-10-08"]}),
    "countries_span": ("api_countries", {"span": ["7d"]}),
    "map_world": ("api_map", {"zoom": ["3"], "n": ["80"], "s": ["-60"], "e": ["180"], "w": ["-180"], "all": ["1"]}),
    "map_filtered": ("api_map", {"zoom": ["6"], "n": ["35"], "s": ["20"], "e": ["80"], "w": ["60"], "date": ["2026-10-08"],
                                  "roots": ["14"], "codes": ["141"], "countries": ["IN", "PK"], "agg_mode": ["count"]}),
    "events_point": ("api_events", {"lat": ["28.6"], "lon": ["77.2"], "date": ["2026-10-08"], "limit": ["50"]}),
    "events_cell": ("api_events", {"ctoken": ["3a1b"], "clevel": ["8"], "cn": ["30"], "cs": ["20"], "ce": ["80"], "cw": ["70"], "all": ["1"]}),
    "event": ("api_event", {"gid": ["1327028643"]}),
    "series_30d": ("api_series", {"span": ["1m"], "roots": ["19"]}),
    "series_point": ("api_series", {"span": ["7d"], "lat": ["28.6"], "lon": ["77.2"]}),
    "location": ("api_location", {"lat": ["28.6"], "lon": ["77.2"]}),
    "news": ("api_news", {"gid": ["1327028643"]}),
}


def _normalise(sql):
    return WS.sub(" ", sql).strip()


class _Row(dict):
    """one canned row whose every column reads as 0, so endpoints that index rows[0] get past their first query"""
    def __missing__(self, key):
        return 0


def _record(monkeypatch, rows_for_select=True):
    calls = []

    def fake(kind):
        def _q(sql, params=()):
            calls.append([kind, _normalise(sql), json.loads(json.dumps(list(params) if not isinstance(params, dict) else params, default=str))])
            return [_Row()] if (kind != "write" and rows_for_select) else []
        return _q

    for name, kind in (("q", "gdelt"), ("q_news", "news"), ("write_q", "write")):
        monkeypatch.setattr(service, name, fake(kind))
    monkeypatch.setattr(service, "_cache", {}, raising=False)
    return calls


def _run(fn, params):
    try:
        fn(params)
    except Exception as exc:                                     # an empty DB can make some endpoints raise; that is part of the snapshot
        return f"{type(exc).__name__}"
    return "ok"


def snapshot(monkeypatch):
    out = {}
    for key, (fname, params) in CORPUS.items():
        calls = _record(monkeypatch)
        service._cache.clear() if hasattr(service, "_cache") else None
        outcome = _run(getattr(service, fname), params)
        out[key] = dict(outcome=outcome, calls=list(calls))
    return out


def test_thematic_sql_is_unchanged(monkeypatch, request):
    snap = snapshot(monkeypatch)
    if request.config.getoption("--update-s2-golden"):
        os.makedirs(os.path.dirname(GOLDEN), exist_ok=True)
        json.dump(snap, open(GOLDEN, "w"), indent=1, sort_keys=True)
        pytest.skip("golden regenerated")
    assert os.path.exists(GOLDEN), "run once with --update-s2-golden on the unmodified code"
    golden = json.load(open(GOLDEN))
    assert snap.keys() == golden.keys()
    for key in golden:
        assert snap[key] == golden[key], f"thematic SQL changed for corpus entry {key!r}"


def test_corpus_exercises_the_sql():
    assert len(CORPUS) >= 14
