"""SNSF sign-in (development mode): approval gate, binding rules, no back doors, no dependence on SNSF-side changes."""
from __future__ import annotations

import pytest

from geoint.access.errors import (Conflict, InvalidCredentials, PermissionDenied, PolicyViolation, TooManyAttempts)
from geoint.access.sso import SnsfIdentity, SsoSettings, SsoUnavailable

from .conftest import SAT_DSN, sat_account

IP = "203.0.113.9"


class FakeSnsf:
    """Stands in for SNSF's login API: username -> (password, identity)."""

    def __init__(self):
        self.accounts = {}
        self.down = False
        self.calls = 0
        self.on_add = None

    def add(self, sid, username, password, *, role="user", active=True, email=None, full_name=None):
        ident = SnsfIdentity(sid, username, email or f"{username}@example.org", full_name or username.title(), role, active)
        self.accounts[username] = (password, ident)
        if self.on_add:
            self.on_add(ident)

    def verify_password(self, username, password):
        self.calls += 1
        if self.down:
            raise SsoUnavailable("down")
        acct = self.accounts.get(username)
        if not acct or acct[0] != password:
            raise InvalidCredentials("invalid username or password")
        return acct[1]


@pytest.fixture()
def snsf(svc):
    svc.sso_settings = SsoSettings("development", "http://snsf.test")
    fake = FakeSnsf()
    fake.add(7, "asha", "Snsf-pass-1", role="user", full_name="Asha K")
    fake.add(8, "boss", "Snsf-pass-2", role="admin")
    svc.sso_client = fake
    fake.on_add = lambda ident: sat_account(svc, ident)
    for _pw, ident in fake.accounts.values():
        sat_account(svc, ident)
    return fake


def test_disabled_by_default(svc):
    from geoint.access.errors import NotFound
    with pytest.raises(NotFound):
        svc.sso_login("asha", "x", ip=IP)
    assert svc.sso_info()["enabled"] is False


def test_first_login_is_pending_and_creates_no_access(svc, snsf):
    with pytest.raises(PermissionDenied) as e:
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert e.value.code == "pending_approval"
    links = svc.list_snsf_links()
    assert [l["snsf_username"] for l in links] == ["asha"] and links[0]["approval"] == "pending" and links[0]["roles"] == []
    # still pending on the next try, and the person row did not become active
    with pytest.raises(PermissionDenied):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert len(svc.list_snsf_links()) == 1


def test_wrong_password_is_generic_and_throttled(svc, snsf):
    for _ in range(5):
        with pytest.raises(InvalidCredentials):
            svc.sso_login("asha", "nope", ip=IP)
    calls = snsf.calls
    with pytest.raises(TooManyAttempts):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert snsf.calls == calls                      # locked out before SNSF is even asked


def test_approved_person_signs_in_with_the_roles_geoint_gave(svc, snsf, admin):
    with pytest.raises(PermissionDenied):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    uid = svc.list_snsf_links()[0]["user_id"]
    svc.sso_decide(admin, uid, approve=True, role_ids=["watchstander"], ip=IP)
    out = svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert out.status == "ok" and out.session_token
    p = svc.authenticate_session(out.session_token, ip=IP)
    assert p.roles == frozenset({"watchstander"}) and p.subject == uid


def test_snsf_role_never_grants_geoint_access(svc, snsf, admin):
    """SNSF says 'admin'; GeoInt still gives nothing until its own administrator decides."""
    with pytest.raises(PermissionDenied):
        svc.sso_login("boss", "Snsf-pass-2", ip=IP)
    link = svc.list_snsf_links()[0]
    assert link["snsf_role_hint"] == "admin" and link["roles"] == [] and link["approval"] == "pending"


def test_changes_inside_snsf_do_not_change_geoint_access(svc, snsf, admin):
    with pytest.raises(PermissionDenied):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    uid = svc.list_snsf_links()[0]["user_id"]
    svc.sso_decide(admin, uid, approve=True, role_ids=["watchstander"], ip=IP)
    # SNSF renames the account and flips its role: same SNSF id -> same GeoInt person, same roles
    snsf.accounts.pop("asha")
    snsf.add(7, "asha.k", "Snsf-pass-1", role="admin")
    out = svc.sso_login("asha.k", "Snsf-pass-1", ip=IP)
    p = svc.authenticate_session(out.session_token, ip=IP)
    assert p.subject == uid and p.roles == frozenset({"watchstander"})
    assert svc.list_snsf_links()[0]["snsf_username"] == "asha.k"


