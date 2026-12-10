"""env_aliases.apply(): legacy keys are filled from their primary, never clobbered."""

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import env_aliases  # noqa: E402

LEGACY = sorted(env_aliases.ALIASES)
PRIMARIES = sorted(set(env_aliases.ALIASES.values()))


def test_no_chains_or_self_aliases():
    assert not set(PRIMARIES) & set(LEGACY)
    assert all(k != v for k, v in env_aliases.ALIASES.items())


def test_fills_unset_and_empty_legacy():
    env = {"PG_HOST": "h", "DB_HOST": ""}
    filled = env_aliases.apply(env)
    assert env["DB_HOST"] == "h" and env["TD_DB_HOST"] == "h"
    assert sorted(filled) == ["DB_HOST", "TD_DB_HOST"]


def test_explicit_legacy_wins():
    env = {"PG_HOST": "h", "DB_HOST": "other"}
    env_aliases.apply(env)
    assert env["DB_HOST"] == "other"


def test_empty_or_missing_primary_ignored():
    env = {"PG_HOST": ""}
    assert env_aliases.apply(env) == []
    assert env == {"PG_HOST": ""}


def test_idempotent():
    env = {"LLM_MODEL": "m"}
    first = env_aliases.apply(env)
    snapshot = dict(env)
    assert first and env_aliases.apply(env) == [] and env == snapshot


def test_real_env_round_trip():
    from dotenv import dotenv_values

    path = BACKEND / ".env"
    if not path.is_file():
        pytest.skip("backend/.env not present")
    real = {k: v.strip() for k, v in dotenv_values(path).items() if v and v.strip()}
    # only keys whose legacy and primary both exist and agree are checkable
    legacy = [k for k in LEGACY if k in real]
    env = {k: v for k, v in real.items() if k not in env_aliases.ALIASES}
    env_aliases.apply(env)
    mismatched = [k for k in legacy if env.get(env_aliases.ALIASES[k]) and env.get(k) != real[k]]
    assert not mismatched, f"alias differs from .env for keys: {mismatched}"
    missing = [k for k in legacy if k not in env and env_aliases.ALIASES[k] in env]
    assert not missing, f"not filled: {missing}"
