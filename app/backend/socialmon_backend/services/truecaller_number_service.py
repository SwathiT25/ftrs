import phonenumbers
from phonenumbers import PhoneNumberType, carrier, geocoder, number_type

from socialmon_backend.services.truecaller_config_service import (
    add_number,
    delete_number,
    load_numbers,
    parse_number,
    toggle_number,
    update_number,
)

_TYPES = {
    PhoneNumberType.MOBILE: "Mobile",
    PhoneNumberType.FIXED_LINE: "Fixed line",
    PhoneNumberType.FIXED_LINE_OR_MOBILE: "Fixed line or mobile",
    PhoneNumberType.TOLL_FREE: "Toll free",
    PhoneNumberType.PREMIUM_RATE: "Premium rate",
    PhoneNumberType.VOIP: "VoIP",
}


def _describe(raw: str) -> dict:
    parsed = parse_number(raw)
    if not parsed:
        return {"country": "", "carrier": "", "line_type": "", "valid": False}
    return {
        "country": geocoder.country_name_for_number(parsed, "en") or "",
        "carrier": carrier.name_for_number(parsed, "en") or "Unknown",
        "line_type": _TYPES.get(number_type(parsed), "Unknown"),
        "valid": phonenumbers.is_valid_number(parsed),
    }


def get_numbers():
    # "group" is the field name the other keyword pages use; stored as "category".
    return [
        {
            "id": n["id"],
            "number": n["number"],
            "group": n.get("category", "general"),
            "enabled": n.get("enabled", True),
            **_describe(n["number"]),
        }
        for n in sorted(load_numbers(), key=lambda n: n["number"])
    ]


def create_number(number: str, group: str = "general"):
    return add_number(number, group)


def edit_number(number_id: int, number: str, group: str | None = None):
    return update_number(number_id, number, group)


def remove_number(number_id: int):
    return delete_number(number_id)


def enable_disable_number(number_id: int):
    return toggle_number(number_id)
