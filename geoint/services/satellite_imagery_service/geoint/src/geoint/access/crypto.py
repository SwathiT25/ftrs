"""Cryptographic primitives of the Access Engine.

* Passwords: ``scrypt`` over ``HMAC-SHA256(pepper, password)``. The pepper lives outside the database
  (env / secret file), so a stolen database alone cannot be attacked offline. Hashes carry the pepper key id
  so peppers can be rotated without forcing resets: old hashes verify with the previous pepper and are
  transparently upgraded on the next successful login.
* Opaque tokens (sessions, invites, resets, API keys): 256-bit random; only ``SHA-256(token)`` is stored.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

from .errors import ConfigurationError

SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 128 * 1024 * 1024
MIN_PEPPER_LEN = 32


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _kid(material: bytes) -> str:
    return hashlib.sha256(b"geoint-access-kid\x00" + material).hexdigest()[:8]


def _read_secret(env: Mapping[str, str], name: str) -> Optional[str]:
    """``NAME`` or ``NAME_FILE`` (Docker/K8s secret file). File wins. Whitespace-trimmed."""
    file_name = env.get(f"{name}_FILE", "").strip()
    if file_name:
        try:
            return Path(file_name).read_text(encoding="utf-8").strip() or None
        except OSError as exc:
            raise ConfigurationError(f"{name}_FILE={file_name!r} is not readable: {exc.strerror}") from exc
    value = env.get(name, "").strip()
    return value or None


@dataclass(frozen=True)
class Secrets:
    """Deployment secrets. Never persisted, never logged."""

    peppers: Mapping[str, bytes]
    current_pepper_kid: str

    def __repr__(self) -> str:  # never leak key material through logging/tracebacks
        return f"Secrets(peppers={list(self.peppers)})"

    @property
    def pepper(self) -> bytes:
        return self.peppers[self.current_pepper_kid]


def load_secrets(env: Optional[Mapping[str, str]] = None) -> Secrets:
    env = os.environ if env is None else env
    pepper = _read_secret(env, "ACCESS_PEPPER")
    if not pepper:
        raise ConfigurationError("ACCESS_PEPPER (or ACCESS_PEPPER_FILE) is required when access mode is not 'off'")
    if len(pepper) < MIN_PEPPER_LEN:
        raise ConfigurationError(f"ACCESS_PEPPER must be at least {MIN_PEPPER_LEN} characters of high-entropy secret")
    peppers = {}
    material = pepper.encode("utf-8")
    peppers[_kid(material)] = material
    current = _kid(material)
    previous = _read_secret(env, "ACCESS_PEPPER_PREVIOUS")
    if previous:
        if len(previous) < MIN_PEPPER_LEN:
            raise ConfigurationError("ACCESS_PEPPER_PREVIOUS is too short")
        pm = previous.encode("utf-8")
        peppers.setdefault(_kid(pm), pm)

    return Secrets(peppers, current)


# ----------------------------------------------------------------------------------------- passwords
def _normalise_password(password: str) -> bytes:
    return unicodedata.normalize("NFKC", password).encode("utf-8")


def _prehash(pepper: bytes, password: str) -> bytes:
    return hmac.new(pepper, _normalise_password(password), hashlib.sha256).digest()


def hash_password(password: str, secrets_: Secrets, *, n: Optional[int] = None, r: Optional[int] = None, p: Optional[int] = None) -> str:
    n, r, p = n or SCRYPT_N, r or SCRYPT_R, p or SCRYPT_P   # read at call time so cost can be tuned (and tested)
    salt = os.urandom(16)
    digest = hashlib.scrypt(_prehash(secrets_.pepper, password), salt=salt, n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM, dklen=32)
    return f"v1${secrets_.current_pepper_kid}${n}${r}${p}${_b64e(salt)}${_b64e(digest)}"


@dataclass(frozen=True)
class PasswordCheck:
    ok: bool
    needs_rehash: bool = False


_HASH_RE = re.compile(r"^v1\$([0-9a-f]{8})\$(\d+)\$(\d+)\$(\d+)\$([A-Za-z0-9_-]+)\$([A-Za-z0-9_-]+)$")


def verify_password(password: str, stored: Optional[str], secrets_: Secrets) -> PasswordCheck:
    """Constant-time verification. A missing/garbled hash still burns equivalent work."""
    m = _HASH_RE.match(stored or "")
    if not m:
        _burn(secrets_)
        return PasswordCheck(False)
    kid, n, r, p, salt, expected = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4)), m.group(5), m.group(6)
    pepper = secrets_.peppers.get(kid)
    if pepper is None:  # hashed with a pepper we no longer hold
        _burn(secrets_)
        return PasswordCheck(False)
    # Refuse absurd cost parameters from a tampered row (DoS guard).
    if not (2 ** 12 <= n <= 2 ** 20 and 1 <= r <= 16 and 1 <= p <= 4):
        _burn(secrets_)
        return PasswordCheck(False)
    digest = hashlib.scrypt(_prehash(pepper, password), salt=_b64d(salt), n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM, dklen=32)
    ok = hmac.compare_digest(_b64e(digest), expected)
    needs = ok and (kid != secrets_.current_pepper_kid or (n, r, p) != (SCRYPT_N, SCRYPT_R, SCRYPT_P))
    return PasswordCheck(ok, needs)


def _burn(secrets_: Secrets) -> None:
    hashlib.scrypt(_prehash(secrets_.pepper, "dummy"), salt=b"\x00" * 16, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                   maxmem=SCRYPT_MAXMEM, dklen=32)


# ------------------------------------------------------------------------------------------ tokens
def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Tokens are 256-bit random, so an unsalted SHA-256 is sufficient (and independent of pepper rotation)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def ct_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def hash_identifier(identifier: str, secrets_: Secrets) -> str:
    """Keyed hash of an email/IP for the login-attempt table (no raw emails of non-existent accounts stored)."""
    return hmac.new(secrets_.pepper, identifier.strip().lower().encode("utf-8"), hashlib.sha256).hexdigest()[:32]
