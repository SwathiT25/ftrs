"""Password strength checks beyond length: common-password blocklist and cheap heuristics."""
from __future__ import annotations

import re
from typing import Iterable

# Frequently used passwords/stems (lower-case). Matching is done on the normalised password and on its
# stem with digits/symbols stripped, so "Password2024!!" is rejected as well as "password".
_COMMON = {
    "password", "passw0rd", "p@ssword", "p@ssw0rd", "letmein", "welcome", "admin", "administrator", "root", "login",
    "qwerty", "qwertyuiop", "asdfgh", "asdfghjkl", "zxcvbn", "zxcvbnm", "1q2w3e", "1q2w3e4r", "1qaz2wsx", "qazwsx",
    "iloveyou", "monkey", "dragon", "master", "shadow", "superman", "batman", "football", "baseball", "sunshine",
    "princess", "trustno1", "changeme", "default", "guest", "secret", "access", "freedom", "whatever", "starwars",
    "abc123", "abcd1234", "abcdefgh", "testtest", "welcome1", "summer", "winter", "spring", "autumn", "january",
    "february", "march", "april", "june", "july", "august", "september", "october", "november", "december",
    "india", "delhi", "mumbai", "fortress", "geoint", "satellite", "security", "military", "army", "navy", "airforce",
    "border", "sector", "alert", "watch", "operator", "analyst", "manager", "company", "organization", "internal",
}
_SEQUENCES = ("0123456789", "abcdefghijklmnopqrstuvwxyz", "qwertyuiop", "asdfghjkl", "zxcvbnm", "9876543210")


def _stem(password: str) -> str:
    return re.sub(r"[^a-z]", "", password.lower())


def _is_sequence(p: str) -> bool:
    """True for long ascending/descending runs (abcdefgh, 987654321, 0123456789012) and keyboard-row runs (qwertyu...)."""
    low = p.lower()
    run, direction = 1, 0
    for a, b in zip(low, low[1:]):
        d = ord(b) - ord(a)
        if d in (1, -1) and direction in (0, d):
            run += 1
            direction = d
        else:
            run, direction = (2, d) if d in (1, -1) else (1, 0)
        if run >= 8:
            return True
    return any(seq[i:i + 7] in low or seq[::-1][i:i + 7] in low for seq in _SEQUENCES for i in range(len(seq) - 6))


def _residue(stem: str, words: set[str]) -> tuple[str, int]:
    """Strip every common word (longest first, repeatedly) from the letters-only stem; return (residue, removed)."""
    removed = 0
    ordered = sorted((w for w in words if len(w) >= 5), key=len, reverse=True)
    changed = True
    while changed and stem:
        changed = False
        for w in ordered:
            if w in stem:
                stem = stem.replace(w, "", 1)
                removed += 1
                changed = True
                break
    return stem, removed


def weakness(password: str, *, context: Iterable[str] = (), extra_blocklist: Iterable[str] = ()) -> str | None:
    """Return a human-readable reason the password is too weak, or None if acceptable."""
    low = password.lower()
    if len(set(low)) <= 3:
        return "uses too few distinct characters"
    if _is_sequence(password):
        return "is a simple keyboard or alphabet/number sequence"
    blocked = set(_COMMON) | {x.strip().lower() for x in extra_blocklist if x and x.strip()}
    if low in blocked or _stem(password) in blocked:
        return "is a commonly used password"
    for word in blocked:
        if len(word) >= 6 and low.startswith(word) and len(low) - len(word) <= 6:
            return "is a common word followed by a few characters"
    residue, removed = _residue(_stem(password), blocked)
    if removed >= 1 and len(residue) <= 3:
        return "is made up of common words"
    for ctx in context:
        c = (ctx or "").strip().lower()
        if len(c) >= 4 and c in low:
            return "contains your name or email"
    return None
