"""Single sign-on with SNSF — the sign-in side only.

WHO a person is comes from SNSF (its accounts and passwords stay there; GeoInt never reads SNSF's database and never
holds its credentials). WHAT they may do stays in GeoInt: roles, sectors and approval live in the ``user_roles`` /
``user_region_grants`` / ``snsf_links`` tables, so a change inside SNSF (a role, a rename, a re-seed) can never grant or
remove GeoInt access by itself.

Modes (``GEOINT_SSO_MODE``):
  ``off``          nothing changes (default).
  ``development``  GeoInt's own login screen accepts SNSF usernames/passwords; the password is checked by calling SNSF's
                   login API server-to-server and is never stored or logged here.
  ``production``   (see ``sso_prod``) people are sent to SNSF and come back with a one-time code; GeoInt never sees a password.

A first-time SNSF person is created as *pending* and cannot enter until an administrator approves them; people are
never linked by e-mail address, only by SNSF's numeric account id (or by an administrator's pre-registered username,
bound once, within a time window).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets as pysecrets
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlencode, urlsplit

from . import crypto
from .db import Conn
from .links import DuckLinks, SakthiLinks
from .errors import (AccessError, ConfigurationError, Conflict, InvalidCredentials, NotFound, PermissionDenied, PolicyViolation)
from .models import LoginOutcome, Principal
from .util import iso, new_id, parse_iso, plus

logger = logging.getLogger("geoint.access")

SSO_MODES = ("off", "development", "production")
EMAIL_SUFFIX = "@snsf.sso"          # a GeoInt "email" that cannot collide with a local username and cannot receive mail
BIND_DAYS = 30
MAX_USERNAME = 128
TX_SECONDS = 600                    # how long a person may take at SNSF's sign-in before the attempt is void
CLIENT_ID = "geoint"


class SsoUnavailable(AccessError):
    status, code = 503, "sso_unavailable"


@dataclass(frozen=True)
class SsoSettings:
    mode: str = "off"
    snsf_url: str = ""
    timeout: float = 8.0
    public_url: str = ""            # production: GeoInt's own browser-facing address (where SNSF sends people back)
    client_secret: str = ""         # production: shared with SNSF, never leaves the two backends
    snsf_public_url: str = ""       # production: SNSF's browser-facing address (defaults to snsf_url)
    auto_role: str = ""             # when set, a first-time SNSF person is approved at once with this (non-admin) GeoInt role
    role_map: tuple[tuple[str, str], ...] = ()   # (SNSF username, GeoInt role) the operator has named explicitly, e.g. an administrator
    sync_minutes: int = 10          # how often every SNSF account is brought in / refreshed (0 = only when an administrator asks)
    check_seconds: int = 30         # how often GeoInt asks SNSF which sign-ins have ended (0 = never; production only)
    sat_db_dsn: str = ""            # the Sakthi (news) PostgreSQL database holding satellite_users; empty = keep the link table in DuckDB
    app_url: str = ""               # production: the SNSF page that shows GeoInt; a visit straight to GeoInt is sent there
    trusted: tuple[str, ...] = ()   # production: every SNSF (origin) allowed to sign people in; snsf_url is the first and the default

    @property
    def trust_list(self) -> tuple[str, ...]:
        """Every SNSF origin allowed to sign people in: the main one (snsf_url) first, then the others the operator listed."""
        return tuple(dict.fromkeys(o for o in (_origin_of(self.snsf_url), *self.trusted) if o))

    @property
    def enabled(self) -> bool:
        return self.mode != "off" and bool(self.snsf_url)

    def role_for(self, snsf_username: str) -> str:
        """The role the operator's policy gives this SNSF username: an explicit entry, else the default for newcomers (may be empty)."""
        return dict(self.role_map).get((snsf_username or "").lower(), self.auto_role)

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "SsoSettings":
        env = os.environ if env is None else env
        mode = (env.get("GEOINT_SSO_MODE") or "off").strip().lower()
        if mode not in SSO_MODES:
            raise ValueError(f"GEOINT_SSO_MODE must be one of {SSO_MODES}")
        listed = [clean_origin(x) or clean_origin(_origin_of(x)) for x in re.split(r"[,\s]+", (env.get("GEOINT_SSO_SNSF_URLS") or "").strip()) if x]
        if any(not x for x in listed):
            raise ValueError("GEOINT_SSO_SNSF_URLS must be SNSF addresses (http(s)://host:port) separated by commas or spaces")
        url = (env.get("GEOINT_SSO_SNSF_URL") or "").strip().rstrip("/") or (listed[0] if listed else "")
        if mode != "off" and not url.startswith(("http://", "https://")):
            raise ValueError("GEOINT_SSO_SNSF_URL (or GEOINT_SSO_SNSF_URLS) must be the SNSF address (http(s)://host:port) when SSO is on")
        trusted = tuple(dict.fromkeys([o for o in [_origin_of(url)] + listed if o]))
        try:
            timeout = float(env.get("GEOINT_SSO_TIMEOUT_SECONDS") or 8)
        except ValueError:
            timeout = 8.0
        public = (env.get("GEOINT_SSO_PUBLIC_URL") or "").strip().rstrip("/")
        secret = (env.get("GEOINT_SSO_CLIENT_SECRET") or "").strip()
        browser = (env.get("GEOINT_SSO_SNSF_PUBLIC_URL") or "").strip().rstrip("/") or url
        if public and not public.startswith(("http://", "https://")):
            raise ValueError("GEOINT_SSO_PUBLIC_URL, when set, must be GeoInt's own address (http(s)://host:port)")
        if secret and len(secret) < 32:
            raise ValueError("GEOINT_SSO_CLIENT_SECRET is optional extra hardening (the same value as SNSF's SNSF_SSO_GEOINT_SECRET); if set it needs 32+ characters")
        auto_role = (env["GEOINT_SSO_AUTO_APPROVE_ROLE"] if "GEOINT_SSO_AUTO_APPROVE_ROLE" in env else "watchstander").strip()    # unset = everyone new is a plain User; set to empty = approve by hand
        if auto_role in ("customer_admin", "platform_admin"):
            raise ValueError("GEOINT_SSO_AUTO_APPROVE_ROLE is for everyone new, so it cannot be an administrator role; name administrators in GEOINT_SSO_ROLE_MAP")
        pairs = []
        for item in (env.get("GEOINT_SSO_ROLE_MAP") or "").split(","):
            if not item.strip():
                continue
            name, sep, role = item.partition("=")
            if not sep or not name.strip() or not role.strip():
                raise ValueError("GEOINT_SSO_ROLE_MAP must look like username=role,username=role")
            pairs.append((name.strip().lower(), role.strip()))
        def whole(name: str, default: int, hi: int) -> int:
            try:
                return max(0, min(int(env.get(name) or default), hi))
            except ValueError:
                return default
        return cls(mode, url, max(1.0, min(timeout, 60.0)), public, secret, browser, auto_role, tuple(pairs),
                   whole("GEOINT_SSO_SYNC_MINUTES", 10, 1440), whole("GEOINT_SSO_SESSION_CHECK_SECONDS", 30, 3600),
                   (env.get("GEOINT_SAT_DB_DSN") or "").strip(),
                   (env.get("GEOINT_SSO_SNSF_APP_URL") or "").strip() or (browser + ((env.get("GEOINT_SSO_SNSF_APP_PATH") or "/satellite-imagery").strip() if browser else "")),
                   trusted)


@dataclass(frozen=True)
class SnsfIdentity:
    snsf_user_id: int
    username: str
    email: str
    full_name: str
    role: str
    active: bool
    session_id: str = ""            # the SNSF sign-in (token id) this came from; empty when unknown


