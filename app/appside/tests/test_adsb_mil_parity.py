from datetime import datetime, timedelta, timezone

import pytest

from enrich import adsb_mil_parity as p


def test_targets_must_be_allowed():
    env = {"APPSIDE_ALLOWED_HOSTS": "app-pg", "PGHOST": "app-pg", "PGDATABASE": "app_flight", "PGUSER": "appside_adsb"}
    p.check(env)
    with pytest.raises(p.Refused, match="not in APPSIDE_ALLOWED_HOSTS"):
        p.check({**env, "PGHOST": "10.10.116.215"})
    with pytest.raises(p.Refused, match="set PGUSER"):
        p.check({k: v for k, v in env.items() if k != "PGUSER"})


def test_the_team_rules_run_unchanged_on_a_replicated_row():
    """A trusted Pakistani military aircraft (ICAO block 760000-767FFF, military type code) moving from Pakistan into
    India: the team's own MIL-002 must fire through the vendored modules exactly as the ingestor would."""
    bf, mil_rules = p.team_modules()
    mil_types = bf.military_typecodes()
    typecode = sorted(mil_types)[0]
    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    reg = {"760123": ("Military", "Pakistan", True, typecode, "user")}   # operator-verified registry row
    track = [(31.55, 74.20), (31.56, 74.30), (31.60, 74.70), (31.62, 74.80), (31.63, 74.85)]   # Lahore -> Amritsar side
    state, raised = None, []
    for i, (lat, lon) in enumerate(track):
        row = ("760123", "PAF01", "", "", "", lat, lon, 20000, 20100, 300, 90, 0, typecode, t0 + timedelta(seconds=15 * i))
        rec = bf.to_record(row, reg, mil_types)
        alerts, _l, st = mil_rules.evaluate(rec, state, lambda code: None)
        state = st or state
        raised += [a["rule_code"] for a in alerts]
    assert "MIL-002" in raised
