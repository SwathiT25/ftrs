"""Cryptographic primitives: password hashing, pepper rotation, token hashing."""
from __future__ import annotations

import pytest

from geoint.access import crypto
from geoint.access.errors import ConfigurationError

from .conftest import PEPPER


def secrets_(**extra):
    env = {"ACCESS_PEPPER": PEPPER, **extra}
    return crypto.load_secrets(env)


def test_hash_and_verify_roundtrip():
    s = secrets_()
    h = crypto.hash_password("correct horse battery", s)
    assert h.startswith("v1$") and "correct" not in h
    assert crypto.verify_password("correct horse battery", h, s).ok
    assert not crypto.verify_password("wrong", h, s).ok
    assert not crypto.verify_password("", h, s).ok


def test_hashes_are_salted():
    s = secrets_()
    assert crypto.hash_password("same", s) != crypto.hash_password("same", s)


def test_unicode_normalisation_makes_equivalent_passwords_match():
    s = secrets_()
    h = crypto.hash_password("café-pass-word", s)          # precomposed é
    assert crypto.verify_password("café-pass-word", h, s).ok   # decomposed e + combining accent


def test_missing_or_garbled_hash_never_verifies():
    s = secrets_()
    for bad in (None, "", "garbage", "v1$x$y", "v1$00000000$1$1$1$AA$AA"):
        assert crypto.verify_password("anything", bad, s).ok is False


def test_tampered_cost_parameters_are_refused():
    s = secrets_()
    h = crypto.hash_password("pw", s)
    parts = h.split("$")
    parts[2] = str(2 ** 30)                                       # absurd cost -> DoS attempt
    assert crypto.verify_password("pw", "$".join(parts), s).ok is False


def test_pepper_rotation_old_hashes_still_verify_and_flag_rehash():
    old = secrets_()
    h = crypto.hash_password("rotate me please", old)
    new = crypto.load_secrets({"ACCESS_PEPPER": "n" * 40, "ACCESS_PEPPER_PREVIOUS": PEPPER})
    chk = crypto.verify_password("rotate me please", h, new)
    assert chk.ok and chk.needs_rehash
    h2 = crypto.hash_password("rotate me please", new)
    assert crypto.verify_password("rotate me please", h2, new) == crypto.PasswordCheck(True, False)
    # without the previous pepper the old hash can no longer be verified
    only_new = crypto.load_secrets({"ACCESS_PEPPER": "n" * 40})
    assert crypto.verify_password("rotate me please", h, only_new).ok is False


def test_cost_upgrade_flags_rehash(monkeypatch):
    s = secrets_()
    h = crypto.hash_password("pw-with-old-cost", s)
    monkeypatch.setattr(crypto, "SCRYPT_N", 2 ** 13)
    chk = crypto.verify_password("pw-with-old-cost", h, s)
    assert chk.ok and chk.needs_rehash


def test_secret_loading_validations(tmp_path):
    with pytest.raises(ConfigurationError, match="ACCESS_PEPPER"):
        crypto.load_secrets({})
    with pytest.raises(ConfigurationError, match="at least"):
        crypto.load_secrets({"ACCESS_PEPPER": "short"})
    f = tmp_path / "pepper"
    f.write_text(PEPPER + "\n")
    s = crypto.load_secrets({"ACCESS_PEPPER_FILE": str(f)})       # docker-secret style
    assert s.pepper == PEPPER.encode()
    with pytest.raises(ConfigurationError, match="not readable"):
        crypto.load_secrets({"ACCESS_PEPPER_FILE": str(tmp_path / "missing")})


def test_secrets_repr_never_leaks_key_material():
    text = repr(secrets_())
    assert PEPPER not in text


def test_token_hashing_and_comparison():
    t = crypto.new_token()
    assert len(t) >= 43 and crypto.new_token() != t
    assert crypto.hash_token(t) == crypto.hash_token(t) and crypto.hash_token(t) != crypto.hash_token(t + "x")
    assert crypto.ct_equal("abc", "abc") and not crypto.ct_equal("abc", "abd")
