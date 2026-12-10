"""The adaptive review band must reach TME's four-vote decision whenever it asks all four votes, and settle on two only when both agree."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import review_band_adaptive as R


def test_decide_is_tmes_majority_rule():
    assert R.decide([("D01", "t1"), ("D01", "t2"), ("D02", "t3"), ("D01", "t2")]) == ("D01", "t2", 0.75, 4)
    assert R.decide([("D00", "x"), ("D00", "x"), ("D03", "y"), ("D03", "y")])[0] == "D03"            # a tie goes to the in-scope domain, never to D00
    assert R.decide([("D05", "a"), ("D02", "b")])[0] == "D02"                                          # tie between two in-scope domains: the lower code, as TME
    assert R.decide([]) is None


def test_two_agreeing_votes_settle_the_item_and_anything_else_asks_for_more():
    assert R.settled_after([("D01", "a"), ("D01", "b")], 2) is True
    assert R.settled_after([("D01", "a"), ("D02", "a")], 2) is False        # they differ: the other two votes are asked
    assert R.settled_after([("D01", "a")], 2) is False                      # one vote was invalid: ask the rest
    assert R.settled_after([("D01", "a"), ("D01", "a")], 4) is False        # EVG_REVIEW_MIN_VOTES=4 restores the old behaviour


def test_asking_all_four_votes_gives_the_same_result_as_tme():
    four = [("D02", "t"), ("D02", "t"), ("D01", "u"), ("D02", "t")]
    assert R.decide(four)[0] == "D02" and R.decide(four)[3] == 4
