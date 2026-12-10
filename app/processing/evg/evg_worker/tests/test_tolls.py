"""Offline checks for tolls.py: when a death figure is a running total."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tolls as T


def test_a_total_death_toll_is_a_total():
    s = "Nine more people died in the 24 hours, taking the total death toll from measles and measles-like symptoms to 1,352, according to DGHS."
    assert T.is_total(1352, [s])
    assert T.is_total(1352.0, ["So far, 1352 have died in the outbreak."])
    assert T.is_total(5258, ["This year’s total of 5,258 deaths follows lower annual totals."])


def test_an_incident_toll_is_not():
    assert not T.is_total(12, ["A blast killed 12 people on Monday."])
    assert not T.is_total(12, ["The death toll from the crash rose to 12."])            # a toll of one incident, no totalling word
    assert not T.is_total(None, ["total deaths 5"])
    assert not T.is_total(0, ["total deaths 0"])


def test_the_figure_must_be_the_one_in_the_sentence():
    assert not T.is_total(1, ["In all, 120 people died."])                                          # 1 is not 120
    assert not T.is_total(1352, ["The total death toll reached 1,352,000 across the region."])    # a longer number
    assert T.is_total(1352, ["The total death toll reached 1,352, officials said."])               # a comma after the figure is fine
