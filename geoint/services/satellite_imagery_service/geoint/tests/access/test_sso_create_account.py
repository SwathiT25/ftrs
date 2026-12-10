"""Add user in an SNSF deployment: the account is created in SNSF (by the signed-in SNSF administrator) and registered here, ready to sign in."""
from __future__ import annotations

import pytest

from geoint.access.errors import Conflict, InvalidCredentials, PermissionDenied, PolicyViolation
from geoint.access.sso import SnsfIdentity, SnsfRequestError, SsoSettings

from .conftest import sat_account

IP = "203.0.113.9"


class FakeSnsf:
    """SNSF's login and administrator user-creation API."""

    def __init__(self, svc):
        self.svc = svc
        self.accounts = {}
        self.created = []
        self.refuse = None            # (http status, message) for create_account

    def add(self, sid, username, password, role="user"):
        ident = SnsfIdentity(sid, username, f"{username}@example.org", username.title(), role, True)
        self.accounts[username] = (password, ident)
        sat_account(self.svc, ident)

    def verify_password(self, username, password):
        return self.login(username, password)[0]

    def login(self, username, password):
        acct = self.accounts.get(username)
        if not acct or acct[0] != password:
            raise InvalidCredentials("invalid username or password")
        return acct[1], f"token-{username}"

    def create_account(self, token, *, username, password, full_name, email, role="user"):
        if self.refuse:
            raise SnsfRequestError(*self.refuse)
        if not token.endswith("boss"):
            raise SnsfRequestError(403, "admin only")
        sid = 100 + len(self.created)
        self.created.append({"username": username, "password": password, "email": email, "role": role, "token": token})
        self.add(sid, username, password)
        return sid


@pytest.fixture()
def boss(svc, admin):
    """An SNSF administrator who is approved in GeoInt as an Admin, with a live session."""
    svc.sso_settings = SsoSettings("development", "http://snsf.test")
    fake = FakeSnsf(svc)
    svc.sso_client = fake
    fake.add(8, "boss", "Boss-pass-1", role="admin")
    from geoint.access.errors import PermissionDenied as PD
    with pytest.raises(PD):
        svc.sso_login("boss", "Boss-pass-1", ip=IP)                    # first sign-in waits for approval
    svc.sso_decide(admin, svc.list_snsf_links()[0]["user_id"], approve=True, role_ids=["customer_admin"], ip=IP)
    out = svc.sso_login("boss", "Boss-pass-1", ip=IP)
    return svc, fake, svc.authenticate_session(out.session_token, ip=IP)


def _create(svc, who, **kw):
    args = dict(admin_password="Boss-pass-1", username="NewPerson", password="Tr1cky-Horse-77!", full_name="New Person", email="np@example.org", role_ids=["watchstander"], ip=IP)
    args.update(kw)
    return svc.sso_create_snsf_account(who, **args)


def test_the_account_is_created_in_snsf_and_registered_here_with_its_role(boss):
    svc, fake, who = boss
    out = _create(svc, who)
    assert fake.created == [{"username": "newperson", "password": "Tr1cky-Horse-77!", "email": "np@example.org", "role": "user", "token": "token-boss"}]
    assert out["username"] == "newperson" and out["registered"]["snsf_username"] == "newperson"
    assert any(l["snsf_username"] == "newperson" and "watchstander" in l["roles"] for l in svc.list_snsf_links())


def test_a_wrong_administrator_password_creates_nothing(boss):
    svc, fake, who = boss
    with pytest.raises(InvalidCredentials):
        _create(svc, who, admin_password="nope")
    assert fake.created == []


def test_snsfs_refusals_are_explained(boss):
    svc, fake, who = boss
    fake.refuse = (403, "")
    with pytest.raises(PermissionDenied, match="not an SNSF administrator"):
        _create(svc, who)
    fake.refuse = (409, "username_taken")
    first = _create(svc, who)                        # already in SNSF: it is added to GeoInt instead of being refused
    assert first["existing"] is True and first["registered"]["snsf_username"] == "newperson"
    with pytest.raises(Conflict, match="already in GeoInt"):
        _create(svc, who)                            # and a second time it is already here
    fake.refuse = (400, "password too weak")
    with pytest.raises(PolicyViolation, match="password too weak"):
        _create(svc, who)


def test_only_a_person_who_signs_in_through_snsf_can_do_it(svc, admin):
    svc.sso_settings = SsoSettings("development", "http://snsf.test")
    with pytest.raises(PermissionDenied, match="signs in through SNSF"):
        _create(svc, admin)                                              # a GeoInt-only administrator has no SNSF account to act as


def test_an_e_mail_address_is_required(boss):
    svc, _, who = boss
    with pytest.raises(PolicyViolation, match="e-mail"):
        _create(svc, who, email="")


def test_re_adding_deleted_snsf_account_reactivates_them(boss):
    svc, fake, who = boss
    fake.refuse = (409, "username_taken")
    first = _create(svc, who)
    user_id = first["registered"]["user_id"]
    assert any(l["user_id"] == user_id for l in svc.list_snsf_links())

    # Admin deletes the user
    svc.delete_user(who, user_id)
    assert not any(l["user_id"] == user_id for l in svc.list_snsf_links())

    # Admin re-adds the user: it must succeed and reactivate the account rather than throwing Conflict
    second = _create(svc, who)
    assert second["registered"]["user_id"] == user_id
    assert any(l["user_id"] == user_id and l["user_status"] == "active" for l in svc.list_snsf_links())

