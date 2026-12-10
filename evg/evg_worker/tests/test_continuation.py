"""Offline checks for continuation.py: which new event continues which older one, and how the links are applied (no database, no files)."""
import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import continuation as C

D = dt.date


def vec(*xs):
    v = np.zeros(8, np.float32)
    v[:len(xs)] = xs
    return v / np.linalg.norm(v)


def row(i, first, last, dom="D01", actors=("ent:a",), country="BD", admin1=None, n=3, doms=None):
    return {"id": i, "first": first, "last": last, "domain": dom, "domains": set(doms or [dom]), "actors": set(actors), "country": country, "admin1": admin1, "n": n}


A = row("EV-A", D(2026, 11, 1), D(2026, 11, 3))


def test_a_close_event_with_a_shared_actor_soon_after_continues():
    n = row("EV-N", D(2026, 11, 5), D(2026, 11, 5))
    sc = C.score_pair(A, n, cos=0.95)
    assert sc is not None and sc >= C.SCORE_MIN


def test_every_gate_is_needed():
    base = dict(first=D(2026, 11, 4), last=D(2026, 11, 4))
    assert C.score_pair(A, row("N", **base), cos=0.80) is None                                          # centroids not close enough
    assert C.score_pair(A, row("N", dom="D03", **base), cos=0.95) is None                               # no shared domain
    assert C.score_pair(A, row("N", actors=("ent:z",), country="IN", **base), cos=0.95) is None         # no shared actor and another country
    assert C.score_pair(A, row("N", first=D(2026, 10, 25), last=D(2026, 10, 25)), cos=0.95) is None     # starts well before A ends: TME's own job
    assert C.score_pair(A, row("N", first=D(2027, 3, 1), last=D(2027, 3, 1)), cos=0.99) is None         # more than 90 days later
    assert C.score_pair(A, row("N", first=D(2026, 11, 2), last=D(2026, 11, 2)), cos=0.95) is not None   # one day of overlap is allowed (2 Nov vs A ending 3 Nov)


def test_same_country_alone_is_enough_but_a_different_state_is_not():
    other = dict(first=D(2026, 11, 4), last=D(2026, 11, 4), actors=("ent:z",))
    a = row("EV-A", D(2026, 11, 1), D(2026, 11, 3), actors=("ent:a",), admin1="Dhaka")
    assert C.score_pair(a, row("N", admin1="Dhaka", **other), cos=0.97) is not None
    assert C.score_pair(a, row("N", admin1=None, **other), cos=0.97) is not None                        # one side has no state: the country decides
    assert C.score_pair(a, row("N", admin1="Sylhet", **other), cos=0.97) is None                        # two different states


def test_country_actors_do_not_count_as_shared_actors():
    assert C.actor_ids(json.dumps([{"id": "country:IN", "count": 2}, {"id": "ent:a", "count": 1}])) == {"ent:a"}
    a = row("EV-A", D(2026, 11, 1), D(2026, 11, 3), actors=C.actor_ids([{"id": "country:IN"}]), country="IN")
    n = row("N", D(2026, 11, 4), D(2026, 11, 4), actors=C.actor_ids([{"id": "country:IN"}]), country="PK")
    assert C.score_pair(a, n, cos=0.97) is None                                                         # "India" in both is not a shared actor, and the places differ


def test_the_score_falls_with_the_gap_and_each_domain_has_its_own_horizon():
    s0 = C.score_pair(A, row("N", first=D(2026, 11, 4), last=D(2026, 11, 4)), cos=0.97)
    s9 = C.score_pair(A, row("N", first=D(2026, 11, 12), last=D(2026, 11, 12)), cos=0.97)
    assert s0 is not None and (s9 is None or s0 > s9)                                                  # a later return scores lower, or no longer qualifies
    eco_a = row("A", D(2026, 11, 1), D(2026, 11, 3), dom="D03")
    sec_a = row("A", D(2026, 11, 1), D(2026, 11, 3), dom="D01")
    far = dict(first=D(2026, 11, 13), last=D(2026, 11, 13))
    se, ss = C.score_pair(eco_a, row("N", dom="D03", **far), 0.97), C.score_pair(sec_a, row("N", dom="D01", **far), 0.97)
    assert se is not None and (ss is None or se > ss)                                                    # an economic story keeps its identity longer than a security one