def test_snsf_account_replaced_by_someone_else_does_not_inherit(svc, snsf, admin):
    with pytest.raises(PermissionDenied):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    svc.sso_decide(admin, svc.list_snsf_links()[0]["user_id"], approve=True, role_ids=["watchstander"], ip=IP)
    snsf.accounts.pop("asha")
    snsf.add(99, "asha", "other-pass", role="user")      # SNSF re-seeded: same username, different account id
    with pytest.raises(PermissionDenied) as e:
        svc.sso_login("asha", "other-pass", ip=IP)
    assert e.value.code == "pending_approval"


def test_never_links_by_email_to_a_local_user(svc, snsf, admin):
    from .conftest import new_user
    new_user(svc, admin, "asha@example.org", roles=("customer_admin",))
    with pytest.raises(PermissionDenied) as e:
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert e.value.code == "pending_approval"
    assert len(svc.list_snsf_links()) == 1


needs_duckdb_links = pytest.mark.skipif(bool(SAT_DSN), reason="unbound pre-registration only exists with the DuckDB link table")


def test_preregistering_an_snsf_account_that_does_not_exist_is_refused_with_sakthi(svc, snsf, admin):
    if svc.links.name != "sakthi":
        pytest.skip("Sakthi link table only")
    from geoint.access.errors import NotFound
    with pytest.raises(NotFound):
        svc.sso_preregister(admin, "nobody", ip=IP)
    row = svc.sso_preregister(admin, "asha", role_ids=["watchstander"], ip=IP)
    assert row["approval"] == "approved" and row["bound"] is True and row["roles"] == ["watchstander"]
    assert svc.authenticate_session(svc.sso_login("asha", "Snsf-pass-1", ip=IP).session_token, ip=IP).roles == frozenset({"watchstander"})


@needs_duckdb_links
def test_preregistered_person_binds_once(svc, snsf, admin):
    row = svc.sso_preregister(admin, "Asha", role_ids=["watchstander"], ip=IP)
    assert row["approval"] == "approved" and row["bound"] is False
    out = svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert out.status == "ok"
    assert svc.list_snsf_links()[0]["bound"] is True
    with pytest.raises(Conflict):
        svc.sso_preregister(admin, "asha", ip=IP)


@needs_duckdb_links
def test_preregistration_expires(svc, snsf, admin, clock):
    svc.sso_preregister(admin, "asha", role_ids=["watchstander"], ip=IP)
    clock.advance(days=31)
    with pytest.raises(PermissionDenied) as e:
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert e.value.code == "access_denied"


def test_denied_and_disabled_cannot_enter(svc, snsf, admin):
    with pytest.raises(PermissionDenied):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    uid = svc.list_snsf_links()[0]["user_id"]
    svc.sso_decide(admin, uid, approve=True, role_ids=["watchstander"], ip=IP)
    assert svc.sso_login("asha", "Snsf-pass-1", ip=IP).status == "ok"
    svc.set_status(admin, uid, "disabled", ip=IP)
    with pytest.raises(PermissionDenied) as e:
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert e.value.code == "account_disabled"
    svc.sso_decide(admin, uid, approve=False, ip=IP)
    with pytest.raises(PermissionDenied) as e:
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert e.value.code == "access_denied"


def test_inactive_in_snsf_is_refused(svc, snsf):
    snsf.add(9, "gone", "pw-pw-pw-1", active=False)
    with pytest.raises(InvalidCredentials):
        svc.sso_login("gone", "pw-pw-pw-1", ip=IP)
    assert svc.list_snsf_links() == []


def test_snsf_down_fails_closed_and_is_not_counted_as_bad_password(svc, snsf):
    snsf.down = True
    for _ in range(8):
        with pytest.raises(SsoUnavailable):
            svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    snsf.down = False
    with pytest.raises(PermissionDenied):          # reachable again: not locked out
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)


