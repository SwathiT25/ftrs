import math
from datetime import timezone

from tmc.events.aggregate import vote
from tmc.mapping.link import gdelt_ts


def test_gdelt_timestamps_are_utc_and_strict():
    t = gdelt_ts("20261009110000")
    assert (t.year, t.month, t.day, t.hour, t.tzinfo) == (2026, 10, 9, 11, timezone.utc)
    assert gdelt_ts("") is None and gdelt_ts(None) is None and gdelt_ts("2026-10-09") is None and gdelt_ts("20261309110000") is None


def test_vote_is_confidence_weighted_over_in_scope_only():
    r = vote([("D01.T02.C01", 0.9, True), ("D02.T04.C01", 0.6, True), ("D02.T04.C01", 0.5, True), ("D00.T01.C02", 0.99, False)])
    assert r["category_id"] == "D02.T04.C01" and r["topic_id"] == "D02.T04" and r["domain_id"] == "D02"   # 1.1 beats 0.9
    assert r["n_articles"] == 4 and r["n_in_scope"] == 3
    assert abs(r["agreement_share"] - 1.1 / 2.0) < 1e-12
    p = [0.9 / 2.0, 1.1 / 2.0]
    assert abs(r["label_entropy"] - (-sum(x * math.log(x) for x in p))) < 1e-12


def test_vote_ties_and_empty_events():
    assert vote([("D00.T01.C01", 0.8, False)]) is None                         # no in-scope article -> no label
    r = vote([("D05.T01.C02", 0.5, True), ("D03.T01.C01", 0.5, True)])
    assert r["category_id"] == "D03.T01.C01"                                     # equal weight and count -> smaller id
    r = vote([("D05.T01.C02", 0.5, True), ("D03.T01.C01", 0.25, True), ("D03.T01.C01", 0.25, True)])
    assert r["category_id"] == "D03.T01.C01"                                     # equal weight -> more articles
    one = vote([("D09.T05.C03", 0.7, True)])
    assert one["agreement_share"] == 1.0 and one["label_entropy"] == 0.0