class SnsfRequestError(AccessError):
    """SNSF refused a request that GeoInt made on an administrator's behalf; ``message`` is SNSF's own reason."""
    status, code = 502, "snsf_request_failed"

    def __init__(self, http_status: int, message: str):
        super().__init__(message)
        self.http_status = http_status
        self.message = message


class SnsfClient:
    """Calls SNSF's existing APIs. Sign-in calls only read; the one write is creating an SNSF account with an SNSF administrator's own token,
    which SNSF itself checks (GeoInt never touches SNSF's database)."""

    def __init__(self, settings: SsoSettings):
        self.settings = settings

    def verify_password(self, username: str, password: str) -> SnsfIdentity:
        return self._identity(self._post("/api/auth/login", {"username": username, "password": password}))

    def login(self, username: str, password: str) -> tuple[SnsfIdentity, str]:
        """Sign in to SNSF as this person; returns who they are and their SNSF access token (kept in memory for one call, never stored)."""
        data = self._post("/api/auth/login", {"username": username, "password": password})
        return self._identity(data), str((data or {}).get("access_token") or "")

    def create_account(self, token: str, *, username: str, password: str, full_name: str, email: str, role: str = "user") -> int:
        """Create an SNSF account through SNSF's own administrator API; SNSF decides whether the token may do it. Returns the new SNSF account id."""
        body = json.dumps({"username": username, "password": password, "full_name": full_name, "email": email, "role": role}).encode()
        req = urllib.request.Request(f"{self.settings.snsf_url}/api/users", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "geoint-sso/1",
                                              "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=self.settings.timeout) as resp:      # nosec - operator-configured URL
                data = json.loads(resp.read(1_000_000) or b"{}")
        except urllib.error.HTTPError as exc:
            raise SnsfRequestError(exc.code, self._reason(exc)) from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise SsoUnavailable("SNSF could not be reached to create the account") from None
        if not isinstance(data, dict) or not isinstance(data.get("id"), int):
            raise SsoUnavailable("SNSF returned an unexpected answer")
        return int(data["id"])

    @staticmethod
    def _reason(exc: urllib.error.HTTPError) -> str:
        """SNSF's own words for a refusal (its error detail, or its validation messages)."""
        try:
            data = json.loads(exc.read(20_000) or b"{}")
        except (ValueError, OSError):
            return ""
        detail = data.get("detail") if isinstance(data, dict) else None
        if isinstance(detail, dict):
            return str(detail.get("detail") or detail.get("error") or "")[:300]
        if isinstance(detail, list):
            return "; ".join(str(d.get("msg") or "") for d in detail if isinstance(d, dict))[:300]
        return str(detail or "")[:300]

    def redeem(self, code: str, verifier: str, redirect_uri: str) -> SnsfIdentity:
        """Production: exchange the one-time code (server-to-server, with GeoInt's client secret) for the person's identity."""
        data = self._post("/api/auth/sso/redeem", {"client_id": CLIENT_ID, "code": code, "code_verifier": verifier, "redirect_uri": redirect_uri},
                          self._auth())
        ident = self._identity(data)
        sid = str((data.get("session") or {}).get("id") or "") if isinstance(data.get("session"), dict) else ""
        return SnsfIdentity(ident.snsf_user_id, ident.username, ident.email, ident.full_name, ident.role, ident.active, sid)

    def closed_sessions(self, refs: Sequence[tuple[str, int]]) -> set[str]:
        """Which of these SNSF sign-ins (token id, SNSF user id) have ended."""
        data = self._post("/api/auth/sso/sessions/check", {"sessions": [{"jti": j, "user_id": u} for j, u in refs]}, self._auth(), client_call=True)
        return {str(j) for j in (data.get("closed") or [])} if isinstance(data, dict) else set()

    def list_accounts(self) -> list[SnsfIdentity]:
        """Every SNSF account (no credentials)."""
        data = self._post("/api/auth/sso/users", None, self._auth(), client_call=True)
        out = []
        for u in (data.get("users") if isinstance(data, dict) else None) or []:
            if isinstance(u, dict) and isinstance(u.get("id"), int) and str(u.get("username") or "").strip():
                out.append(SnsfIdentity(int(u["id"]), str(u["username"]).strip(), str(u.get("email") or ""), str(u.get("full_name") or ""),
                                        str(u.get("role") or ""), bool(u.get("is_active", True))))
        return out

    def _auth(self) -> dict:
        """The shared secret is optional: sent only when one is configured (and then SNSF requires it)."""
        return {"X-SSO-Client-Secret": self.settings.client_secret} if self.settings.client_secret else {}

    def _post(self, path: str, payload: Optional[dict], extra_headers: Optional[dict] = None, *, client_call: bool = False) -> Any:
        body = None if payload is None else json.dumps(payload).encode()
        req = urllib.request.Request(f"{self.settings.snsf_url}{path}", data=body, method="GET" if payload is None else "POST",
                                     headers={"Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "geoint-sso/1", **(extra_headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=self.settings.timeout) as resp:      # nosec - operator-configured URL
                return json.loads(resp.read(1_000_000) or b"{}")
        except urllib.error.HTTPError as exc:
            if client_call and exc.code in (401, 403, 404):
                raise SsoUnavailable("SNSF did not accept GeoInt's single sign-on settings (secret or address)") from None
            if exc.code in (400, 401, 403, 422):
                raise InvalidCredentials("invalid username or password") from None
            if exc.code == 429:
                raise SsoUnavailable("SNSF is rate-limiting sign-ins; try again shortly") from None
            raise SsoUnavailable("SNSF could not be reached to check your sign-in") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise SsoUnavailable("SNSF could not be reached to check your sign-in") from None

    @staticmethod
    def _identity(data: Any) -> SnsfIdentity:
        user = data.get("user") if isinstance(data, dict) else None
        if not isinstance(user, dict) or not isinstance(user.get("id"), int) or not str(user.get("username") or "").strip():
            raise SsoUnavailable("SNSF returned an unexpected answer")
        return SnsfIdentity(int(user["id"]), str(user["username"]).strip(), str(user.get("email") or "").strip(),
                            str(user.get("full_name") or "").strip(), str(user.get("role") or ""), bool(user.get("is_active", True)))


def _origin_of(url: str) -> str:
    u = urlsplit(url or "")
    return f"{u.scheme}://{u.netloc}" if u.scheme in ("http", "https") and u.netloc else ""


_ORIGIN_OK = re.compile(r"^https?://[A-Za-z0-9.\-_\[\]:]{1,253}$")


def clean_origin(value: str) -> str:
    """A browser origin (scheme://host[:port], lower case) from untrusted input, or "": no path, no credentials, no odd characters."""
    v = (value or "").strip().lower()
    if not v.startswith(("http://", "https://")):
        return ""
    u = urlsplit(v)
    origin = f"{u.scheme}://{u.netloc}".rstrip("/")
    if not _ORIGIN_OK.match(origin):
        return ""
    return origin if u.scheme in ("http", "https") and u.hostname and not u.username else ""


def _split_jti(stored: str) -> tuple[str, str]:
    """snsf_sessions.snsf_jti is the plain sign-in id for the main SNSF, or "<origin>|<id>" for another trusted one."""
    if "|" in stored and stored.split("|", 1)[0].startswith(("http://", "https://")):
        o, j = stored.split("|", 1)
        return o, j
    return "", stored


def sso_email(username: str) -> str:
    return f"{username.strip().lower()}{EMAIL_SUFFIX}"


class SsoMixin:
    """Mixed into ``AccessService``. All state lives in the new ``snsf_links`` table (+ the usual ``users`` row)."""

    sso_settings: SsoSettings = SsoSettings()
    _sso_client: Optional[SnsfClient] = None
    _links: Any = None
    _links_ready: bool = False

    def sso_start(self) -> None:
        try:
            self.sso_settings = SsoSettings.from_env()
        except ValueError as exc:
            raise ConfigurationError(str(exc)) from None
        self._sso_client = None
        self._links = None
        self._links_ready = False
        if self.sso_settings.enabled:
            logger.info("SNSF sign-in is %s (trusted SNSFs: %s); person links in %s", self.sso_settings.mode, ", ".join(self.sso_settings.trust_list) or self.sso_settings.snsf_url,
                        "the Sakthi database (satellite_users)" if self.sso_settings.sat_db_dsn else "GeoInt's DuckDB (snsf_links)")
            if self.sso_settings.mode == "production" or self.sso_settings.client_secret or self.sso_settings.sat_db_dsn:
                self._sso_stop = threading.Event()
                threading.Thread(target=self._sso_loop, name="snsf-sso-sync", daemon=True).start()

    @property
    def links(self):
        """Where the SNSF <-> GeoInt person links live (Sakthi's satellite_users when GEOINT_SAT_DB_DSN is set, else DuckDB)."""
        if self._links is None:
            self._links = SakthiLinks(self.sso_settings.sat_db_dsn) if self.sso_settings.sat_db_dsn else DuckLinks()
        if not self._links_ready:
            try:
                self._links.ensure_ready()
            except ConfigurationError as exc:
                raise SsoUnavailable(str(exc)) from None
            self._links_ready = True
        return self._links

    @links.setter
    def links(self, value) -> None:      # tests inject
        self._links, self._links_ready = value, True

    def _sso_push(self, c: Conn, user_id: str) -> None:
        """Mirror GeoInt's own users row into Sakthi's satellite_users profile columns. Never blocks a sign-in; the next reconcile repeats it."""
        if self.links.name != "sakthi":
            return
        try:
            u = c.one("SELECT * FROM users WHERE user_id = ?", (user_id,))
            if u:
                self.links.push_user(c, u)
        except Exception as exc:        # noqa: BLE001
            logger.warning("could not mirror %s into satellite_users: %s", user_id, exc)

    def _sso_selfcheck(self) -> None:
        """Say in the log, once at start-up, whether SNSF and the satellite_users database can be reached from here, so a wrong address in
        .env (the usual mistake when a product moves to another server) is obvious instead of showing up later as a failed sign-in."""
        s = self.sso_settings
        host = (urlsplit(s.snsf_url).hostname or "").lower()
        if host in ("localhost", "127.0.0.1", "::1"):
            logger.warning("GEOINT_SSO_SNSF_URL points at %s: GeoInt runs in a container, where that is GeoInt itself, not SNSF. "
                           "Use the address of the SNSF server.", host)
        try:
            req = urllib.request.Request(f"{s.snsf_url}/api/auth/me", headers={"User-Agent": "geoint-sso/1"})
            try:
                urllib.request.urlopen(req, timeout=s.timeout)           # nosec - operator-configured URL
            except urllib.error.HTTPError:
                pass                                                      # any HTTP answer (401 expected) means SNSF is reachable
            logger.info("SNSF reachable at %s", s.snsf_url)
        except Exception as exc:     # noqa: BLE001
            logger.warning("SNSF is NOT reachable from GeoInt at %s (%s). Check GEOINT_SSO_SNSF_URL, the network and the firewall.", s.snsf_url, exc)
        if s.sat_db_dsn:
            try:
                self.links                                                # connects and checks the table
                logger.info("satellite_users database reachable")
            except Exception as exc:  # noqa: BLE001
                logger.warning("The satellite_users database is NOT reachable: %s. Check GEOINT_SAT_DB_DSN (host, port, role) and the database's access rules.", exc)

    def _sso_can_list(self) -> bool:
        """Every SNSF account can be listed when the satellite_users database is configured (read from app_users) or a shared secret is."""
        try:
            return bool(self.sso_settings.client_secret) or self.links.name == "sakthi"
        except Exception:        # noqa: BLE001 - database not ready yet
            return False

    def sso_stop(self) -> None:
        ev = getattr(self, "_sso_stop", None)
        if ev is not None:
            ev.set()

    def _sso_loop(self) -> None:
        """Background upkeep: end GeoInt sessions whose SNSF sign-in is over, and keep every SNSF account in step. Never raises."""
        s, stop = self.sso_settings, self._sso_stop
        last_sync = 0.0
        stop.wait(5)
        self._sso_selfcheck()
        while not stop.is_set():
            try:
                if s.mode == "production" and s.check_seconds:
                    self.sso_revalidate()
                if s.sync_minutes and self._sso_can_list() and time.monotonic() - last_sync >= s.sync_minutes * 60:
                    last_sync = time.monotonic()
                    self.sso_sync_users()
            except Exception:       # noqa: BLE001 - upkeep must never take the service down
                logger.exception("SNSF sign-in upkeep failed")
            stop.wait(max(5, s.check_seconds or 60))

    def sso_origin_ok(self, origin: str) -> bool:
        """Is this one of the SNSFs the operator trusts (GEOINT_SSO_SNSF_URL / GEOINT_SSO_SNSF_URLS)?"""
        o = clean_origin(origin) or clean_origin(_origin_of(origin))
        return bool(o) and o in self.sso_settings.trust_list

    def sso_client_for(self, origin: str) -> SnsfClient:
        """The client that talks to this trusted SNSF. The main one is ``sso_client``; each other gets its own (same settings, its own address)."""
        o = clean_origin(origin) or clean_origin(_origin_of(origin))
        if not o or o not in self.sso_settings.trust_list:
            raise PermissionDenied("this SNSF is not trusted by this GeoInt", code="snsf_not_trusted")
        if o in (_origin_of(self.sso_settings.snsf_url), _origin_of(self.sso_settings.snsf_public_url)):
            return self.sso_client
        clients = self.__dict__.setdefault("_origin_clients", {})
        if o not in clients:
            clients[o] = SnsfClient(replace(self.sso_settings, snsf_url=o, snsf_public_url=o))
        return clients[o]

    @property
    def sso_client(self) -> SnsfClient:
        if self._sso_client is None:
            self._sso_client = SnsfClient(self.sso_settings)
        return self._sso_client

    @sso_client.setter
    def sso_client(self, value: SnsfClient) -> None:      # tests inject a fake
        self._sso_client = value

    def password_login_allowed(self) -> bool:
        """SNSF username/password on GeoInt's own login page: development only. In production nobody types a password here."""
        s = self.sso_settings
        return s.enabled and s.mode == "development"

    def sso_info(self) -> dict[str, Any]:
        s = self.sso_settings
        prod = s.enabled and s.mode == "production"
        return {"mode": s.mode if s.enabled else "off", "enabled": s.enabled, "provider": "SNSF",
                "appUrl": s.app_url if prod else "",
                "snsfOrigin": _origin_of(s.snsf_public_url) if prod else "",
                "snsfOrigins": list(s.trust_list) if prod else []}

    # ------------------------------------------------------------------------------------ sign-in (production mode)
    def _sso_sign(self, payload: bytes) -> str:
        return hmac.new(self.secrets.pepper, b"sso-tx|" + payload, hashlib.sha256).hexdigest()

    # ---- sign-in for a GeoInt shown inside another site's page over plain http: the browser keeps no cookie there, so nothing rides in one.
    # The attempt is carried by the ``state`` SNSF hands back (stateless, signed) and bound to a secret that never leaves the framed page's own
    # sessionStorage: the PKCE verifier is derived from that secret, so a code + state seen anywhere else cannot be redeemed.
    def _bound_parts(self, nonce: str, exp: int, origin: str, bind_hash: str) -> tuple[str, str]:
        """(tag over the public part of the state, PKCE verifier derived from the browser's secret)"""
        tag = hmac.new(self.secrets.pepper, f"sso-bound-t|{nonce}|{exp}|{origin}".encode(), hashlib.sha256).hexdigest()[:24]
        verifier = base64.urlsafe_b64encode(hmac.new(self.secrets.pepper, f"sso-bound-v|{nonce}|{exp}|{origin}|{bind_hash}".encode(),
                                                     hashlib.sha256).digest()).rstrip(b"=").decode("ascii")
        return tag, verifier

    def sso_begin_bound(self, redirect_uri: str, snsf: str, bind_hash: str) -> str:
        """Like ``sso_begin`` but with no cookie: returns only the SNSF address. ``bind_hash`` is sha256 (hex) of a secret the page keeps."""
        s = self.sso_settings
        if not s.enabled or s.mode != "production":
            raise NotFound("SNSF sign-in is not enabled")
        main = _origin_of(s.snsf_public_url)
        origin = clean_origin(snsf) or clean_origin(_origin_of(snsf)) if snsf else main
        if not origin or origin not in s.trust_list or not re.fullmatch(r"[0-9a-f]{64}", bind_hash or ""):
            raise PermissionDenied("this SNSF is not trusted by this GeoInt", code="snsf_not_trusted")
        base = s.snsf_public_url if origin == main else origin
        nonce, exp = pysecrets.token_urlsafe(16), int(self._now().timestamp()) + TX_SECONDS
        tag, verifier = self._bound_parts(nonce, exp, origin, bind_hash)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        state = f"b.{nonce}.{exp}.{s.trust_list.index(origin)}.{tag}"
        return f"{base}/sso/authorize?" + urlencode({"client_id": CLIENT_ID, "redirect_uri": redirect_uri, "state": state, "code_challenge": challenge})

    def sso_finish_bound(self, code: str, state: str, bind: str, redirect_uri: str, *, ip: Optional[str] = None,
                         user_agent: Optional[str] = None) -> LoginOutcome:
        """The framed page returns the code + state SNSF gave it, with the secret it kept. Same rules as ``sso_finish`` from here on."""
        try:
            kind, nonce, exp_s, idx_s, tag = state.split(".")
            exp, idx = int(exp_s), int(idx_s)
            trust = self.sso_settings.trust_list
            if (kind != "b" or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", nonce) or exp < int(self._now().timestamp()) or not 0 <= idx < len(trust)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{32,100}", bind or "")):
                raise ValueError
            origin = trust[idx]
            tag_ok, verifier = self._bound_parts(nonce, exp, origin, hashlib.sha256(bind.encode()).hexdigest())
            if not hmac.compare_digest(tag, tag_ok):
                raise ValueError
        except (ValueError, TypeError):
            raise InvalidCredentials("the sign-in attempt expired; start again") from None
        payload = base64.urlsafe_b64encode(json.dumps({"s": state, "v": verifier, "o": origin, "e": int(self._now().timestamp()) + 60}).encode()).decode()
        return self.sso_finish(code, state, f"{payload}.{self._sso_sign(payload.encode())}", redirect_uri, ip=ip, user_agent=user_agent)

    def sso_begin(self, redirect_uri: str, snsf: str = "") -> tuple[str, str]:
        """Start a sign-in at SNSF. ``snsf`` is the origin of the SNSF that is showing GeoInt (must be one of the trusted ones; empty = the main one).
        Returns (SNSF address to send the browser to, value of the signed cookie that remembers this attempt)."""
        s = self.sso_settings
        if not s.enabled or s.mode != "production":
            raise NotFound("SNSF sign-in is not enabled")
        main = _origin_of(s.snsf_public_url)
        origin = clean_origin(snsf) or clean_origin(_origin_of(snsf)) if snsf else main
        if not origin or origin not in s.trust_list:
            raise PermissionDenied("this SNSF is not trusted by this GeoInt", code="snsf_not_trusted")
        base = s.snsf_public_url if origin == main else origin
        state, verifier = pysecrets.token_urlsafe(24), pysecrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        payload = base64.urlsafe_b64encode(json.dumps({"s": state, "v": verifier, "o": origin, "e": int(self._now().timestamp()) + TX_SECONDS}).encode()).decode()
        url = f"{base}/sso/authorize?" + urlencode({"client_id": CLIENT_ID, "redirect_uri": redirect_uri, "state": state, "code_challenge": challenge})
        return url, f"{payload}.{self._sso_sign(payload.encode())}"

    def _sso_open(self, cookie: str) -> dict[str, Any]:
        try:
            payload, sig = (cookie or "").rsplit(".", 1)
            if not hmac.compare_digest(sig, self._sso_sign(payload.encode())):
                raise ValueError
            tx = json.loads(base64.urlsafe_b64decode(payload.encode()))
            if int(tx["e"]) < int(self._now().timestamp()) or not isinstance(tx["s"], str) or not isinstance(tx["v"], str):
                raise ValueError
            return tx
        except (ValueError, KeyError, TypeError):
            raise InvalidCredentials("the sign-in attempt expired; start again") from None

    def sso_finish(self, code: str, state: str, cookie: str, redirect_uri: str, *, ip: Optional[str] = None,
                   user_agent: Optional[str] = None) -> LoginOutcome:
        """SNSF has sent the person back with a one-time code: redeem it (server-to-server) and apply GeoInt's own rules."""
        s = self.sso_settings
        if not s.enabled or s.mode != "production":
            raise NotFound("SNSF sign-in is not enabled")
        ident = crypto.hash_identifier(f"snsf-callback:{ip or '?'}", self.secrets)      # per caller, so one noisy client cannot lock everyone out
        with self.store.read() as c:
            self._check_throttle(c, ident, ip)
        identity: Optional[SnsfIdentity] = None
        reason = ""
        origin = ""
        try:
            tx = self._sso_open(cookie)
            if not code or len(code) > 200 or not state or not crypto.ct_equal(state, tx["s"]):
                reason = "state_mismatch"
            else:
                origin = clean_origin(str(tx.get("o") or "")) or _origin_of(s.snsf_public_url)
                if origin not in s.trust_list:
                    reason = "snsf_not_trusted"
                else:
                    identity = self.sso_client_for(origin).redeem(code, tx["v"], redirect_uri)
                    if not identity.active:
                        identity, reason = None, "inactive"
        except InvalidCredentials:
            reason = reason or "bad_code"
        if identity is None:
            with self.store.tx() as c:
                self._record_attempt(c, ident, ip, False, reason)
                self._audit(c, "auth.sso.login", "user", None, actor="anonymous", outcome="denied", ip=ip, details={"reason": reason, "provider": "snsf"})
                raise InvalidCredentials("the sign-in could not be completed; start again", commit=True)
        # A success is recorded for this caller: a few stale attempts from one address (a shared proxy, an old tab) never lock out
        # the people who sign in fine behind it.
        return self._sso_complete(identity, ident=ident, ip=ip, user_agent=user_agent, snsf_origin=origin)

    def is_sso_user(self, user: Mapping[str, Any]) -> bool:
        return user.get("auth_provider") == "snsf"

    # ------------------------------------------------------------------------------------ sign-in (development mode)
    def sso_login(self, username: str, password: str, *, ip: Optional[str] = None, user_agent: Optional[str] = None) -> LoginOutcome:
        s = self.sso_settings
        if not s.enabled or not self.password_login_allowed():
            raise NotFound("SNSF sign-in is not enabled")
        name = (username or "").strip().lower()
        malformed = (not isinstance(password, str) or not password or len(password) > 1024
                     or not name or len(name) > MAX_USERNAME or any(ch.isspace() for ch in name))
        ident = crypto.hash_identifier(f"snsf:{name}", self.secrets)
        with self.store.read() as c:
            self._check_throttle(c, ident, ip)          # also protects SNSF from being hammered through us
        identity: Optional[SnsfIdentity] = None
        failure = ""
        if malformed:
            failure = "malformed"
        else:
            try:
                identity = self.sso_client.verify_password(name, password)
            except InvalidCredentials:
                failure = "bad_credentials"
        if failure or identity is None:
            with self.store.tx() as c:
                self._record_attempt(c, ident, ip, False, failure)
                self._audit(c, "auth.sso.login", "user", None, actor="anonymous", outcome="denied", ip=ip,
                            details={"reason": failure, "provider": "snsf", "name_hash": ident[:12]})
                raise InvalidCredentials("invalid username or password", commit=True)
        if not identity.active:
            raise InvalidCredentials("invalid username or password")
        return self._sso_complete(identity, ident=ident, ip=ip, user_agent=user_agent)

    def _sso_complete(self, identity: SnsfIdentity, *, ident: Optional[str], ip: Optional[str], user_agent: Optional[str],
                      snsf_origin: str = "") -> LoginOutcome:
        """The SNSF side has authenticated ``identity``; apply GeoInt's own rules (approval, status) and open a session."""
        with self.store.tx() as c:
            if ident:
                self._record_attempt(c, ident, ip, True)
            user, link = self._sso_resolve(c, identity, ip=ip)
            user, link = self._sso_apply_policy(c, user, link, ip=ip)
            if link["approval"] != "approved":
                self._audit(c, "auth.sso.login", "user", user["user_id"], actor=f"user:{user['email']}", outcome="denied", ip=ip,
                            user_id=user["user_id"], details={"reason": f"approval_{link['approval']}", "provider": "snsf"})
                if link["approval"] == "denied":
                    raise PermissionDenied("this account has not been granted access to GeoInt", code="access_denied", commit=True)
                raise PermissionDenied("Your SNSF account is recognised. An administrator must approve your access before you can enter.",
                                       code="pending_approval", commit=True)
            if user["status"] != "active":
                self._audit(c, "auth.sso.login", "user", user["user_id"], actor=f"user:{user['email']}", outcome="denied", ip=ip,
                            user_id=user["user_id"], details={"reason": "status_" + user["status"], "provider": "snsf"})
                raise PermissionDenied("this account is disabled", code="account_disabled", commit=True)
            now = iso(self._now())
            self.links.update(c, user["user_id"], last_login_at=now, last_seen_at=now, updated_at=now)
            restricted = None
            token, csrf, absolute = self._create_session(c, user, ip=ip, user_agent=user_agent, restricted=restricted)
            if identity.session_id:
                other = snsf_origin and snsf_origin != _origin_of(self.sso_settings.snsf_url)
                c.execute("INSERT INTO snsf_sessions (session_hash, snsf_user_id, snsf_jti, created_at) VALUES (?,?,?,?)",
                          (crypto.hash_token(token), identity.snsf_user_id, f"{snsf_origin}|{identity.session_id}" if other else identity.session_id, now))
            c.execute("UPDATE users SET last_login_at=? WHERE user_id=?", (now, user["user_id"]))
            self._sso_push(c, user["user_id"])
            self._audit(c, "auth.sso.login", "user", user["user_id"], actor=f"user:{user['email']}", ip=ip, user_id=user["user_id"],
                        details={"provider": "snsf", "restricted": restricted})
            return LoginOutcome("ok", session_token=token, csrf=csrf, expires_at=absolute, restricted=restricted)  # type: ignore[arg-type]

    def _sso_apply_policy(self, c: Conn, user: dict[str, Any], link: dict[str, Any], *, ip: Optional[str]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Operator policy (GEOINT_SSO_ROLE_MAP / GEOINT_SSO_AUTO_APPROVE_ROLE) decides for people no administrator has decided about:
        a newcomer is approved with the mapped role (else the default one); someone the policy approved earlier gains a role that was
        added to the map later. A decision made by an administrator in GeoInt is never touched, and a declined person is never let in."""
        role = self.sso_settings.role_for(link["snsf_username"])
        if not role or link["approval"] == "denied":
            return user, link
        by_policy = (link["approved_by"] or "").startswith("policy:")
        if link["approval"] == "approved" and not by_policy:
            return user, link
        has_role = bool(c.one("SELECT 1 AS x FROM user_roles WHERE user_id=? AND role_id=?", (user["user_id"], role)))
        if link["approval"] == "approved" and has_role:
            return user, link
        if not c.one("SELECT 1 AS x FROM roles WHERE role_id = ?", (role,)):
            logger.warning("SSO policy role %r does not exist; %s is left as is", role, link["snsf_username"])
            return user, link
        now = iso(self._now())
        self.links.update(c, user["user_id"], approval="approved", approved_by="policy:sso", approved_at=now, updated_at=now)
        c.execute("UPDATE users SET status='active', updated_at=? WHERE user_id=? AND status='invited'", (now, user["user_id"]))
        if not has_role:
            # a role the policy itself gave earlier is replaced, not stacked (a role an administrator gave is never removed)
            c.execute("DELETE FROM user_roles WHERE user_id=? AND granted_by IN ('policy:sso','policy:auto') AND role_id <> ?", (user["user_id"], role))
            c.execute("INSERT INTO user_roles (user_id, role_id, expires_at, granted_by, created_at) VALUES (?,?,NULL,'policy:sso',?)", (user["user_id"], role, now))
        self._bump(c, user["user_id"])
        self._audit(c, "auth.sso.policy", "user", user["user_id"], actor=f"user:{user['email']}", ip=ip, user_id=user["user_id"], details={"role": role})
        self._sso_push(c, user["user_id"])
        return c.one("SELECT * FROM users WHERE user_id = ?", (user["user_id"],)), self.links.get_by_user(c, user["user_id"])

    def _sso_resolve(self, c: Conn, identity: SnsfIdentity, *, ip: Optional[str]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Find (or create as pending) the GeoInt person for this SNSF account. Matches by SNSF account id (or, with the DuckDB link table,
        by a pre-registered username not yet bound) — never by e-mail address."""
        now = iso(self._now())
        link = self.links.get_by_snsf(c, identity.snsf_user_id)
        if link is None:
            pre = self.links.get_unbound(c, identity.username.lower())
            if pre is not None:
                if pre["bind_until"] and parse_iso(pre["bind_until"]) <= self._now():
                    raise PermissionDenied("this pre-registration has expired; ask an administrator to register you again", code="access_denied", commit=True)
                self.links.bind(c, pre["user_id"], identity.snsf_user_id)
                c.execute("UPDATE users SET external_id=?, updated_at=? WHERE user_id=?", (str(identity.snsf_user_id), now, pre["user_id"]))
                self._audit(c, "auth.sso.bind", "user", pre["user_id"], actor=f"user:{identity.username}", ip=ip, user_id=pre["user_id"],
                            details={"snsf_user_id": identity.snsf_user_id})
                link = self.links.get_by_user(c, pre["user_id"])
        if link is None:
            user_id = new_id()
            self._sso_anchor(c, user_id, identity, now, status="invited")
            self.links.insert_pending(c, user_id, identity, self.customer_id, now)
            self._audit(c, "auth.sso.provision", "user", user_id, actor=f"user:{identity.username}", ip=ip, user_id=user_id,
                        details={"snsf_user_id": identity.snsf_user_id, "approval": "pending"})
            link = self.links.get_by_user(c, user_id)
        else:
            self.links.refresh(c, link["user_id"], identity, now)
            link = self.links.get_by_user(c, link["user_id"])
        user = c.one("SELECT * FROM users WHERE user_id = ?", (link["user_id"],))
        if user is None:                  # the link exists (e.g. Sakthi) but GeoInt's own row is gone: rebuild it under the same id
            self._sso_anchor(c, link["user_id"], identity, now, status="active" if link["approval"] == "approved" else "invited")
            user = c.one("SELECT * FROM users WHERE user_id = ?", (link["user_id"],))
        if not user or user["status"] == "deleted":
            raise PermissionDenied("this account is no longer available", code="access_denied", commit=True)
        sat_status = link.get("sat_status")
        if sat_status in ("disabled", "deleted") and user["status"] == "active":          # the more restrictive record wins
            c.execute("UPDATE users SET status='disabled', updated_at=? WHERE user_id=?", (now, user["user_id"]))
            self.revoke_sessions(c, user["user_id"], reason="satellite_users_disabled")
            user = c.one("SELECT * FROM users WHERE user_id = ?", (user["user_id"],))
        return user, link

    def _sso_anchor(self, c: Conn, user_id: str, identity: SnsfIdentity, now: str, *, status: str) -> None:
        """GeoInt's own `users` row for an SNSF person (DuckDB): the key roles, sector grants, sessions and audit are written against."""
        email = sso_email(identity.username)
        if c.one("SELECT 1 AS x FROM users WHERE email = ?", (email,)):          # same username, different SNSF account (e.g. SNSF was re-seeded)
            email = sso_email(f"{identity.username}.{identity.snsf_user_id}")
        c.execute("INSERT INTO users (user_id, customer_id, email, full_name, status, password_hash, must_change_password, auth_provider,"
                  " external_id, attributes_json, grants_version, created_at, updated_at) VALUES (?,?,?,?,?, NULL, 0, 'snsf', ?, ?, 1, ?, ?)",
                  (user_id, self.customer_id, email, identity.full_name or identity.username, status, str(identity.snsf_user_id),
                   json.dumps({"sso": "snsf"}), now, now))

    # ------------------------------------------------------------------------------------ re-confirmation of an SNSF person
    def sso_confirm_password(self, user: Mapping[str, Any], password: str) -> bool:
        """Re-check an SNSF person's password for a sensitive action (turning an automatic scan on, step-up).

        GeoInt asks the person's own SNSF to verify it, server to server, and never stores it. This works in production as well as in
        development: the administrator types it in GeoInt when GeoInt asks, because there is no other place to re-confirm in a framed page.
        Every trusted SNSF is tried (the main one first); the answer counts only when the account is active and is the SNSF account this
        GeoInt person is linked to.
        """
        if not self.sso_settings.enabled or not password:
            return False
        with self.store.read() as c:
            link = self.links.get_by_user(c, user["user_id"])
        if not link:
            return False
        main = _origin_of(self.sso_settings.snsf_url)
        origins = [main, *[o for o in self.sso_settings.trust_list if o != main]]
        for origin in origins:
            try:
                client = self.sso_client if origin == main else self.sso_client_for(origin)
                identity = client.verify_password(link["snsf_username"], password)
            except InvalidCredentials:
                continue
            except Exception:  # noqa: BLE001 - an SNSF that cannot be reached simply does not confirm
                continue
            if identity.active and identity.snsf_user_id == link["snsf_user_id"]:
                return True
        return False

    # ------------------------------------------------------------------------------------ create an SNSF account from GeoInt
    def sso_create_snsf_account(self, actor: Principal, *, admin_password: str, username: str, password: str, full_name: str, email: str,
                                role_ids: Sequence[str] = (), ip: Optional[str] = None) -> dict[str, Any]:
        """Add a person who can sign in through SNSF, from GeoInt's Add user.

        The signed-in administrator confirms with their own SNSF password; GeoInt signs in to SNSF as them (in memory, for this call only),
        asks SNSF to create the account (SNSF checks that they are an SNSF administrator and applies its own password rules), then registers
        the person here with the chosen roles so their first sign-in is already approved. Neither password is stored or logged."""
        if not self.sso_settings.enabled:
            raise PolicyViolation("SNSF sign-in is not set up here")
        name = (username or "").strip().lower()
        if not name or len(name) > MAX_USERNAME or any(ch.isspace() for ch in name):
            raise PolicyViolation("enter a username without spaces", rule="username")
        if not (email or "").strip() or "@" not in email:
            raise PolicyViolation("an e-mail address is needed for the SNSF account", rule="email")
        ident = crypto.hash_identifier(f"snsf-create:{actor.subject}", self.secrets)
        with self.store.tx() as c:
            self._check_throttle(c, ident, None)
            link = self.links.get_by_user(c, actor.subject)
        if not link:
            raise PermissionDenied("only a person who signs in through SNSF can create SNSF accounts; add a GeoInt-only account instead",
                                   code="not_snsf_person")
        main = _origin_of(self.sso_settings.snsf_url)
        token, who = "", None
        for origin in [main, *[o for o in self.sso_settings.trust_list if o != main]]:
            try:
                client = self.sso_client if origin == main else self.sso_client_for(origin)
                who, token = client.login(link["snsf_username"], admin_password or "")
            except InvalidCredentials:
                continue
            except Exception:  # noqa: BLE001 - an SNSF that cannot be reached cannot confirm
                continue
            if who.active and who.snsf_user_id == link["snsf_user_id"] and token:
                break
            who, token = None, ""
        ok = bool(who and token)
        with self.store.tx() as c:
            self._record_attempt(c, ident, ip, ok, "snsf-create")
            self._audit(c, "auth.confirm", "user", actor.subject, actor=actor.actor, outcome="success" if ok else "denied", ip=ip, user_id=actor.subject)
        if not ok:
            raise InvalidCredentials("your SNSF password is not correct", commit=True)
        client = self.sso_client if origin == main else self.sso_client_for(origin)
        try:
            snsf_id = client.create_account(token, username=name, password=password, full_name=(full_name or name).strip()[:200], email=email.strip())
        except SnsfRequestError as exc:
            if exc.http_status == 403:
                raise PermissionDenied("your SNSF account is not an SNSF administrator, so SNSF will not create accounts for you. Ask an SNSF "
                                       "administrator, or add a GeoInt-only account", code="not_snsf_admin") from None
            if exc.http_status == 409:
                # The person already has an SNSF account (made in SNSF, or left from an earlier attempt). Every SNSF account is also a GeoInt
                # person, so give that account its GeoInt access and roles now instead of refusing.
                token = ""
                try:
                    registered = self.sso_preregister(actor, name, role_ids=role_ids, full_name=full_name, ip=ip)
                except Conflict:
                    raise Conflict(f"“{name}” already has an SNSF account and is already in GeoInt: find them in the list and use Edit") from None
                except (PolicyViolation, NotFound):
                    raise Conflict(exc.message or f"an SNSF account named “{name}” already exists, and it could not be added to GeoInt") from None
                return {"snsf_user_id": registered.get("snsf_user_id"), "username": name, "registered": registered, "existing": True}
            raise PolicyViolation(exc.message or "SNSF did not accept these details", rule="snsf") from None
        finally:
            token = ""
        with self.store.tx() as c:
            self._audit(c, "admin.sso.create_account", "user", actor.subject, actor=actor.actor, ip=ip, user_id=actor.subject,
                        details={"snsf_username": name, "snsf_user_id": snsf_id, "roles": list(role_ids)})
        registered = self.sso_preregister(actor, name, role_ids=role_ids, full_name=full_name, ip=ip)
        return {"snsf_user_id": snsf_id, "username": name, "registered": registered}

    def sso_subject(self, user_id: str) -> Optional[int]:
        """The SNSF account id this GeoInt person signs in as (None for local accounts)."""
        with self.store.read() as c:
            v = c.scalar("SELECT external_id FROM users WHERE user_id = ? AND auth_provider = 'snsf'", (user_id,))
        return int(v) if v is not None and str(v).isdigit() else None

    # ------------------------------------------------------------------------------------ keeping GeoInt in step with SNSF
    def sso_revalidate(self) -> int:
        """End every GeoInt session whose SNSF sign-in has ended (signed out of SNSF, expired, or the account was disabled/removed).
        If SNSF cannot be reached nobody is signed out: an outage must not lock everyone out."""
        now = iso(self._now())
        with self.store.read() as c:
            rows = c.query("SELECT ss.session_hash, ss.snsf_jti, ss.snsf_user_id, s.user_id FROM snsf_sessions ss "
                           "LEFT JOIN sessions s ON s.session_hash = ss.session_hash "
                           "WHERE s.session_hash IS NULL OR s.revoked_at IS NOT NULL OR s.expires_at <= ?", (now,))
            live = c.query("SELECT ss.session_hash, ss.snsf_jti, ss.snsf_user_id, s.user_id FROM snsf_sessions ss "
                           "JOIN sessions s ON s.session_hash = ss.session_hash WHERE s.revoked_at IS NULL AND s.expires_at > ? LIMIT 2000", (now,))
        if rows:                                           # sessions already over: forget their link rows
            with self.store.tx() as c:
                for r in rows:
                    c.execute("DELETE FROM snsf_sessions WHERE session_hash = ?", (r["session_hash"],))
        if not live:
            return 0
        groups: dict[str, list[tuple[Any, str]]] = {}
        for r in live:
            o, j = _split_jti(str(r["snsf_jti"]))
            groups.setdefault(o or _origin_of(self.sso_settings.snsf_url), []).append((r, j))
        ended = []
        for origin, items in groups.items():
            try:
                closed = self.sso_client_for(origin).closed_sessions([(j, int(r["snsf_user_id"])) for r, j in items])
            except (SsoUnavailable, AccessError) as exc:            # that SNSF is down (or no longer trusted): nobody on it is signed out
                logger.warning("could not ask SNSF %s which sign-ins have ended: %s", origin, exc)
                continue
            ended += [r for r, j in items if j in closed]
        if not ended:
            return 0
        with self.store.tx() as c:
            for r in ended:
                c.execute("UPDATE sessions SET revoked_at=?, revoked_reason='snsf_signed_out' WHERE session_hash=?", (now, r["session_hash"]))
                c.execute("DELETE FROM snsf_sessions WHERE session_hash = ?", (r["session_hash"],))
                self._audit(c, "auth.sso.session_ended", "session", r["session_hash"][:12], actor="system:sso", user_id=r["user_id"],
                            details={"reason": "snsf_sign_in_ended"})
        for r in ended:
            self._forget(r["session_hash"])
        return len(ended)

    def sso_sync_users(self, *, actor: str = "system:sso") -> dict[str, int]:
        """Bring every SNSF account into GeoInt (so all of them are listed and get their policy role), refresh names, and follow SNSF:
        an account that was disabled or removed there is disabled here (and signed out); one that is re-enabled there is re-enabled here
        unless an administrator disabled it in GeoInt. Needs the SNSF client secret."""
        if not self.sso_settings.enabled or not (self.sso_settings.client_secret or self.links.name == "sakthi"):
            raise NotFound("SNSF single sign-on is not set up for listing accounts")
        direct = self.links.accounts()                    # Sakthi: straight from app_users; otherwise ask SNSF's API
        accounts = direct if direct is not None else self.sso_client.list_accounts()
        reconciled = self.sso_reconcile() if self.links.name == "sakthi" else {}
        counts = {"snsf_accounts": len(accounts), "added": 0, "refreshed": 0, "disabled": 0, "re_enabled": 0, "skipped_inactive": 0}
        counts["disabled"] += reconciled.get("restricted", 0)
        seen: set[int] = set()
        counts["errors"] = 0
        for acc in accounts:
            seen.add(acc.snsf_user_id)
            try:
                self._sso_sync_one(acc, counts, actor)
            except AccessError as exc:           # one odd account (e.g. an expired pre-registration) must not stop the rest
                logger.warning("SNSF account %r not synced: %s", acc.username, exc)
                counts["errors"] += 1
        with self.store.tx() as c:                         # accounts that no longer exist in SNSF
            for link in self.links.active_linked(c):
                if int(link["snsf_user_id"]) not in seen:
                    self._sso_follow_disable(c, link, counts)
        logger.info("SNSF accounts synced: %s", counts)
        return counts

    def _sso_sync_one(self, acc: SnsfIdentity, counts: dict[str, int], actor: str) -> None:
        with self.store.tx() as c:
            link = self.links.get_by_snsf(c, acc.snsf_user_id)
            if not acc.active:
                if link is None:
                    counts["skipped_inactive"] += 1
                else:
                    self._sso_follow_disable(c, link, counts)
                return
            was_off = link is not None and not link["snsf_active"]
            user, link2 = self._sso_resolve(c, acc, ip=None)
            counts["added" if link is None else "refreshed"] += 1
            user, link2 = self._sso_apply_policy(c, user, link2, ip=None)
            if was_off and user["status"] == "disabled" and link2["approval"] == "approved":
                c.execute("UPDATE users SET status='active', updated_at=? WHERE user_id=?", (iso(self._now()), user["user_id"]))
                self._sso_push(c, user["user_id"])
                self._audit(c, "auth.sso.sync_enable", "user", user["user_id"], actor=actor, user_id=user["user_id"], details={"snsf_user_id": acc.snsf_user_id})
                counts["re_enabled"] += 1

    def sso_reconcile(self) -> dict[str, int]:
        """Keep GeoInt's DuckDB rows and Sakthi's satellite_users aligned: (1) copy anyone only known to the DuckDB link table into Sakthi (this is
        also how the first run moves the existing people over), (2) mirror every SNSF person's profile columns, (3) where Sakthi says a person is
        disabled/denied, make GeoInt's row follow (the more restrictive record wins). Sakthi-backed link store only."""
        out = {"copied": 0, "mirrored": 0, "restricted": 0, "unmatched": 0}
        links = self.links
        if links.name != "sakthi":
            return out
        with self.store.read() as c:
            old = c.query("SELECT l.*, u.status AS u_status FROM snsf_links l JOIN users u ON u.user_id = l.user_id")
            users = {r["user_id"]: r for r in c.query("SELECT * FROM users WHERE auth_provider = 'snsf'")}
        for l in old:
            if links.has_user(l["user_id"]):
                continue
            sid, active = l["snsf_user_id"], bool(l["snsf_active"])
            if sid is None:                                  # a pre-registration that was never used: link it if the SNSF account exists
                acc = links.account_by_username(l["snsf_username"])
                if acc is None:
                    out["unmatched"] += 1
                    continue
                sid, active = acc.snsf_user_id, acc.active
            try:
                if links.import_row(l, users[l["user_id"]], sid, active):
                    out["copied"] += 1
            except AccessError as exc:
                logger.warning("could not copy %s into satellite_users: %s", l.get("snsf_username"), exc)
                out["unmatched"] += 1
        now = iso(self._now())
        with self.store.read() as c:                       # people whose SNSF account is gone (their Sakthi row went with it): switch them off
            known = {r["user_id"] for r in links.listing(None, "", "")}
            orphans = [u for u in c.query("SELECT user_id, email FROM users WHERE auth_provider = 'snsf' AND status = 'active'") if u["user_id"] not in known]
        for u in orphans:
            with self.store.tx() as c:
                c.execute("UPDATE users SET status='disabled', updated_at=? WHERE user_id=?", (now, u["user_id"]))
                self.revoke_sessions(c, u["user_id"], reason="snsf_account_removed")
                self._audit(c, "auth.sso.sync_disable", "user", u["user_id"], actor="system:sso", user_id=u["user_id"], details={"reason": "account_removed_in_snsf"})
            out["restricted"] += 1
        for row in links.listing(None, "", ""):
            u = users.get(row["user_id"])
            if u is None:
                continue
            if (row["user_status"] in ("disabled", "deleted") or row["approval"] == "denied") and u["status"] == "active":
                with self.store.tx() as c:
                    c.execute("UPDATE users SET status='disabled', updated_at=? WHERE user_id=?", (now, u["user_id"]))
                    self.revoke_sessions(c, u["user_id"], reason="satellite_users_disabled")
                out["restricted"] += 1
                continue
            try:
                links.push_user(None, u)
                out["mirrored"] += 1
            except AccessError:
                pass
        logger.info("satellite_users reconciled: %s", out)
        return out

    def _sso_follow_disable(self, c: Conn, link: dict[str, Any], counts: dict[str, int]) -> None:
        if not link["snsf_active"]:
            return
        now = iso(self._now())
        self.links.update(c, link["user_id"], snsf_active=0, updated_at=now)
        c.execute("UPDATE users SET status='disabled', updated_at=? WHERE user_id=? AND status='active'", (now, link["user_id"]))
        self._sso_push(c, link["user_id"])
        self.revoke_sessions(c, link["user_id"], reason="snsf_account_disabled")
        self._audit(c, "auth.sso.sync_disable", "user", link["user_id"], actor="system:sso", user_id=link["user_id"], details={"snsf_user_id": link["snsf_user_id"]})
        counts["disabled"] += 1

    # ------------------------------------------------------------------------------------ administration
    def list_snsf_links(self, *, approval: str = "", q: str = "") -> list[dict[str, Any]]:
        with self.store.read() as c:
            rows = self.links.listing(c, approval, q)
            status = {r["user_id"]: r for r in c.query("SELECT user_id, status, full_name FROM users WHERE auth_provider = 'snsf'")}
            out = []
            for r in rows:
                u = status.get(r["user_id"])                       # GeoInt's own row is the operational truth for status
                if u is None or u["status"] == "deleted":
                    continue
                roles = [x["role_id"] for x in self._user_role_rows(c, r["user_id"])]
                out.append({"user_id": r["user_id"], "snsf_user_id": r["snsf_user_id"], "snsf_username": r["snsf_username"],
                            "snsf_email": r["snsf_email"], "snsf_full_name": r["snsf_full_name"], "snsf_role_hint": r["snsf_role_hint"],
                            "approval": r["approval"], "origin": r["origin"], "user_status": u["status"], "roles": roles,
                            "bound": r["snsf_user_id"] is not None, "bind_until": r.get("bind_until"), "approved_by": r["approved_by"],
                            "approved_at": r["approved_at"], "last_login_at": r["last_login_at"], "created_at": r["created_at"]})
        return out

    def sso_decide(self, actor: Principal, user_id: str, *, approve: bool, role_ids: Optional[Sequence[str]] = None, ip: Optional[str] = None) -> dict[str, Any]:
        """Approve (optionally with roles) or deny an SNSF person. Roles use the normal role machinery and its escalation checks."""
        now = iso(self._now())
        with self.store.tx() as c:
            link = self.links.get_by_user(c, user_id)
            if not link:
                raise NotFound("no SNSF sign-in is linked to this person")
            for rid in dict.fromkeys(role_ids or ()):
                self._check_role_assignable(c, actor, rid)
            if approve:
                self.links.update(c, user_id, approval="approved", approved_by=actor.subject, approved_at=now, updated_at=now)
                c.execute("UPDATE users SET status='active', updated_at=? WHERE user_id=? AND status IN ('invited','disabled')", (now, user_id))
                for rid in dict.fromkeys(role_ids or ()):
                    if not c.one("SELECT 1 AS x FROM user_roles WHERE user_id=? AND role_id=?", (user_id, rid)):
                        c.execute("INSERT INTO user_roles (user_id, role_id, expires_at, granted_by, created_at) VALUES (?,?,NULL,?,?)", (user_id, rid, actor.subject, now))
                self._bump(c, user_id)
            else:
                self.links.update(c, user_id, approval="denied", approved_by=actor.subject, approved_at=now, updated_at=now)
                c.execute("UPDATE users SET status='disabled', updated_at=? WHERE user_id=?", (now, user_id))
                self.revoke_sessions(c, user_id, reason="sso_denied")
            self._sso_push(c, user_id)
            self._audit(c, "admin.sso.approve" if approve else "admin.sso.deny", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject,
                        details={"roles": list(role_ids or ()), "snsf_username": link["snsf_username"]})
        self.invalidate_user(user_id)
        return next((x for x in self.list_snsf_links() if x["user_id"] == user_id), {})

    def sso_preregister(self, actor: Principal, username: str, *, role_ids: Sequence[str] = (), full_name: str = "", ip: Optional[str] = None) -> dict[str, Any]:
        """Give an SNSF account access (and roles) before its first sign-in. With the Sakthi link table the account must already exist in SNSF
        and is linked at once; with the DuckDB link table the username is bound to the SNSF account at its first sign-in, within 30 days."""
        name = (username or "").strip().lower()
        if not name or len(name) > MAX_USERNAME or any(ch.isspace() for ch in name):
            raise PolicyViolation("enter the person's SNSF username", rule="username")
        now = iso(self._now())
        with self.store.tx() as c:
            if self.links.username_taken(c, name):
                raise Conflict("this SNSF username is already registered here")
            email = sso_email(name)
            if c.one("SELECT 1 AS x FROM users WHERE email = ? AND status <> 'deleted'", (email,)):
                raise Conflict("this SNSF username is already registered here")
            for rid in dict.fromkeys(role_ids):
                self._check_role_assignable(c, actor, rid)

            existing_user_id = None
            if self.links.name == "sakthi":
                acc_lookup = self.links.account_by_username(name)
                if acc_lookup:
                    row = self.links.get_by_snsf(c, acc_lookup.snsf_user_id)
                    if row and row.get("user_id"):
                        existing_user_id = row["user_id"]
                    if not existing_user_id:
                        u_row = c.one("SELECT user_id FROM users WHERE external_id = ?", (str(acc_lookup.snsf_user_id),))
                        if u_row:
                            existing_user_id = u_row["user_id"]
            else:
                row = c.one("SELECT user_id FROM snsf_links WHERE lower(snsf_username) = ?", (name,))
                if row and row.get("user_id"):
                    existing_user_id = row["user_id"]

            if not existing_user_id:
                u_del = c.one("SELECT user_id FROM users WHERE email = ? AND status = 'deleted'", (email,))
                if u_del and u_del.get("user_id"):
                    existing_user_id = u_del["user_id"]

            if existing_user_id and c.one("SELECT 1 AS x FROM users WHERE user_id = ?", (existing_user_id,)):
                user_id = existing_user_id
                c.execute("UPDATE users SET status='active', email=?, full_name=?, deleted_at=NULL, updated_at=? WHERE user_id=?",
                          (email, (full_name or name).strip()[:200], now, user_id))
            else:
                user_id = existing_user_id or new_id()
                c.execute("INSERT INTO users (user_id, customer_id, email, full_name, status, password_hash, must_change_password, auth_provider,"
                          " external_id, attributes_json, grants_version, created_at, updated_at) VALUES (?,?,?,?, 'active', NULL, 0, 'snsf', NULL, ?, 1, ?, ?)",
                          (user_id, self.customer_id, email, (full_name or name).strip()[:200], json.dumps({"sso": "snsf"}), now, now))

            acc = self.links.preregister(c, user_id, name, full_name, actor.subject, now, plus(self._now(), days=BIND_DAYS), self.customer_id)
            if acc is not None:
                c.execute("UPDATE users SET external_id=? WHERE user_id=?", (str(acc.snsf_user_id), user_id))
            c.execute("DELETE FROM user_roles WHERE user_id = ?", (user_id,))
            for rid in dict.fromkeys(role_ids):
                c.execute("INSERT INTO user_roles (user_id, role_id, expires_at, granted_by, created_at) VALUES (?,?,NULL,?,?)", (user_id, rid, actor.subject, now))
            self._sso_push(c, user_id)
            self._audit(c, "admin.sso.preregister", "user", user_id, actor=actor.actor, ip=ip, user_id=actor.subject,
                        details={"snsf_username": name, "roles": list(role_ids)})
        self.invalidate_user(user_id)
        return next((x for x in self.list_snsf_links() if x["user_id"] == user_id), {})
