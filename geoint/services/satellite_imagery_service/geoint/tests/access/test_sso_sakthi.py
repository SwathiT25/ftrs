"""The satellite_users table in Sakthi: linked to SNSF's app_users, DuckDB stays the engine for everything else.
Runs only against a test PostgreSQL (GEOINT_TEST_SAT_DSN) that has an app_users table shaped like SNSF's."""
from __future__ import annotations

import pytest

from geoint.access.errors import PermissionDenied
from geoint.access.links import DuckLinks, SakthiLinks
from geoint.access.sso import SnsfIdentity, SsoSettings, SsoUnavailable

from .conftest import SAT_DSN, sat_account
from .test_sso import FakeSnsf, IP

pytestmark = pytest.mark.skipif(not SAT_DSN, reason="needs GEOINT_TEST_SAT_DSN (a PostgreSQL with SNSF's app_users)")


@pytest.fixture()
def snsf(svc):
    svc.sso_settings = SsoSettings("development", "http://snsf.test", 8.0, auto_role="watchstander",
                                   role_map=(("boss", "customer_admin"),))
    fake = FakeSnsf()
    fake.on_add = lambda ident: sat_account(svc, ident)
    fake.add(7, "asha", "Snsf-pass-1", role="user", full_name="Asha K")
    fake.add(8, "boss", "Snsf-pass-2", role="admin")
    svc.sso_client = fake
    return fake


def _row(svc, snsf_id):
    with svc.links._connect() as conn:
        return conn.execute("SELECT * FROM satellite_users WHERE snsf_user_id = %s", (snsf_id,)).fetchone()


def test_table_has_no_username_or_password_and_links_to_app_users(svc):
    with svc.links._connect() as conn:
        cols = {r["column_name"] for r in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'satellite_users'").fetchall()}
        fk = conn.execute("SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint WHERE conrelid = 'satellite_users'::regclass AND contype = 'f'").fetchone()["d"]
    assert not cols & {"username", "email", "password_hash", "role"}
    assert {"user_id", "snsf_user_id", "customer_id", "full_name", "status", "must_change_password", "auth_provider", "external_id", "attributes_json",
            "grants_version", "locked_until", "last_login_at", "created_at", "updated_at", "deleted_at", "approval"} <= cols
    assert "REFERENCES app_users(id)" in fk and "ON DELETE CASCADE" in fk


def test_a_sign_in_creates_one_linked_row_and_mirrors_the_profile(svc, snsf):
    out = svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    p = svc.authenticate_session(out.session_token, ip=IP)
    row = _row(svc, 7)
    assert row["user_id"] == p.subject and row["status"] == "active" and row["approval"] == "approved" and row["approved_by"] == "policy:sso"
    assert row["last_login_at"] is not None and row["auth_provider"] == "snsf" and row["customer_id"]
    assert svc.sso_subject(p.subject) == 7
    # identity comes through the link, not from a copy
    assert svc.list_snsf_links()[0]["snsf_username"] == "asha"
    with svc.links._connect() as conn:
        conn.execute("UPDATE app_users SET username = 'asha.renamed', full_name = 'Asha Renamed' WHERE id = 7")
    assert svc.list_snsf_links()[0]["snsf_username"] == "asha.renamed"


def test_geoint_admin_changes_are_mirrored_into_sakthi(svc, snsf, admin):
    svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    uid = svc.list_snsf_links()[0]["user_id"]
    svc.set_status(admin, uid, "disabled")
    assert _row(svc, 7)["status"] == "disabled"
    svc.set_status(admin, uid, "active")
    assert _row(svc, 7)["status"] == "active"
    v = _row(svc, 7)["grants_version"]
    svc.set_user_roles(admin, uid, [{"role_id": "watchstander"}])
    assert _row(svc, 7)["grants_version"] > v


def test_deleting_the_snsf_account_removes_the_row_and_the_next_sync_switches_the_person_off(svc, snsf):
    out = svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    with svc.links._connect() as conn:
        conn.execute("DELETE FROM app_users WHERE id = 7")           # SNSF deletes the user exactly as it always did
    assert _row(svc, 7) is None
    svc.sso_sync_users()
    assert svc.authenticate_session(out.session_token, ip=IP) is None


def test_the_more_restrictive_record_wins(svc, snsf):
    svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    with svc.links._connect() as conn:
        conn.execute("UPDATE satellite_users SET status = 'disabled' WHERE snsf_user_id = 7")     # edited directly in Sakthi
    with pytest.raises(PermissionDenied) as e:
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert e.value.code == "account_disabled"


def test_first_reconcile_moves_the_existing_duckdb_people_over(svc, snsf, admin):
    svc.links = DuckLinks()                                            # the way things were: links in DuckDB
    svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    svc.sso_login("boss", "Snsf-pass-2", ip=IP)
    with SakthiLinks(SAT_DSN)._connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM satellite_users").fetchone()["n"] == 0
    svc.links = SakthiLinks(SAT_DSN)
    out = svc.sso_reconcile()
    assert out["copied"] == 2 and svc.sso_reconcile()["copied"] == 0
    assert _row(svc, 8)["approval"] == "approved" and _row(svc, 7)["status"] == "active"
    people = {l["snsf_username"]: l["roles"] for l in svc.list_snsf_links()}
    assert people == {"asha": ["watchstander"], "boss": ["customer_admin"]}


def test_sakthi_down_is_a_clean_503_not_a_crash(svc, snsf):
    svc.links = SakthiLinks("postgresql://nobody:x@127.0.0.1:1/none")
    with pytest.raises(SsoUnavailable):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)


def test_a_down_database_fails_fast_after_the_first_try(svc, snsf):
    import time
    from geoint.access.links import SakthiLinks
    svc.links = SakthiLinks("postgresql://nobody:x@127.0.0.1:1/none")
    with pytest.raises(SsoUnavailable):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    t = time.monotonic()
    for _ in range(5):
        with pytest.raises(SsoUnavailable):
            svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert time.monotonic() - t < 1.0            # no connect attempt per call while the breaker is open