def test_sso_people_have_no_local_password_back_door(svc, snsf, admin):
    with pytest.raises(PermissionDenied):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    uid = svc.list_snsf_links()[0]["user_id"]
    svc.sso_decide(admin, uid, approve=True, role_ids=["watchstander"], ip=IP)
    with pytest.raises(InvalidCredentials):
        svc.login("asha@snsf.sso", "Snsf-pass-1", ip=IP)
    out = svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    p = svc.authenticate_session(out.session_token, ip=IP)
    with pytest.raises(PolicyViolation):
        svc.change_password(p, "Snsf-pass-1", "A-brand-new-Pass-9!", ip=IP)
    with svc.store.tx() as c:
        with pytest.raises(PolicyViolation):
            svc._set_password(c, c.one("SELECT * FROM users WHERE user_id = ?", (uid,)), "A-brand-new-Pass-9!")


def test_step_up_rechecks_with_snsf(svc, snsf, admin):
    with pytest.raises(PermissionDenied):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    uid = svc.list_snsf_links()[0]["user_id"]
    svc.sso_decide(admin, uid, approve=True, role_ids=["watchstander"], ip=IP)
    p = svc.authenticate_session(svc.sso_login("asha", "Snsf-pass-1", ip=IP).session_token, ip=IP)
    with pytest.raises(InvalidCredentials):
        svc.step_up(p, password="wrong", ip=IP)
    assert svc.step_up(p, password="Snsf-pass-1", ip=IP)


def test_production_mode_refuses_password_login(svc, snsf):
    from geoint.access.errors import NotFound
    svc.sso_settings = SsoSettings("production", "http://snsf.test")
    with pytest.raises(NotFound):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)


def test_settings_from_env():
    assert SsoSettings.from_env({}).mode == "off"
    s = SsoSettings.from_env({"GEOINT_SSO_MODE": "development", "GEOINT_SSO_SNSF_URL": "http://x:1/"})
    assert s.enabled and s.snsf_url == "http://x:1"
    with pytest.raises(ValueError):
        SsoSettings.from_env({"GEOINT_SSO_MODE": "development"})
    with pytest.raises(ValueError):
        SsoSettings.from_env({"GEOINT_SSO_MODE": "weird"})


def test_auto_approve_policy_gives_one_non_admin_role(svc, snsf, admin):
    svc.sso_settings = SsoSettings("development", "http://snsf.test", 8.0, auto_role="watchstander")
    out = svc.sso_login("boss", "Snsf-pass-2", ip=IP)           # SNSF says admin; GeoInt still only gives the policy role
    assert out.status == "ok"
    p = svc.authenticate_session(out.session_token, ip=IP)
    assert p.roles == frozenset({"watchstander"})
    row = svc.list_snsf_links()[0]
    assert row["approval"] == "approved" and row["approved_by"] == "policy:sso"


def test_auto_approve_never_overrides_a_decline(svc, snsf, admin):
    svc.sso_settings = SsoSettings("development", "http://snsf.test", 8.0, auto_role="watchstander")
    svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    uid = svc.list_snsf_links()[0]["user_id"]
    svc.sso_decide(admin, uid, approve=False, ip=IP)
    with pytest.raises(PermissionDenied) as e:
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert e.value.code == "access_denied"


def test_auto_approve_role_cannot_be_admin():
    with pytest.raises(ValueError):
        SsoSettings.from_env({"GEOINT_SSO_MODE": "development", "GEOINT_SSO_SNSF_URL": "http://x:1", "GEOINT_SSO_AUTO_APPROVE_ROLE": "customer_admin"})


def test_existing_pending_person_is_auto_approved_on_next_login(svc, snsf, admin):
    """Regression: the profile refresh and the approval touch the same snsf_links row in one transaction (DuckDB used to
    fail with 'Failed to delete all rows from index' and invalidate the whole database)."""
    with pytest.raises(PermissionDenied):
        svc.sso_login("asha", "Snsf-pass-1", ip=IP)                     # created pending (no policy yet)
    svc.sso_settings = SsoSettings("development", "http://snsf.test", 8.0, auto_role="watchstander")
    out = svc.sso_login("asha", "Snsf-pass-1", ip=IP)
    assert out.status == "ok"
    out = svc.sso_login("asha", "Snsf-pass-1", ip=IP)                   # and again: the store is still healthy
    assert svc.authenticate_session(out.session_token, ip=IP).roles == frozenset({"watchstander"})
    assert svc.list_snsf_links()[0]["approval"] == "approved"


