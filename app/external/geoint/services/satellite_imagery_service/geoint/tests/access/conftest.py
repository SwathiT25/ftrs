"""Fixtures for Access Engine tests: a fast, isolated engine per test (no network, no shared state)."""
from __future__ import annotations

import itertools
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from geoint.access import crypto
from geoint.access.db import Store
from geoint.access.service import AccessService
from geoint.access.settings import parse_access_settings

PEPPER = "p" * 40
STRONG = "Tr1cky-Horse-Staple-7!"


class FakeClock:
    def __init__(self):
        # Start at the real wall-clock time: the engine's strictly-increasing clock must never be *ahead* of the fake one
        # (a fixed past date made the suite fail once the real clock moved beyond it).
        self.now = datetime.now(timezone.utc).replace(microsecond=0)

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


class Mailer:
    def __init__(self):
        self.sent = []

    def __call__(self, subject, body, to):
        self.sent.append({"subject": subject, "body": body, "to": to})
        return True, "ok"


@pytest.fixture(autouse=True)
def _fast_scrypt(monkeypatch):
    # production cost is 2**15 (~100 ms); tests use the minimum accepted cost
    monkeypatch.setattr(crypto, "SCRYPT_N", 2 ** 12)


def pg_isolated_dsn() -> str:
    """A DSN whose search_path is a fresh schema (one per test) on GEOINT_TEST_PG_DSN; for GEOINT_TEST_STORE=postgres."""
    import uuid

    import psycopg

    base = os.environ["GEOINT_TEST_PG_DSN"]
    schema = f"t_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(base, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}options=-csearch_path%3D{schema}"


def make_store(tmp_path: Path, engine: str | None = None) -> Store:
    """DuckDB (the production default) unless GEOINT_TEST_STORE=sqlite|postgres selects another engine."""
    engine = engine or os.environ.get("GEOINT_TEST_STORE", "duckdb")
    if engine == "postgres":
        return Store("postgres", dsn=pg_isolated_dsn())
    if engine == "sqlite":
        return Store("sqlite", path=tmp_path / "access" / "access.sqlite")
    # The file stem becomes DuckDB's catalog name; "access" conflicts with
    # the schema this store creates on DuckDB 1.5+.
    return Store("duckdb", path=tmp_path / "access" / "geoint_access.duckdb")


def make_policy():
    from fortress.platform.policy import FortressAccessPolicy
    return FortressAccessPolicy()


def make_service(tmp_path: Path, *, overrides=None, clock=None, mailer=None, locations=None, env=None, store=None) -> AccessService:
    raw = {"mode": "enforce"}
    for k, v in (overrides or {}).items():
        if isinstance(v, dict) and isinstance(raw.get(k), dict):
            raw[k] = {**raw[k], **v}
        else:
            raw[k] = v
    settings = parse_access_settings(raw)
    secrets_ = crypto.load_secrets(env or {"ACCESS_PEPPER": PEPPER})
    store = store or make_store(tmp_path)
    svc = AccessService(
        module_id="fortress_sicd", customer_id="fortress_sicd", policy=make_policy(), settings=settings, store=store,
        secrets_=secrets_, data_dir=tmp_path, mailer=mailer or Mailer(),
        location_lookup=lambda: locations if locations is not None else [
            {"location_id": i, "location_name": f"Sector {i}"} for i in range(1, 11)],
        public_base_url="https://geoint.example", app_name="Fortress_SICD", clock=clock or FakeClock(),
    )
    svc.start()
    return svc


@pytest.fixture()
def clock():
    return FakeClock()


@pytest.fixture()
def mailer():
    return Mailer()


SAT_DSN = os.environ.get("GEOINT_TEST_SAT_DSN", "")        # set: run the SNSF tests with the link table in a (test) Sakthi PostgreSQL


def sat_reset(links):
    """Empty the test Sakthi tables (satellite_users first: it references app_users)."""
    with links._connect() as conn:
        conn.execute("TRUNCATE satellite_users")
        conn.execute("DELETE FROM app_users")


def sat_account(svc, ident) -> None:
    """Make an SNSF account exist in the test Sakthi `app_users` (no-op when the link table is DuckDB)."""
    if svc.links.name != "sakthi":
        return
    with svc.links._connect() as conn:
        conn.execute("DELETE FROM app_users WHERE lower(username) = %s AND id <> %s", (ident.username.lower(), ident.snsf_user_id))   # SNSF re-seeded: the old row is gone
        conn.execute("INSERT INTO app_users (id, username, full_name, password_hash, role, is_active, email) VALUES (%s,%s,%s,'x',%s,%s,%s)"
                     " ON CONFLICT (id) DO UPDATE SET username=EXCLUDED.username, full_name=EXCLUDED.full_name, role=EXCLUDED.role,"
                     " is_active=EXCLUDED.is_active, email=EXCLUDED.email",
                     (ident.snsf_user_id, ident.username, ident.full_name or ident.username, ident.role or "user", ident.active, ident.email or f"{ident.username}@x.org"))


@pytest.fixture()
def svc(tmp_path, clock, mailer):
    s = make_service(tmp_path, clock=clock, mailer=mailer)
    if SAT_DSN:
        from geoint.access.links import SakthiLinks
        links = SakthiLinks(SAT_DSN)
        links.ensure_ready()
        sat_reset(links)
        s.links = links
    yield s
    s.store.close()


_counter = itertools.count(1)


@pytest.fixture()
def admin(svc):
    """A bootstrapped platform admin with an authenticated Principal."""
    svc.bootstrap_admin("root@example.org", STRONG)
    return login_principal(svc, "root@example.org", STRONG)


def login_principal(svc, email, password, *, ip="203.0.113.5"):
    out = svc.login(email, password, ip=ip, user_agent="pytest")
    p = svc.authenticate_session(out.session_token, ip=ip)
    assert p is not None, f"could not authenticate {email}: {out}"
    return p


def new_user(svc, admin_p, email, roles=("watchstander",), password=STRONG, accept=True):
    r = svc.create_user(admin_p, email=email, full_name=email.split("@")[0].title(), role_ids=list(roles), send_invite=False)
    if accept:
        svc.accept_invite(r["invite_token"], password)
    return r


def full_login(svc, email, password=STRONG, *, ip="203.0.113.5"):
    """Log in. Returns (session_token, Principal)."""
    out = svc.login(email, password, ip=ip, user_agent="pytest")
    return out.session_token, svc.authenticate_session(out.session_token, ip=ip)