def test_chains_of_comebacks_become_one_event_and_the_best_older_event_wins():
    seeds = [row("EV-OLD1", D(2026, 10, 1), D(2026, 10, 3), actors=("ent:x",), country="IN"), A]
    sv = [vec(1, 0, 0), vec(0, 1, 0)]
    n1 = row("EV-N1", D(2026, 11, 6), D(2026, 11, 6))
    n2 = row("EV-N2", D(2026, 11, 9), D(2026, 11, 9))
    n3 = row("EV-OTHER", D(2026, 11, 7), D(2026, 11, 7), actors=("ent:q",), country="CN")
    links = C.link_groups(seeds, sv, [n2, n1, n3], [vec(0, 0.98, 0.1), vec(0, 0.97, 0.12), vec(0, 0, 1)])
    by = {L["n_id"]: L["root_id"] for L in links}
    assert by == {"EV-N1": "EV-A", "EV-N2": "EV-A"}                  # both return to A; the unrelated event is left alone
    assert all(0 < L["score"] <= 1 for L in links)
    again = C.link_groups(seeds, sv, [n1, n2, n3], [vec(0, 0.97, 0.12), vec(0, 0.98, 0.1), vec(0, 0, 1)])
    assert {L["n_id"]: L["root_id"] for L in again} == by           # the order the events are given in does not matter


def test_new_events_can_continue_each_other_when_there_is_no_older_event():
    n1 = row("EV-N1", D(2026, 11, 2), D(2026, 11, 2))
    n2 = row("EV-N2", D(2026, 11, 6), D(2026, 11, 6))
    links = C.link_groups([], [], [n2, n1], [vec(1, 0.1), vec(1, 0.12)])
    assert links == [{"n_id": "EV-N2", "root_id": "EV-N1", "score": links[0]["score"]}]      # the earlier new event is the root


def rec(i, members, first="2026-11-05", last="2026-11-05", init=(("ent:a", 1),)):
    return {"event_id": i, "member_item_uids": json.dumps(members), "n_items": len(members), "n_unique_sources": len(members), "first_seen": first, "last_seen": last,
            "headline": f"headline {i}", "summary": f"summary {i}", "initiators": json.dumps([{"id": a, "count": c} for a, c in init]), "targets": "[]",
            "locations": json.dumps([{"name": "Dhaka", "country": "BD", "admin1": "", "count": 2}]), "is_event": True, "primary_domain": "D01"}


def test_applying_a_link_to_an_archived_event_renames_the_new_one():
    recs, vs = [rec("EV-N", ["u1", "u2"]), rec("EV-X", ["u3"])], [vec(1, 0), vec(0, 1)]
    out, ov, idmap, applied = C.apply_links(recs, vs, [{"n_id": "EV-N", "root_id": "EV-A", "score": 0.7}], archived_ids={"EV-A"})
    assert [r["event_id"] for r in out] == ["EV-A", "EV-X"] and idmap == {"EV-N": "EV-A"}
    assert applied == [{"n_id": "EV-N", "root_id": "EV-A", "score": 0.7, "kind": "archived"}]
    assert out[0]["member_item_uids"] == recs[0]["member_item_uids"] and ov.shape == (2, 8)


def test_applying_a_link_inside_the_window_merges_the_records():
    a = rec("EV-A", ["u1", "u2"], first="2026-11-01", last="2026-11-03", init=(("ent:a", 2), ("ent:b", 1)))
    n = rec("EV-N", ["u3", "u2"], first="2026-11-06", last="2026-11-07", init=(("ent:a", 1), ("ent:c", 4)))
    out, ov, idmap, applied = C.apply_links([a, n, rec("EV-X", ["u9"])], [vec(1, 0), vec(1, 0.1), vec(0, 1)], [{"n_id": "EV-N", "root_id": "EV-A", "score": 0.8}])
    assert [r["event_id"] for r in out] == ["EV-A", "EV-X"] and ov.shape == (2, 8) and applied[0]["kind"] == "window"
    m = out[0]
    assert json.loads(m["member_item_uids"]) == ["u1", "u2", "u3"] and m["n_items"] == 3          # a shared member is kept once
    assert (m["first_seen"], m["last_seen"]) == ("2026-11-01", "2026-11-07")
    assert m["headline"] == "headline EV-A" and m["summary"] == "summary EV-A"                      # the older event's text is kept
    assert [x["id"] for x in json.loads(m["initiators"])] == ["ent:c", "ent:a", "ent:b"] and json.loads(m["initiators"])[1]["count"] == 3
    assert json.loads(m["locations"])[0]["count"] == 4 and abs(float(np.linalg.norm(ov[0])) - 1) < 1e-5


