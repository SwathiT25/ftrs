"""Offline phone-number analysis (libphonenumber metadata only).

Derived from the standalone phone lookup script. It reports numbering
metadata (validity, country, region, original carrier, line type, timezones).
It does NOT identify who owns a number.
"""
from __future__ import annotations

import phonenumbers
from phonenumbers import (
    PhoneNumberFormat,
    PhoneNumberType,
    carrier,
    geocoder,
    number_type,
    timezone as phone_timezone,
)

TYPE_NAMES = {
    PhoneNumberType.MOBILE: "Mobile",
    PhoneNumberType.FIXED_LINE: "Fixed line",
    PhoneNumberType.FIXED_LINE_OR_MOBILE: "Fixed line or mobile",
    PhoneNumberType.TOLL_FREE: "Toll free",
    PhoneNumberType.PREMIUM_RATE: "Premium rate",
    PhoneNumberType.VOIP: "VoIP",
    PhoneNumberType.PERSONAL_NUMBER: "Personal number",
    PhoneNumberType.PAGER: "Pager",
    PhoneNumberType.UAN: "UAN",
    PhoneNumberType.VOICEMAIL: "Voicemail",
    PhoneNumberType.SHARED_COST: "Shared cost",
    PhoneNumberType.UNKNOWN: "Unknown",
}


def parse_number(raw: str, default_region: str = "IN"):
    """Parse free-form input into a PhoneNumber, or return None.

    Accepts "+91 98765 43210", "0091...", "9876543210" (default region) and
    "919876543210" (country code without '+').
    """
    text = "".join(ch for ch in str(raw or "").strip() if ch.isdigit() or ch == "+")
    if not text:
        return None
    if text.startswith("00"):
        text = "+" + text[2:]

    candidates = []
    if text.startswith("+"):
        candidates.append((text, None))
    else:
        candidates.append((text, default_region))
        candidates.append(("+" + text, None))

    fallback = None
    for value, region in candidates:
        try:
            parsed = phonenumbers.parse(value, region)
        except phonenumbers.NumberParseException:
            continue
        if phonenumbers.is_valid_number(parsed):
            return parsed
        if fallback is None and phonenumbers.is_possible_number(parsed):
            fallback = parsed
    return fallback


def normalize_e164(raw: str, default_region: str = "IN") -> str | None:
    parsed = parse_number(raw, default_region)
    if parsed is None:
        return None
    return phonenumbers.format_number(parsed, PhoneNumberFormat.E164)


def analyze_number(raw: str, default_region: str = "IN") -> dict | None:
    """Return the metadata record for a number, or None if unparseable."""
    parsed = parse_number(raw, default_region)
    if parsed is None:
        return None

    return {
        "e164": phonenumbers.format_number(parsed, PhoneNumberFormat.E164),
        "input_number": str(raw).strip(),
        "country_code": f"+{parsed.country_code}",
        "country_iso": phonenumbers.region_code_for_number(parsed) or "",
        "country_name": geocoder.country_name_for_number(parsed, "en") or "",
        "region_geo": geocoder.description_for_number(parsed, "en") or "",
        "carrier": carrier.name_for_number(parsed, "en") or "Unknown",
        "line_type": TYPE_NAMES.get(number_type(parsed), "Unknown"),
        "valid": phonenumbers.is_valid_number(parsed),
        "possible": phonenumbers.is_possible_number(parsed),
        "timezones": ",".join(phone_timezone.time_zones_for_number(parsed)),
    }