def _policy(**kw):
    return SsoSettings("development", "http://snsf.test", 8.0, auto_role="watchstander",
                       role_map=(("boss", "customer_admin"), ("asha", "platform_admin")), **kw)


def test_role_map_gives_named_people_their_roles_and_everyone_else_the_default(svc, snsf):
    svc.sso_settings = _policy()
    snsf.add(9, "zed", "Snsf-pass-3")
    roles = {}
    for name, pw in (("boss", "Snsf-pass-2"), ("asha", "Snsf-pass-1"), ("zed", "Snsf-pass-3")):
        out = svc.sso_login(name, pw, ip=IP)
        roles[name] = svc.authenticate_session(out.session_token, ip=IP).roles
    assert roles == {"boss": frozenset({"customer_admin"}), "asha": frozenset({"platform_admin"}), "zed": frozenset({"watchstander"})}


def test_policy_upgrades_someone_the_policy_approved_earlier(svc, snsf):
    svc.sso_settings = SsoSettings("development", "http://snsf.test", 8.0, auto_role="watchstander")
    svc.sso_login("boss", "Snsf-pass-2", ip=IP)                               # approved as a plain user by policy
    svc.sso_settings = _policy()                                              # the operator names boss an administrator
    p = svc.authenticate_session(svc.sso_login("boss", "Snsf-pass-2", ip=IP).session_token, ip=IP)
    assert p.roles == frozenset({"customer_admin"})


def test_policy_never_overrides_an_administrators_decision(svc, snsf, admin):
    svc.sso_settings = SsoSettings("development", "http://snsf.test", 8.0)
    with pytest.raises(PermissionDenied):
        svc.sso_login("boss", "Snsf-pass-2", ip=IP)
    uid = svc.list_snsf_links()[0]["user_id"]
    svc.sso_decide(admin, uid, approve=True, role_ids=["watchstander"], ip=IP)   # a human chose "watchstander"
    svc.sso_settings = _policy()
    p = svc.authenticate_session(svc.sso_login("boss", "Snsf-pass-2", ip=IP).session_token, ip=IP)
    assert p.roles == frozenset({"watchstander"})


def test_role_map_syntax_is_checked():
    base = {"GEOINT_SSO_MODE": "development", "GEOINT_SSO_SNSF_URL": "http://x:1"}
    s = SsoSettings.from_env({**base, "GEOINT_SSO_ROLE_MAP": "Dev=platform_admin, admin=customer_admin"})
    assert s.role_for("dev") == "platform_admin" and s.role_for("ADMIN") == "customer_admin" and s.role_for("other") == "watchstander"
    with pytest.raises(ValueError):
        SsoSettings.from_env({**base, "GEOINT_SSO_ROLE_MAP": "nonsense"})


def test_an_snsf_person_can_confirm_with_their_own_password_in_production_too(svc, snsf, admin):
    """Turning an automatic scan on re-asks for the password; in production the person types it and SNSF verifies it (never stored)."""
    with pytest.raises(PermissionDenied):
        svc.sso_login("boss", "Snsf-pass-2", ip=IP)                                  # the first sign-in creates the link (pending)
    link = next(l for l in svc.list_snsf_links() if l["snsf_username"] == "boss")
    svc.sso_decide(admin, link["user_id"], approve=True, role_ids=["customer_admin"], ip=IP)
    svc.sso_settings = SsoSettings("production", "http://snsf.test")
    assert svc.confirm_password(link["user_id"], "Snsf-pass-2") == "ok"
    assert svc.confirm_password(link["user_id"], "wrong-password") == "bad"
    assert svc.confirm_password(link["user_id"], "Snsf-pass-1") == "bad"            # another person's SNSF password does not count
    snsf.down = True
    assert svc.confirm_password(link["user_id"], "Snsf-pass-2") == "bad"           # SNSF unreachable: nothing is confirmed
