"""Phone-number config for Truecaller backed by public.monitor_targets (platform='truecaller', target_type='phone_number').

Numbers are normalized to E.164 and deduplicated on save.
Every mutation returns (ok, reason) so the API can report why an operation failed.
"""

import phonenumbers
from phonenumbers import PhoneNumberFormat

from socialmon_backend.services.monitor_targets_service import (
    entity_add,
    entity_list,
    entity_update,
    item_delete,
    item_toggle,
)

PLATFORM = "truecaller"
TARGET_TYPE = "phone_number"
DEFAULT_REGION = "IN"


def _load_config():
    return {"DEFAULT_REGION": DEFAULT_REGION, "PHONE_NUMBERS": load_numbers()}


def _save_config(_config):
    return None


def parse_number(raw: str, default_region: str = DEFAULT_REGION):
    """Free-form input -> PhoneNumber (or None). Mirrors the scraper's parser."""
    text = "".join(ch for ch in str(raw or "").strip() if ch.isdigit() or ch == "+")
    if not text:
        return None
    if text.startswith("00"):
        text = "+" + text[2:]

    candidates = (
        [(text, None)]
        if text.startswith("+")
        else [(text, default_region), ("+" + text, None)]
    )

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


def normalize_e164(raw: str, region: str = DEFAULT_REGION) -> str | None:
    parsed = parse_number(raw, region)
    return phonenumbers.format_number(parsed, PhoneNumberFormat.E164) if parsed else None


def _region(config) -> str:
    return config.get("DEFAULT_REGION", DEFAULT_REGION) if isinstance(config, dict) else DEFAULT_REGION


def load_numbers():
    return [
        {
            "id": row["id"],
            "number": row["value"],
            "category": (row.get("extra") or {}).get("category") or row.get("group") or "general",
            "enabled": row["enabled"],
        }
        for row in entity_list(PLATFORM, TARGET_TYPE, with_meta=True)
    ]


def add_number(number: str, group: str = "general"):
    e164 = normalize_e164(number, DEFAULT_REGION)
    if not e164:
        return False, "invalid"

    cat = (group or "general").strip().lower() or "general"
    ok = entity_add(
        PLATFORM,
        TARGET_TYPE,
        e164,
        dedupe_on="value",
        group_name=cat,
        extra={"category": cat},
    )
    if not ok:
        return False, "duplicate"
    return True, e164


def update_number(number_id: int, number: str, group: str | None = None):
    e164 = normalize_e164(number, DEFAULT_REGION)
    if not e164:
        return False, "invalid"

    kwargs = {"dedupe_on": "value"}
    if group:
        cat = group.strip().lower()
        kwargs["group_name"] = cat
        kwargs["extra_patch"] = {"category": cat}

    ok = entity_update(PLATFORM, TARGET_TYPE, number_id, e164, **kwargs)
    if not ok:
        return False, "duplicate"
    return True, e164


def delete_number(number_id: int):
    item_delete(PLATFORM, TARGET_TYPE, number_id)
    return True, None


def toggle_number(number_id: int):
    ok = item_toggle(PLATFORM, TARGET_TYPE, number_id)
    return (True, None) if ok else (False, "not_found")
