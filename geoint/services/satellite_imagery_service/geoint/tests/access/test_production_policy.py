"""The policy Fortress_SICD ships with: plain e-mail + password sign-in, no authenticator. (These sign-in tests pin step-up and the
two-person rule off so they stay about sign-in; the shipped hardened values are asserted in test_shipped_policy_is_hardened.)"""
from __future__ import annotations

import pytest

from .http_harness import STRONG, Harness, post, put


@pytest.fixture()
def h(tmp_path, monkeypatch):
    # no strict overrides: exactly the module's own access.json
    class Plain(Harness):
        pass

    import tests.access.http_harness as hh

    orig = hh.Harness.__init__

    def init(self, *a, **k):
        k["access_overrides"] = {"step_up_minutes": 0, "two_person_admin_grants": False, **(k.get("access_overrides") or {})}
        orig(self, *a, **k)

    monkeypatch.setattr(hh.Harness, "__init__", init)
    return Harness(tmp_path, monkeypatch)


def test_shipped_policy_is_hardened():
    from fortress.config import __file__ as _  # noqa: F401  (package present)
    from fortress._config import access_settings

    s = access_settings()
    assert "mfa" not in s and s["password"]["min_length"] == 10
    assert s["reset"]["self_service"] is True
    # admin actions ask for the password again, administrator grants need a second administrator, sessions are short
    assert s["step_up_minutes"] == 10 and s["two_person_admin_grants"] is True
    assert s["session"]["absolute_days"] <= 1 and s["session"]["idle_hours"] <= 4
    assert s["origin_check"] == "enforce"


def test_admin_signs_in_with_a_password_only(h):
    h.make_user("boss@example.org", roles=("customer_admin",))
    c = h.client()
    r = h.login(c, "boss@example.org")
    assert r.status_code == 200 and r.json().get("authenticated") and not r.json().get("restricted")


def test_admin_changes_need_no_extra_confirmation(h):
    h.make_user("boss@example.org", roles=("customer_admin",))
    c = h.ok_login("boss@example.org")
    created = post(c, "/fortress/access/admin/users", {"email": "new@example.org", "full_name": "New", "roles": ["watchstander"], "send_invite": False})
    assert created.status_code in (200, 201), created.text                      # no "step_up_required"
    uid = created.json()["user"]["user_id"]
    assert put(c, f"/fortress/access/admin/users/{uid}/regions", {"direct": [{"location_id": 1}], "groups": []}).status_code in (200, 201)


def test_public_password_reset_sends_and_consumes_a_one_time_link(h):
    sent = []
    h.svc.mailer = lambda subject, body, recipients: (sent.append({"subject": subject, "body": body, "to": recipients}) or (True, "ok"))
    h.svc.public_base_url = "https://geoint.example.test"
    h.make_user("reset-user@example.org")
    c = h.client()

    response = post(c, "/fortress/access/reset/request", {"email": "reset-user@example.org"})
    assert response.status_code == 200 and response.json() == {"status": "ok"}
    assert len(sent) == 1 and sent[0]["to"] == ["reset-user@example.org"]
    token = sent[0]["body"].split("access_token=", 1)[1].split("&", 1)[0]
    confirmed = post(c, "/fortress/access/reset/confirm", {"token": token, "password": "Reset-Password-Long-7!"})
    assert confirmed.status_code == 200
    assert h.svc.login("reset-user@example.org", "Reset-Password-Long-7!").status == "ok"


def test_a_user_still_cannot_use_admin_endpoints(h):
    h.make_user("u@example.org", roles=("watchstander",), locations=(1,))
    c = h.ok_login("u@example.org")
    assert c.get("/fortress/access/admin/users").status_code == 403


def test_a_session_stuck_on_a_no_longer_required_step_is_freed(h):
    """Regression: a session stored while two-step sign-in existed kept 'mfa_enrollment' after it was removed."""
    h.make_user("boss@example.org", roles=("customer_admin",))
    c = h.client()
    assert h.login(c, "boss@example.org").status_code == 200
    with h.svc.store.tx() as tx:                                   # simulate the old stored restriction
        tx.execute("UPDATE sessions SET restricted = 'mfa_enrollment'")
    h.svc._cache_clear() if hasattr(h.svc, "_cache_clear") else h.svc.invalidate_all()
    s = c.get("/fortress/access/session").json()
    assert s.get("authenticated") and not s.get("restricted")
    assert c.get("/mosaics/locations").status_code != 403           # no "restricted_session" refusal any more
