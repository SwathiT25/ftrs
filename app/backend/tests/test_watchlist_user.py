"""Per-user watchlist: visibility, edit permissions, alert audience, on-task history, recipients (offline)."""
import os
import sys
import time
from datetime import datetime, timezone

import pytest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "adsb_backend"))
sys.path.insert(0, os.path.join(HERE, "..", "adsb_backend", "ingestor"))
import watchlist_access as wa  # noqa: E402
import target_watch as tw  # noqa: E402
from fastapi import HTTPException  # noqa: E402

ADMIN = {"email": "Admin@Gov.in", "role": "admin"}
ALICE = {"email": "alice@gov.in", "role": "user"}
BOB = {"email": "bob@gov.in", "role": "user"}
SHARED = {"visibility": "shared", "owner_email": "admin@gov.in"}
ALICE_ROW = {"visibility": "private", "owner_email": "alice@gov.in"}


# ── visibility / edit ────────────────────────────────────────────────────────────────────────
def test_shared_rows_are_visible_to_everyone_private_only_to_owner_and_admin():
    assert wa.wl_visible(SHARED, ALICE) and wa.wl_visible(SHARED, BOB) and wa.wl_visible(SHARED, None)
    assert wa.wl_visible(ALICE_ROW, ALICE) and wa.wl_visible(ALICE_ROW, ADMIN)
    assert not wa.wl_visible(ALICE_ROW, BOB) and not wa.wl_visible(ALICE_ROW, None)
    assert wa.wl_visible({"visibility": None, "owner_email": None}, BOB)            # rows from before the change are shared


def test_identity_is_case_insensitive_on_email():
    assert wa.wl_visible({"visibility": "private", "owner_email": "ALICE@gov.in"}, ALICE)


def test_only_admin_edits_shared_and_users_edit_only_their_own():
    assert wa.wl_editable(SHARED, ADMIN) and not wa.wl_editable(SHARED, ALICE)
    assert wa.wl_editable(ALICE_ROW, ALICE) and wa.wl_editable(ALICE_ROW, ADMIN) and not wa.wl_editable(ALICE_ROW, BOB)
    assert not wa.wl_editable(ALICE_ROW, None)


def test_private_alerts_are_hidden_from_other_users():
    private = {"audience": "private", "owner": "alice@gov.in"}
    assert wa.alert_visible(private, ALICE) and wa.alert_visible(private, ADMIN)
    assert not wa.alert_visible(private, BOB) and not wa.alert_visible(private, None)
    assert wa.alert_visible({"audience": "shared"}, BOB) and wa.alert_visible(None, BOB) and wa.alert_visible("{}", BOB)
    assert not wa.alert_visible('{"audience": "private", "owner": "alice@gov.in"}', BOB)     # jsonb may arrive as text


def test_hex_and_callsign_are_normalised_and_validated():
    assert wa.wl_clean(" 0x7a385c ", " ka 2700 ") == ("7A385C", "KA2700")
    assert wa.wl_clean("", "kac303") == ("", "KAC303")
    for bad in ("41DFB72B", "12345", "ZZZZZZ"):
        with pytest.raises(HTTPException) as e:
            wa.wl_clean(bad, "")
        assert e.value.status_code == 400


# ── target watch: entries carry ownership; presence is reported every poll ──────────────────
def test_watchlist_entries_keep_owner_and_every_present_aircraft_is_reported():
    by_hex, by_call = tw.build_watchlist_index([("7a385c", "", "vip", 7, "Alice@gov.in", "private"), ("", "kac303", None, 8, "admin@gov.in", "shared")])
    assert by_hex["7A385C"]["owner_email"] == "alice@gov.in" and by_hex["7A385C"]["visibility"] == "private"
    present, state = [], {}
    feed = [({"hex": "7a385c", "callsign": "", "lat": 1.0, "lon": 2.0}, "ADSB"), ({"hex": "706073", "callsign": "KAC303", "lat": 3.0, "lon": 4.0}, "FR24")]
    assert len(tw.scan(feed, [], by_hex, by_call, state, 1000.0, present_out=present)) == 2
    assert len(present) == 2
    present2 = []
    assert tw.scan(feed, [], by_hex, by_call, state, 1015.0, present_out=present2) == []        # no new alert while on task...
    assert len(present2) == 2                                                                   # ...but still reported for the history


# ── ingestor: recipients + sightings ─────────────────────────────────────────────────────────
ing = pytest.importorskip("ingest_shakti")


