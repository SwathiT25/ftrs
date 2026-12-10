"""Offline tests for the login/RBAC layer.

No Postgres, no network, no LLM - the same constraint as the rest of
``tests/``. ``auth.security`` is importable in isolation precisely because it
depends on nothing but stdlib, PyJWT and ``app.config``.

Covers:
- PBKDF2 hashing round-trip, stored format, and malformed-input tolerance
- Password strength bounds
- Access-token round-trip, expiry, tampering, and algorithm confusion
- unified_api dispatch ownership of the new /api/auth and /api/users prefixes
"""

import importlib
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import jwt
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))


TEST_SECRET = "t" * 48


def read_source(filename):
    base = os.path.join(os.path.dirname(__file__), '..', '..', filename)
    with open(base, 'r') as f:
        return f.read()


def _reload_security(monkeypatch, secret=TEST_SECRET):
    """Reimport app.config + auth.security under a known AUTH_JWT_SECRET.

    Both modules capture env at import time - app.config's dataclass field
    defaults are evaluated once at class-definition time - so setting the env
    var without dropping them from sys.modules would read a stale value.
    """
    # Set even when blank rather than deleting: app.config calls load_dotenv()
    # on reload, which would repopulate a deleted key from backend/.env.
    monkeypatch.setenv("AUTH_JWT_SECRET", secret)
    for mod in ('auth.security', 'app.config'):
        sys.modules.pop(mod, None)
    import app.config
    importlib.reload(app.config)
    import auth.security
    return importlib.reload(auth.security)


# ----------------------------------------------------------------------- #
# Password hashing
# ----------------------------------------------------------------------- #


class TestPasswordHashing:
    @pytest.fixture(autouse=True)
    def _module(self):
        from auth import security
        self.security = security

    def test_round_trip(self):
        stored = self.security.hash_password("correct horse battery")
        assert self.security.verify_password("correct horse battery", stored) is True

    def test_wrong_password_rejected(self):
        stored = self.security.hash_password("correct horse battery")
        assert self.security.verify_password("wrong horse battery", stored) is False

    def test_stored_format(self):
        stored = self.security.hash_password("a-good-password")
        parts = stored.split("$")
        assert len(parts) == 4
        assert parts[0] == "pbkdf2_sha256"
        assert int(parts[1]) == self.security.PBKDF2_ITERATIONS
        assert len(parts[2]) == self.security.PBKDF2_SALT_BYTES * 2
        assert len(parts[3]) == self.security.PBKDF2_DKLEN * 2
        int(parts[2], 16)  # hex
        int(parts[3], 16)

    def test_salt_makes_hashes_unique(self):
        first = self.security.hash_password("same-password-twice")
        second = self.security.hash_password("same-password-twice")
        assert first != second
        assert self.security.verify_password("same-password-twice", first)
        assert self.security.verify_password("same-password-twice", second)

    def test_hash_never_contains_plaintext(self):
        stored = self.security.hash_password("supersecretvalue")
        assert "supersecretvalue" not in stored

    @pytest.mark.parametrize(
        "stored",
        [
            "",
            None,
            "garbage",
            "a$b$c",
            "a$b$c$d$e",
            "pbkdf2_sha256$notanint$aa$bb",
            "pbkdf2_sha256$200000$zzzz$bb",
            "pbkdf2_sha256$0$aa$bb",
            "scrypt$200000$aa$bb",
            "$$$",
        ],
    )
    def test_malformed_stored_hash_returns_false(self, stored):
        """A corrupt row reads as 'wrong password', never as an exception."""
        assert self.security.verify_password("anything", stored) is False

    def test_non_string_password_returns_false(self):
        stored = self.security.hash_password("a-good-password")
        assert self.security.verify_password(None, stored) is False

    def test_dummy_hash_is_well_formed_and_never_matches(self):
        """Login verifies against it on an unknown username."""
        assert self.security.DUMMY_HASH.count("$") == 3
        assert self.security.verify_password("", self.security.DUMMY_HASH) is False
        assert self.security.verify_password("admin", self.security.DUMMY_HASH) is False

    @pytest.mark.parametrize("bad", ["", "   ", "short12", "x" * 129])
    def test_validate_password_strength_rejects(self, bad):
        with pytest.raises(ValueError):
            self.security.validate_password_strength(bad)

    def test_validate_password_strength_accepts(self):
        self.security.validate_password_strength("a-reasonable-password")


# ----------------------------------------------------------------------- #
# Access tokens
# ----------------------------------------------------------------------- #


