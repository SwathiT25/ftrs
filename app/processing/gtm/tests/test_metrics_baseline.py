import pytest

from tmc.metrics import baseline


def pred(d, t, c, s, conf=0.9, in_scope=None):
    return dict(domain_id=d, topic_id=t, category_id=c, subtopic_id=s, category_confidence=conf,
                in_scope=(d != "D00") if in_scope is None else in_scope)


def gold(d, t, c, s):
    return dict(domain_id=d, topic_id=t, category_id=c, subtopic_id=s)


def test_prf_known_values():
    m = baseline.prf(["a", "a", "b", "b"], ["a", "b", "b", "b"])
    assert m["accuracy"] == 0.75
    assert m["per_class"]["a"]["f1"] == pytest.approx(2 / 3)
    assert m["per_class"]["b"]["f1"] == pytest.approx(0.8)
    assert m["macro_f1"] == pytest.approx((2 / 3 + 0.8) / 2)


def test_ece_perfect_and_overconfident():
    assert baseline.ece([1.0, 1.0], [1, 1])[0] == pytest.approx(0.0)
    assert baseline.ece([0.9] * 10, [1] * 5 + [0] * 5)[0] == pytest.approx(0.4)


def test_evaluate_levels_scope_and_paths():
    a = ("D01", "D01.T01", "D01.T01.C01", "D01.T01.C01.S01")
    b = ("D01", "D01.T01", "D01.T01.C02", "D01.T01.C02.S01")
    z = ("D00", "D00.T01", "D00.T01.C01", "D00.T01.C01.S01")
    pairs = [dict(pred=pred(*a), gold=gold(*a)),            # exact
             dict(pred=pred(*b), gold=gold(*a)),            # wrong category, right domain
             dict(pred=pred(*z), gold=gold(*z)),            # D00 correctly gated
             dict(pred=pred(*a), gold=gold(*z))]            # D00 leaked in scope
    r = baseline.evaluate(pairs)
    assert r["levels"]["domain"]["accuracy"] == 0.75
    assert r["levels"]["category"]["accuracy"] == 0.5
    assert r["exact_path_accuracy"]["accuracy"] == 0.5
    s = r["scope"]
    assert (s["gold_d00"], s["pred_out_of_scope"], s["d00_precision"], s["d00_recall"]) == (2, 1, 1.0, 0.5)
    assert s["gold_d00_leaked_in_scope"] == 1 and s["gold_in_scope_wrongly_gated_out"] == 0
    assert r["confusions"]["category"][0]["n"] == 1


def test_missing_gold_level_is_not_scored():
    p = pred("D01", "D01.T01", "D01.T01.C01", "D01.T01.C01.S01")
    r = baseline.evaluate([dict(pred=p, gold=gold("D01", None, None, None))])
    assert r["levels"]["domain"]["n"] == 1 and r["levels"]["category"]["n"] == 0
    assert "calibration" not in r