def test_recipients_follow_who_added_the_flight(monkeypatch):
    monkeypatch.setitem(ing._PLATFORM, "t", time.monotonic())
    monkeypatch.setitem(ing._PLATFORM, "admins", {"a1@gov.in", "a2@gov.in"})
    monkeypatch.setitem(ing._PLATFORM, "users", {"alice@gov.in", "bob@gov.in"})
    assert ing._watch_recipients({"visibility": "shared", "owner_email": "a1@gov.in"}) == ["a1@gov.in", "a2@gov.in", "alice@gov.in", "bob@gov.in"]
    assert ing._watch_recipients({"visibility": "private", "owner_email": "alice@gov.in"}) == ["a1@gov.in", "a2@gov.in", "alice@gov.in"]
    assert "bob@gov.in" not in ing._watch_recipients({"visibility": "private", "owner_email": "alice@gov.in"})


class Cur:
    def __init__(self):
        self.executed, self.rows, self.next_id = [], [], 100

    def execute(self, sql, params=None): self.executed.append((sql, params))
    def fetchall(self): return []


def run_sightings(monkeypatch, polls):
    cur, inserted, updated = Cur(), [], []
    monkeypatch.setattr(ing, "_tw_open", {})
    monkeypatch.setattr(ing, "_tw_open_loaded", False)
    monkeypatch.setattr(ing, "_tw_suggested", {})

    def fake_values(c, sql, vals, **k):
        if "INSERT" in sql:
            inserted.extend(vals)
            return [(200 + i,) for i in range(len(vals))]
        updated.extend(vals)
    monkeypatch.setattr(ing.psycopg2.extras, "execute_values", fake_values)
    clock = {"t": 1000.0}
    monkeypatch.setattr(ing.time, "monotonic", lambda: clock["t"])
    for t, present in polls:
        clock["t"] = t
        ing._record_sightings(cur, present)
    return cur, inserted, updated


def present(hex_="706073", callsign="KAC303", wid=8, entry_hex=""):
    ac = {"hex": hex_, "callsign": callsign, "lat": 10.0, "lon": 20.0, "alt_geom": 30000}
    return {"entry": {"id": wid, "hex": entry_hex, "visibility": "shared"}, "ac": ac, "src": "FR24", "view": tw.view_of(ac)}


def test_sighting_is_opened_extended_and_reopened_after_a_gap(monkeypatch):
    cur, ins, upd = run_sightings(monkeypatch, [(1000.0, [present()]), (1015.0, [present()]), (1030.0, [present()]), (1030.0 + 31 * 60, [present()])])
    assert len(ins) == 2                  # first emission + the new sortie after 31 minutes
    assert len(upd) == 2                  # the two polls in between only extend the first sighting
    assert ins[0][0] == 8 and ins[0][2] == "706073"


def test_hex_of_a_callsign_only_entry_is_learned_once(monkeypatch):
    cur, ins, upd = run_sightings(monkeypatch, [(1000.0, [present()]), (1015.0, [present()])])
    learned = [e for e in cur.executed if "suggested_hex" in e[0]]
    assert len(learned) == 1 and learned[0][1] == ("706073", 8)
    cur2, *_ = run_sightings(monkeypatch, [(1000.0, [present(entry_hex="706073")])])        # hex already known: nothing to learn
    assert not [e for e in cur2.executed if "suggested_hex" in e[0]]


def test_restart_does_not_re_alert_a_target_that_never_left_the_air(monkeypatch):
    class Conn2:
        def __init__(self): self.last = ""; self.inserted_sql = []
        def cursor(self, *a, **k): return self
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, params=None): self.last = sql
        def fetchone(self): return (1,) if "watch_sightings" in self.last else None      # a sighting is still open
        def fetchall(self): return []
        def commit(self): pass
        def rollback(self): pass
    inserted, sent = [], []
    monkeypatch.setattr(ing, "get_conn", lambda: Conn2())
    monkeypatch.setattr(ing, "_tw_last_load", time.monotonic())
    monkeypatch.setattr(ing, "_tw_identity_rules", [])
    by_hex, by_call = tw.build_watchlist_index([("706073", "", None, 8, "admin@gov.in", "shared")])
    monkeypatch.setattr(ing, "_tw_wl_by_hex", by_hex)
    monkeypatch.setattr(ing, "_tw_wl_by_call", by_call)
    monkeypatch.setattr(ing, "_tw_state", {})                                            # a fresh process: no memory
    monkeypatch.setattr(ing.psycopg2.extras, "execute_values", lambda cur, sql, vals, **k: inserted.extend(vals) or [(1,) for _ in vals])
    monkeypatch.setattr(ing.notifications, "dispatch_targeted_alert", lambda *a, **k: sent.append(a))
    ing._run_target_watch([({"hex": "706073", "callsign": "KAC303", "lat": 1.0, "lon": 2.0}, "FR24")])
    assert sent == [] and not [v for v in inserted if len(v) > 6 and v[6] == "watchlist_live_detection"]