def test_two_new_events_returning_to_one_archived_event_become_one_row():
    recs = [rec("EV-N1", ["u1"]), rec("EV-N2", ["u2", "u3"])]
    out, ov, idmap, applied = C.apply_links(recs, [vec(1, 0), vec(1, 0.1)], [{"n_id": "EV-N1", "root_id": "EV-A", "score": 0.7}, {"n_id": "EV-N2", "root_id": "EV-A", "score": 0.6}],
                                            archived_ids={"EV-A"})
    assert len(out) == 1 and out[0]["event_id"] == "EV-A" and json.loads(out[0]["member_item_uids"]) == ["u1", "u2", "u3"]
    assert [a["kind"] for a in applied] == ["archived", "window"] and idmap == {"EV-N1": "EV-A", "EV-N2": "EV-A"}


def test_a_link_to_an_unknown_event_is_ignored_and_the_storyline_ids_follow():
    recs = [rec("EV-N", ["u1"])]
    out, ov, idmap, applied = C.apply_links(recs, [vec(1, 0)], [{"n_id": "EV-N", "root_id": "EV-GONE", "score": 0.9}])
    assert out[0]["event_id"] == "EV-N" and applied == []
    stories = [{"story_id": "S1", "event_id": "EV-N"}, {"story_id": "S1", "event_id": "EV-A"}, {"story_id": "S2", "event_id": "EV-N"}]
    mapped = C.map_story_event_ids(stories, {"EV-N": "EV-A"})
    assert [(r["story_id"], r["event_id"]) for r in mapped] == [("S1", "EV-A"), ("S2", "EV-A")]          # S1 had both: it keeps one


def test_rows_are_read_from_the_parquet_and_from_the_database():
    r = C.row_from_event({"event_id": "EV-1", "first_seen": "2026-11-05", "last_seen": "2026-11-06", "primary_domain": "D01", "n_items": 4,
                          "domains": json.dumps([{"domain": "D01", "support": 3}, {"domain": "D09", "support": 1}]),
                          "initiators": json.dumps([{"id": "ent:a", "count": 1}]), "targets": json.dumps([{"id": "country:IN", "count": 1}]),
                          "locations": json.dumps([{"name": "Dhaka", "country": "BD", "admin1": "Dhaka", "count": 2}])})
    assert r["first"] == D(2026, 11, 5) and r["domains"] == {"D01", "D09"} and r["actors"] == {"ent:a"} and (r["country"], r["admin1"]) == ("BD", "Dhaka") and r["n"] == 4
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    d = C.row_from_db({"event_id": "EV-2", "first_seen": dt.datetime(2026, 11, 4, 20, 0, tzinfo=dt.timezone.utc), "last_seen": dt.datetime(2026, 11, 5, 1, 0, tzinfo=dt.timezone.utc),
                       "primary_domain": "D02", "country": "IN", "admin1": None, "initiators": [{"id": "ent:q"}], "targets": [], "n": 7})
    assert d["first"] == D(2026, 11, 5) and d["last"] == D(2026, 11, 5) and d["actors"] == {"ent:q"} and d["n"] == 7       # the IST day of a UTC evening
    assert ist is not None


def test_a_story_id_given_to_two_storylines_is_made_unique_and_the_biggest_keeps_it():
    stories = [dict(story_id="ST-1", n_events=3, event_ids='["E1","E2","E3"]'), dict(story_id="ST-1", n_events=2, event_ids='["E8","E9"]'), dict(story_id="ST-2", n_events=1, event_ids='["E5"]')]
    se = [dict(story_id="ST-1", event_id=e) for e in ("E1", "E2", "E3", "E8", "E9")] + [dict(story_id="ST-2", event_id="E5")]
    s2, se2, n = C.dedupe_story_ids(stories, se)
    ids = [r["story_id"] for r in s2]
    assert n == 1 and len(set(ids)) == 3 and ids.count("ST-1") == 1
    new = next(i for i in ids if i not in ("ST-1", "ST-2"))
    assert {x["event_id"] for x in se2 if x["story_id"] == "ST-1"} == {"E1", "E2", "E3"}
    assert {x["event_id"] for x in se2 if x["story_id"] == new} == {"E8", "E9"}
    assert C.dedupe_story_ids(s2, se2)[2] == 0                       # nothing left to rename
    assert C.dedupe_story_ids(stories[:1] + stories[2:], se)[2] == 0