class TestAccessToken:
    def test_round_trip(self, monkeypatch):
        security = _reload_security(monkeypatch)
        token, expires_in = security.create_access_token(
            user_id=7, username="alice", role="admin"
        )
        claims = security.decode_access_token(token)
        assert claims["sub"] == "7"
        assert claims["username"] == "alice"
        assert claims["role"] == "admin"
        assert claims["typ"] == "access"
        assert expires_in == 28800

    def test_token_carries_a_jti(self, monkeypatch):
        """auth/session_store.py keys login_sessions rows off this claim."""
        security = _reload_security(monkeypatch)
        token, _ = security.create_access_token(user_id=1, username="a", role="user")
        claims = security.decode_access_token(token)
        assert isinstance(claims["jti"], str)
        assert len(claims["jti"]) == 32  # secrets.token_hex(16)

    def test_jti_is_unique_per_token(self, monkeypatch):
        security = _reload_security(monkeypatch)
        token_a, _ = security.create_access_token(user_id=1, username="a", role="user")
        token_b, _ = security.create_access_token(user_id=1, username="a", role="user")
        assert security.decode_access_token(token_a)["jti"] != security.decode_access_token(token_b)["jti"]

    def test_token_without_jti_still_decodes(self, monkeypatch):
        """Backward compat: a token minted before this claim existed must
        keep working, invisible to session tracking but not rejected."""
        security = _reload_security(monkeypatch)
        token = jwt.encode(
            {
                "sub": "1",
                "username": "a",
                "role": "user",
                "typ": "access",
                "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            },
            TEST_SECRET,
            algorithm="HS256",
        )
        claims = security.decode_access_token(token)
        assert "jti" not in claims

    def test_ttl_is_configurable(self, monkeypatch):
        monkeypatch.setenv("AUTH_TOKEN_TTL_SECONDS", "600")
        security = _reload_security(monkeypatch)
        _, expires_in = security.create_access_token(
            user_id=1, username="a", role="user"
        )
        assert expires_in == 600

    def test_unknown_role_rejected_at_mint(self, monkeypatch):
        security = _reload_security(monkeypatch)
        with pytest.raises(ValueError):
            security.create_access_token(user_id=1, username="a", role="superuser")

    def test_wrong_secret_rejected(self, monkeypatch):
        security = _reload_security(monkeypatch)
        token, _ = security.create_access_token(
            user_id=1, username="a", role="user"
        )
        security = _reload_security(monkeypatch, secret="d" * 48)
        with pytest.raises(security.TokenError):
            security.decode_access_token(token)

    def test_tampered_payload_rejected(self, monkeypatch):
        security = _reload_security(monkeypatch)
        token, _ = security.create_access_token(
            user_id=1, username="a", role="user"
        )
        header, payload, signature = token.split(".")
        tampered = f"{header}.{payload[:-4]}AAAA.{signature}"
        with pytest.raises(security.TokenError):
            security.decode_access_token(tampered)

    def test_expired_token_raises_token_expired(self, monkeypatch):
        security = _reload_security(monkeypatch)
        past = datetime.now(timezone.utc) - timedelta(minutes=5)
        token = jwt.encode(
            {
                "sub": "1",
                "username": "a",
                "role": "user",
                "typ": "access",
                "iat": past - timedelta(minutes=1),
                "exp": past,
            },
            TEST_SECRET,
            algorithm="HS256",
        )
        with pytest.raises(security.TokenExpired):
            security.decode_access_token(token)

    def test_unsigned_alg_none_token_rejected(self, monkeypatch):
        """The classic bypass: strip the signature, claim alg:none."""
        security = _reload_security(monkeypatch)
        token = jwt.encode(
            {
                "sub": "1",
                "username": "a",
                "role": "admin",
                "typ": "access",
                "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            },
            key="",
            algorithm="none",
        )
        with pytest.raises(security.TokenError):
            security.decode_access_token(token)

    @pytest.mark.parametrize(
        "claims",
        [
            pytest.param(
                {"sub": "1", "role": "user", "typ": "access"}, id="no-exp"
            ),
            pytest.param(
                {"sub": "1", "role": "user", "typ": "refresh", "exp": True},
                id="wrong-type",
            ),
            pytest.param(
                {"sub": "1", "role": "superuser", "typ": "access", "exp": True},
                id="unknown-role",
            ),
            pytest.param({"role": "user", "typ": "access", "exp": True}, id="no-sub"),
            pytest.param(
                {"sub": "abc", "role": "user", "typ": "access", "exp": True},
                id="non-numeric-sub",
            ),
        ],
    )
    def test_bad_claims_rejected(self, monkeypatch, claims):
        security = _reload_security(monkeypatch)
        payload = dict(claims)
        # exp=True is a marker for "give it a valid future exp"; its absence
        # is the point of the no-exp case, so never fill it in by default.
        if payload.get("exp") is True:
            payload["exp"] = datetime.now(timezone.utc) + timedelta(hours=1)
        token = jwt.encode(payload, TEST_SECRET, algorithm="HS256")
        with pytest.raises(security.TokenError):
            security.decode_access_token(token)

    @pytest.mark.parametrize("secret", ["", "   ", "short", "changeme", "<AUTH_JWT_SECRET>"])
    def test_missing_or_placeholder_secret_raises_config_error(self, monkeypatch, secret):
        security = _reload_security(monkeypatch, secret=secret)
        from app.config import ConfigError
        with pytest.raises(ConfigError):
            security.create_access_token(user_id=1, username="a", role="user")

    def test_empty_token_rejected(self, monkeypatch):
        security = _reload_security(monkeypatch)
        with pytest.raises(security.TokenError):
            security.decode_access_token("")


# ----------------------------------------------------------------------- #
# Active-window config (live-user-tracking dashboard)
# ----------------------------------------------------------------------- #


def _reload_config(monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    sys.modules.pop("app.config", None)
    import app.config
    return importlib.reload(app.config)


class TestActiveWindowConfig:
    def test_default_is_120_seconds(self, monkeypatch):
        monkeypatch.delenv("AUTH_ACTIVE_WINDOW_SECONDS", raising=False)
        config = _reload_config(monkeypatch)
        assert config.AUTH.active_window_seconds == 120

    def test_configurable_via_env(self, monkeypatch):
        config = _reload_config(monkeypatch, AUTH_ACTIVE_WINDOW_SECONDS="45")
        assert config.AUTH.active_window_seconds == 45

    def test_non_integer_raises_config_error(self, monkeypatch):
        # Not `from app.config import ConfigError; pytest.raises(ConfigError)`:
        # the reload below re-executes app.config's module body, so it defines
        # a NEW ConfigError class object distinct from one imported beforehand
        # -- an old reference would never match the newly-raised instance.
        # RuntimeError is ConfigError's stable superclass across reloads.
        with pytest.raises(RuntimeError, match="must be an integer"):
            _reload_config(monkeypatch, AUTH_ACTIVE_WINDOW_SECONDS="soon")


# ----------------------------------------------------------------------- #
# unified_api dispatch ownership
# ----------------------------------------------------------------------- #


class TestUnifiedApiDispatch:
    """Static source assertions.

    Importing unified_api would pull in news_backend.main -> the whole RAG
    pipeline -> the yukta bootstrap, none of which is offline-safe. The
    prefix tuples are the entire contract, so reading them as text is enough.
    """

    @pytest.fixture(autouse=True)
    def _load(self):
        self.code = read_source('backend/unified_api.py')

    def _block(self, name):
        """The literal body of a prefix tuple / frozenset declaration."""
        after = self.code.split(f"{name} = ")[1]
        opener = "frozenset(" if after.startswith("frozenset(") else "("
        return after.split(opener, 1)[1].split(")")[0]

    def test_auth_prefix_owned_by_news(self):
        assert '"/api/auth"' in self._block("_NEWS_PREFIXES")

    def test_users_prefix_owned_by_news(self):
        assert '"/api/users"' in self._block("_NEWS_PREFIXES")

    def test_new_prefixes_not_claimed_by_social(self):
        """An unlisted path defaults to the social app, so this must not drift."""
        social = self._block("_SOCIAL_PREFIXES")
        assert '"/api/auth"' not in social
        assert '"/api/users"' not in social
        assert '"/api/auth"' not in self._block("_SOCIAL_EXACT")

    def test_boundary_rule_semantics(self):
        """Re-states the invariant _starts_with_boundary encodes."""
        def starts_with_boundary(path, prefix):
            return path == prefix or path.startswith(prefix + "/")

        assert starts_with_boundary("/api/users", "/api/users")
        assert starts_with_boundary("/api/users/12", "/api/users")
        assert not starts_with_boundary("/api/username", "/api/users")
        assert not starts_with_boundary("/api/authority", "/api/auth")
