import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "adsb_backend"))
from registry_cleanup_v2 import merge_rows  # noqa: E402


def row(key, **kw):
    d = {"icao24": key, "registration": None, "manufacturer": None, "model": None, "typecode": None, "serial_number": None,
         "owner": None, "operator": None, "icao_aircraft_type": None, "year_built": None, "registered_until": None,
         "status": None, "country": None, "category": None, "category_source": None, "category_updated_at": None,
         "is_vip": False, "last_seen_date": None, "alternate_hexes": None, "is_user_verified": False, "verified_by": None,
         "verified_at": None, "verification_notes": None, "source": "system"}
    d.update(kw)
    return d


def test_upper_case_row_survives_and_is_filled_from_the_lower_case_import():
    out, loser, survivor = merge_rows(row("AE1234", country="United States", category="Military"),
                                      row("ae1234", registration="N123", model="C-17", typecode="C17", country="Unknown", source="OpenSky"))
    assert (survivor, loser, out["icao24"]) == ("AE1234", "ae1234", "AE1234")
    assert (out["registration"], out["model"], out["typecode"], out["country"]) == ("N123", "C-17", "C17", "United States")
    assert out["category"] == "Military" and out["source"] == "system"


def test_operator_verified_row_wins_even_when_it_is_the_lower_case_one():
    out, loser, survivor = merge_rows(row("ae1234", is_user_verified=True, verified_by="op", country="Qatar"),
                                      row("AE1234", country="China"))
    assert (survivor, loser, out["icao24"], out["country"], out["is_user_verified"], out["verified_by"]) == ("ae1234", "AE1234", "AE1234", "Qatar", True, "op")


def test_category_is_never_borrowed_from_an_unconfirmed_row():
    bare = row("AE1234")
    assert merge_rows(bare, row("ae1234", category="Large (75000 to 300000 lbs)"))[0]["category"] is None
    assert merge_rows(bare, row("ae1234", category="Military", category_source="feed"))[0]["category"] == "Military"
