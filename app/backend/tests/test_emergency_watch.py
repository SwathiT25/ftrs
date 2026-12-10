from adsb_backend import emergency_watch as ew


def ac(hex_="abc123", sq="7500", alt=35000, spd=450, **kw):
    return {"hex": hex_, "callsign": "XY1", "squawk": sq, "alt_baro": alt, "alt_geom": alt, "ground_speed": spd, "lat": 10.0, "lon": 20.0, **kw}


def types(ev):
    return [e["type"] for e in ev]


def test_only_7500_civil_opens_an_episode():
    t = ew.Tracker()
    assert t.observe(ac(sq="7700"), "FR24", 0) == []
    assert t.observe(ac(sq=""), "ADSB", 0) == []
    assert t.observe(ac(category="Military"), "ADSB", 0) == []
    assert types(t.observe(ac(), "FR24", 0)) == ["new", "obs"]


def test_confirmed_by_second_sighting_or_second_source():
    t = ew.Tracker()
    assert "confirmed" not in types(t.observe(ac(), "FR24", 0))
    assert "confirmed" in types(t.observe(ac(), "FR24", 15))
    t2 = ew.Tracker()
    t2.observe(ac(), "FR24", 0)
    assert "confirmed" in types(t2.observe(ac(), "ADSBFI", 1))


def test_alert_once_and_abnormality_once():
    t = ew.Tracker()
    t.observe(ac(), "FR24", 0)
    t.observe(ac(), "FR24", 15)
    ev = t.observe(ac(alt=20000, spd=300), "FR24", 30)
    assert types(ev).count("abnormal") == 1
    assert "abnormal" not in types(t.observe(ac(alt=10000, spd=150), "FR24", 45))


def test_ends_on_landing_after_airborne():
    t = ew.Tracker()
    t.observe(ac(), "FR24", 0)
    t.observe(ac(alt=300, spd=20), "FR24", 15)
    ev = t.observe(ac(alt=0, spd=0), "FR24", 30)
    assert [e["reason"] for e in ev if e["type"] == "ended"] == ["landed"]
    assert not t.eps


def test_silence_timeout_and_squawk_change_keeps_following():
    t = ew.Tracker()
    t.observe(ac(), "FR24", 0)
    assert "obs" in types(t.observe(ac(sq=""), "ADSB", 100))      # squawk reset: still followed
    assert t.sweep(100 + 59 * 60) == []
    assert [e["reason"] for e in t.sweep(100 + 60 * 60)] == ["silent"]


def test_fr24_context_codes_recorded():
    t = ew.Tracker()
    t.observe(ac(), "FR24", 0)
    t.observe(ac(sq="7700"), "FR24", 15)
    assert t.eps["abc123"]["context"] == {"7700"}


def test_trail_conversion():
    obs = ew.trail_to_observations([{"lat": 1, "lng": 2, "alt": 3, "spd": 4, "ts": 5, "hd": 6}, {"bad": 1}], lambda t: t)
    assert len(obs) == 1 and obs[0]["lon"] == 2 and obs[0]["source"] == "FR24-trail"
