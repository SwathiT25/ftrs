import pytest

from adsb_backend import tracking_scope as ts

# hexes from the ICAO allocations: USA AE.., Germany 3C.., Pakistan 76.., China 78.., Turkey 4B8..-4BF.., Iran 73.., UK 40.., Brazil E4.., Qatar 06A.., India 80..
US, DE, PK, CN, TR, IR, UK, BR, QA = "ae1234", "3c6543", "760a05", "780de5", "4b9a01", "730123", "400123", "e48a10", "06a249"


def mil(hex_, lat, lon, **kw):
    return {"hex": hex_, "lat": lat, "lon": lon, "aircraft_category": "Military", **kw}


@pytest.mark.parametrize("rec,expect", [
    (mil(US, 31.0, -97.0), False),                    # US military over Texas: not tracked
    (mil(DE, 51.0, 10.0), False),                     # German military over Germany
    (mil(UK, 51.5, -0.5), False),
    (mil(BR, -15.0, -50.0), False),                   # Brazilian over Brazil
    (mil(US, 28.0, 66.0), True),                      # US military over Pakistan: tracked
    (mil(DE, 33.0, 52.0), True),                      # German military over Iran
    (mil(DE, 39.9, 32.8), True),                      # ... over Turkey (Ankara)
    (mil(DE, 41.0, 28.9), True),                      # ... over Istanbul (Turkey's European part is Turkey)
    (mil(PK, 51.0, 10.0), True),                      # Pakistani military over Germany: exception
    (mil(CN, 31.0, -97.0), True),                     # Chinese military over Texas
    (mil(TR, 48.8, 2.3), True),                       # Turkish military over France
    (mil(IR, -15.0, -50.0), True),                    # Iranian military over Brazil
    (mil(QA, 51.0, 10.0), False),                     # Qatar military over Germany: not a listed neighbour
    (mil(US, 25.2, 55.3), True),                      # US military over the UAE (Middle East): tracked
    (mil(US, 62.0, 90.0), True),                      # over Russia (not excluded)
    (mil(US, 0.0, -140.0), True),                     # open Pacific: no country, tracked
    (mil(US, None, None), True),                      # no position
    ({"hex": US, "lat": 31.0, "lon": -97.0, "aircraft_category": "Other"}, False),    # civil aircraft in North America: not tracked either
    ({"hex": US, "lat": 31.0, "lon": -97.0, "aircraft_category": "UAV"}, False),      # UAV
    ({"hex": US, "lat": 31.0, "lon": -97.0, "aircraft_category": "Unknown"}, False),  # unclassified
    ({"hex": DE, "lat": 51.0, "lon": 10.0, "aircraft_category": "Unknown"}, False),   # ... in Europe
    ({"hex": PK, "lat": 51.0, "lon": 10.0, "aircraft_category": "Other"}, False),     # civil aircraft of a neighbour: the exception is for military only
    ({"hex": US, "lat": 28.0, "lon": 66.0, "aircraft_category": "Other"}, True),      # civil aircraft over Pakistan: tracked (outside the excluded regions)
    ({"hex": DE, "lat": 25.2, "lon": 55.3, "aircraft_category": "Unknown"}, True),    # unclassified over the UAE: tracked
])
def test_scope(rec, expect):
    assert ts.should_track(rec) is expect, ts.decide(rec)


def test_neighbour_by_trusted_registration_country():
    rec = mil("abcdef", 51.0, 10.0, reg_country="Pakistan", country_source="registry")
    assert ts.should_track(rec) and "exception" in ts.decide(rec)[1]


def test_predicted_country_alone_is_not_an_exception():
    rec = mil("abcdef", 51.0, 10.0, reg_country="Pakistan", country_source="predicted")     # hex block of abcdef is not Pakistan's
    assert not ts.should_track(rec)


def test_region_lists_use_real_country_names():
    from adsb_backend import area_search as A
    names = set(A._countries())
    for region, cs in ts.EXCLUDED_REGIONS.items():
        missing = [c for c in cs if c not in names and c not in ("Faroe Islands", "Isle of Man", "Jersey", "Guernsey")]
        assert len(missing) <= 4, (region, missing)
    assert all(c in names for c in ts.NEIGHBOUR_COUNTRIES)
    assert "Turkey" not in sum(ts.EXCLUDED_REGIONS.values(), [])
