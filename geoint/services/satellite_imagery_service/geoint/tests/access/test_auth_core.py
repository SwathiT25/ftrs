"""Authentication core: login, throttling, sessions, passwords, invites/resets, step-up."""
from __future__ import annotations

import pytest

from geoint.access.errors import (Conflict, InvalidCredentials, NotFound, PermissionDenied, PolicyViolation,
                                                     StepUpRequired, TooManyAttempts)

from .conftest import STRONG, login_principal, make_service, new_user

IP = "203.0.113.5"


# ------------------------------------------------------------------------------------------------ seed
def test_seed_creates_catalog_and_role_templates(svc):
    perms = {p["permission_id"] for p in svc.list_permissions()}
    assert "geoint.scan.run" in perms and "fortress_sicd.workspace.tactical" in perms
    roles = {r["role_id"]: r for r in svc.list_roles()}
    assert set(roles) >= {"watchstander", "customer_admin", "platform_admin"} and not ({"analyst", "regional_operator"} & set(roles))
    assert "geoint.locations.create" in roles["watchstander"]["permissions"]
    assert "geoint.scan.run" not in roles["watchstander"]["permissions"]
    assert "geoint.scan.run" in roles["customer_admin"]["permissions"]
    assert "geoint.gis.postgis" not in roles["customer_admin"]["permissions"]      # excluded by the role template
    assert "geoint.gis.postgis" in roles["platform_admin"]["permissions"]
    assert roles["customer_admin"]["region_scope"] == "all" and roles["watchstander"]["region_scope"] == "granted"


@pytest.mark.parametrize("legacy_role", ["analyst", "regional_operator"])
def test_a_retired_role_moves_its_people_to_the_replacement(svc, admin, legacy_role):
    """Legacy role assignments become User assignments; their place grants remain separate and intact."""
    with svc.store.tx() as c:
        c.execute("INSERT INTO roles (role_id, name, label, description, source, is_system, region_scope) VALUES (?,?,'Legacy','old','module',1,'granted')",
                  (legacy_role, legacy_role))
    user = svc.create_user(admin, email=f"old.{legacy_role}@example.org", full_name="Legacy user", role_ids=[legacy_role], send_invite=False, password="Tr1cky-Horse-Staple-7!")
    uid = user["user"]["user_id"] if "user" in user else user["user_id"]
    svc._seed()
    assert legacy_role not in {r["role_id"] for r in svc.list_roles()}
    with svc.store.read() as c:
        held = {r["role_id"] for r in c.query("SELECT role_id FROM user_roles WHERE user_id = ?", (uid,))}
    assert held == {"watchstander"}


def test_a_person_holding_a_higher_role_keeps_no_separate_lower_role(svc, admin):
    """Super admin includes Admin and User: holding both is cleaned up at start-up (one role per person)."""
    made = svc.create_user(admin, email="both@example.org", full_name="Both", role_ids=["watchstander"], send_invite=False, password="Tr1cky-Horse-Staple-7!")
    uid = made["user"]["user_id"] if "user" in made else made["user_id"]
    with svc.store.tx() as c:
        c.execute("INSERT INTO user_roles (user_id, role_id, expires_at, granted_by, created_at) VALUES (?,?,NULL,'x','2026-01-01T00:00:00Z')", (uid, "platform_admin"))
    svc._seed()
    with svc.store.read() as c:
        held = {r["role_id"] for r in c.query("SELECT role_id FROM user_roles WHERE user_id = ?", (uid,))}
    assert held == {"platform_admin"}


def test_roles_say_whether_the_signed_in_admin_may_give_them(svc, admin):
    roles = {r["role_id"]: r for r in svc.list_roles(admin)}
    assert roles["watchstander"]["assignable"] is True
    assert roles["platform_admin"]["assignable"] is True                      # a Super admin may give every role


def test_an_admin_is_not_offered_the_super_admin_role(svc, admin):
    svc.create_user(admin, email="boss@example.org", full_name="Boss", role_ids=["customer_admin"], send_invite=False, password="Tr1cky-Horse-Staple-7!")
    boss = login_principal(svc, "boss@example.org", "Tr1cky-Horse-Staple-7!")
    roles = {r["role_id"]: r for r in svc.list_roles(boss)}
    assert roles["platform_admin"]["assignable"] is False
    assert roles["customer_admin"]["assignable"] is True and roles["watchstander"]["assignable"] is True


def test_seed_is_idempotent_and_keeps_custom_roles(svc, admin):
    svc.create_role(admin, role_id="shift_lead", name="Shift lead", permissions=["geoint.alerts.view"])
    svc._seed()
    svc._seed()
    ids = [r["role_id"] for r in svc.list_roles()]
    assert ids.count("watchstander") == 1 and "shift_lead" in ids


def test_namespace_enforced_for_module_permissions(tmp_path):
    from geoint.access.errors import ConfigurationError
    from geoint.sdk import PermissionSpec

    class Bad:
        def permissions(self): return [PermissionSpec("other.thing", "x")]
        def roles(self): return []
        def settings(self): return {}

    import fortress.platform.policy as ap
    svc = make_service(tmp_path)
    svc.policy = Bad()
    with pytest.raises(ConfigurationError, match="namespaced"):
        svc._seed()


# ------------------------------------------------------------------------------------------------ bootstrap
def test_bootstrap_only_on_empty_store(svc):
    svc.bootstrap_admin("a@example.org", STRONG)
    with pytest.raises(Conflict):
        svc.bootstrap_admin("b@example.org", STRONG)


def test_bootstrap_enforces_password_policy(svc):
    with pytest.raises(PolicyViolation):
        svc.bootstrap_admin("a@example.org", "short")
    with pytest.raises(PolicyViolation, match="commonly"):
        svc.bootstrap_admin("a@example.org", "Password123456!")


def test_bootstrap_admin_must_change_password_and_is_platform_admin(svc):
    svc.bootstrap_admin("a@example.org", STRONG)
    out = svc.login("a@example.org", STRONG, ip=IP)
    assert out.status == "password_change_required"                      # the first sign-in must choose a new password
    p = svc.authenticate_session(out.session_token)
    assert "platform_admin" in p.roles and p.restricted == "password_change" and p.must_change_password


# ------------------------------------------------------------------------------------------------ login & throttle
def test_login_success_and_generic_failure(svc, admin):
    new_user(svc, admin, "w@example.org")
    ok = svc.login("w@example.org", STRONG, ip=IP)
    assert ok.status == "ok" and ok.session_token and ok.csrf
    for email, pw in (("w@example.org", "wrong-password-xyz"), ("nobody@example.org", STRONG), ("", "x"), ("w@example.org", "")):
        with pytest.raises(InvalidCredentials) as e:
            svc.login(email, pw, ip=IP)
        assert str(e.value) == "invalid username or password"          # identical for wrong pw / unknown user / malformed


def test_unknown_and_known_accounts_are_throttled_identically(svc, admin):
    new_user(svc, admin, "w@example.org")
    def burn(email):
        n = 0
        while True:
            try:
                svc.login(email, "wrong-password-xyz", ip=f"198.51.100.{n % 200 + 1}")
            except TooManyAttempts as e:
                return n, e.extra["retry_after"]
            except InvalidCredentials:
                n += 1
            assert n < 50
    known = burn("w@example.org")
    unknown = burn("ghost@example.org")
    assert known[0] == unknown[0] == svc.settings.lockout.max_failures
    assert 0 < known[1] <= svc.settings.lockout.base_lock_minutes * 60


def test_failed_logins_are_persisted_not_rolled_back(svc, admin):
    """Regression: the failure is recorded in a transaction that then raises; it must still be committed."""
    new_user(svc, admin, "w@example.org")
    with pytest.raises(InvalidCredentials):
        svc.login("w@example.org", "nope-nope-nope-nope", ip=IP)
    with svc.store.read() as c:
        assert c.scalar("SELECT COUNT(*) FROM login_attempts WHERE success = 0") == 1
        assert c.scalar("SELECT COUNT(*) FROM audit_log WHERE action = 'auth.login' AND outcome = 'denied'") == 1


def test_lockout_blocks_even_the_correct_password_then_expires_and_doubles(svc, admin, clock):
    new_user(svc, admin, "w@example.org")
    lo = svc.settings.lockout
    for _ in range(lo.max_failures):
        with pytest.raises(InvalidCredentials):
            svc.login("w@example.org", "wrong-password-xyz", ip=IP)
    with pytest.raises(TooManyAttempts):
        svc.login("w@example.org", STRONG, ip="198.51.100.9")            # correct password, different IP: still locked
    clock.advance(minutes=lo.base_lock_minutes, seconds=5)
    assert svc.login("w@example.org", STRONG, ip=IP).status == "ok"       # lock expired; success resets the counter
    for _ in range(lo.max_failures):
        with pytest.raises(InvalidCredentials):
            svc.login("w@example.org", "wrong-password-xyz", ip=IP)
    with pytest.raises(TooManyAttempts) as e:
        svc.login("w@example.org", STRONG, ip=IP)
    assert e.value.extra["retry_after"] <= lo.base_lock_minutes * 60


def test_ip_throttle_covers_many_accounts(tmp_path, clock):
    svc = make_service(tmp_path, clock=clock, overrides={"lockout": {"max_failures": 50, "ip_max_failures": 5}})
    with pytest.raises(TooManyAttempts):
        for i in range(10):
            try:
                svc.login(f"user{i}@example.org", "wrong-password-xyz", ip="192.0.2.1")
            except InvalidCredentials:
                pass
    svc.store.close()


def test_admin_can_unlock(svc, admin):
    r = new_user(svc, admin, "w@example.org")
    for _ in range(svc.settings.lockout.max_failures):
        with pytest.raises(InvalidCredentials):
            svc.login("w@example.org", "wrong-password-xyz", ip=IP)
    svc.unlock_user(admin, r["user"]["user_id"])
    assert svc.login("w@example.org", STRONG, ip=IP).status == "ok"


def test_disabled_and_invited_users_cannot_login(svc, admin):
    inv = new_user(svc, admin, "inv@example.org", accept=False)
    with pytest.raises(InvalidCredentials):
        svc.login("inv@example.org", STRONG, ip=IP)
    u = new_user(svc, admin, "d@example.org")
    svc.set_status(admin, u["user"]["user_id"], "disabled")
    with pytest.raises(InvalidCredentials):
        svc.login("d@example.org", STRONG, ip=IP)


def test_password_hash_upgrade_on_login(svc, admin, monkeypatch):
    from geoint.access import crypto
    new_user(svc, admin, "w@example.org")
    monkeypatch.setattr(crypto, "SCRYPT_N", 2 ** 13)
    with svc.store.read() as c:
        before = c.scalar("SELECT password_hash FROM users WHERE email = 'w@example.org'")
    svc.login("w@example.org", STRONG, ip=IP)
    with svc.store.read() as c:
        after = c.scalar("SELECT password_hash FROM users WHERE email = 'w@example.org'")
    assert before != after and after.split("$")[2] == str(2 ** 13)


# ------------------------------------------------------------------------------------------------ sessions
def test_session_lifecycle(svc, admin, clock):
    new_user(svc, admin, "w@example.org")
    out = svc.login("w@example.org", STRONG, ip=IP)
    p = svc.authenticate_session(out.session_token, ip=IP)
    assert p.label == "w@example.org" and "geoint.imagery.view" in p.permissions and "geoint.scan.run" not in p.permissions
    assert p.region_scope == "granted" and p.locations == frozenset()
    assert svc.authenticate_session("not-a-token") is None and svc.authenticate_session("") is None
    svc.logout(p)
    assert svc.authenticate_session(out.session_token) is None


def test_idle_and_absolute_expiry(svc, admin, clock):
    new_user(svc, admin, "w@example.org")
    out = svc.login("w@example.org", STRONG, ip=IP)
    assert svc.authenticate_session(out.session_token)
    clock.advance(hours=11)
    svc.invalidate_all()
    assert svc.authenticate_session(out.session_token)            # activity keeps it alive (idle < 12h)
    clock.advance(hours=13)
    svc.invalidate_all()
    assert svc.authenticate_session(out.session_token) is None     # idle timeout
    out2 = svc.login("w@example.org", STRONG, ip=IP)
    for _ in range(8):                                             # keep active; absolute lifetime is 7 days
        clock.advance(hours=23)
        svc.invalidate_all()
        svc.authenticate_session(out2.session_token)
    clock.advance(hours=23)
    svc.invalidate_all()
    assert svc.authenticate_session(out2.session_token) is None


def test_revocation_applies_immediately_despite_cache(svc, admin):
    r = new_user(svc, admin, "w@example.org")
    out = svc.login("w@example.org", STRONG, ip=IP)
    assert svc.authenticate_session(out.session_token)             # cached
    svc.set_status(admin, r["user"]["user_id"], "disabled")
    assert svc.authenticate_session(out.session_token) is None


def test_max_concurrent_sessions(tmp_path, clock):
    svc = make_service(tmp_path, clock=clock, overrides={"session": {"max_concurrent": 2}})
    svc.bootstrap_admin("r@example.org", STRONG)
    admin = login_principal(svc, "r@example.org", STRONG)
    new_user(svc, admin, "w@example.org")
    tokens = []
    for _ in range(3):
        clock.advance(seconds=1)
        tokens.append(svc.login("w@example.org", STRONG, ip=IP).session_token)
    svc.invalidate_all()
    assert svc.authenticate_session(tokens[0]) is None and svc.authenticate_session(tokens[1]) and svc.authenticate_session(tokens[2])
    svc.store.close()


def test_ip_subnet_binding(tmp_path, clock):
    svc = make_service(tmp_path, clock=clock, overrides={"session": {"bind_ip_subnet": True}})
    svc.bootstrap_admin("r@example.org", STRONG)
    admin = login_principal(svc, "r@example.org", STRONG)
    new_user(svc, admin, "w@example.org")
    out = svc.login("w@example.org", STRONG, ip="203.0.113.5")
    svc.invalidate_all()
    assert svc.authenticate_session(out.session_token, ip="203.0.113.77")       # same /24
    svc.invalidate_all()
    assert svc.authenticate_session(out.session_token, ip="198.51.100.1") is None   # different network -> revoked
    svc.invalidate_all()
    assert svc.authenticate_session(out.session_token, ip="203.0.113.5") is None
    svc.store.close()


def test_session_list_and_revoke(svc, admin):
    new_user(svc, admin, "w@example.org")
    a = svc.login("w@example.org", STRONG, ip=IP)
    b = svc.login("w@example.org", STRONG, ip="198.51.100.2")
    pa = svc.authenticate_session(a.session_token)
    sessions = svc.list_sessions(pa.subject, pa.session_hash)
    assert len(sessions) == 2 and sum(s["current"] for s in sessions) == 1
    other = next(s for s in sessions if not s["current"])
    assert svc.revoke_session_by_prefix(pa.subject, other["id"], actor=pa.actor)
    svc.invalidate_all()
    assert svc.authenticate_session(b.session_token) is None and svc.authenticate_session(a.session_token)
    assert not svc.revoke_session_by_prefix(pa.subject, "ab", actor=pa.actor)       # too-short prefix is refused


# ------------------------------------------------------------------------------------------------ passwords
def test_password_policy_blocklist_history_context(svc, admin):
    r = new_user(svc, admin, "alice.smith@example.org")
    with pytest.raises(PolicyViolation, match="at least"):
        svc.validate_new_password("Ab1!", email="a@example.org")
    for weak in ("Passwordpassword1!", "Qwertyuiop1234!", "Welcome12345678!", "Abcdefghij1234!"):
        with pytest.raises(PolicyViolation):
            svc.validate_new_password(weak, email="a@example.org")
    with pytest.raises(PolicyViolation, match="name or email"):
        svc.validate_new_password("Alice.smith-2026!!", email="alice.smith@example.org", full_name="Alice Smith")
    svc.validate_new_password("A-long-and-unusual-phrase-42", email="a@example.org")


def test_change_password_history_and_session_revocation(svc, admin):
    new_user(svc, admin, "w@example.org")
    a = svc.login("w@example.org", STRONG, ip=IP)
    b = svc.login("w@example.org", STRONG, ip="198.51.100.2")
    pa = svc.authenticate_session(a.session_token)
    with pytest.raises(InvalidCredentials):
        svc.change_password(pa, "not-the-current-password", "another-Quite-Long-Pass-9")
    with pytest.raises(PolicyViolation, match="different from your current"):
        svc.change_password(pa, STRONG, STRONG)
    svc.change_password(pa, STRONG, "another-Quite-Long-Pass-9")
    svc.invalidate_all()
    assert svc.authenticate_session(a.session_token) and svc.authenticate_session(b.session_token) is None   # others revoked
    with pytest.raises(InvalidCredentials):
        svc.login("w@example.org", STRONG, ip=IP)
    assert svc.login("w@example.org", "another-Quite-Long-Pass-9", ip=IP).status == "ok"
    with pytest.raises(PolicyViolation, match="recently"):                               # history keeps the old one blocked
        svc.change_password(svc.authenticate_session(a.session_token), "another-Quite-Long-Pass-9", STRONG)


def test_change_password_wrong_current_is_throttled(svc, admin):
    new_user(svc, admin, "w@example.org")
    p = svc.authenticate_session(svc.login("w@example.org", STRONG, ip=IP).session_token)
    with pytest.raises(TooManyAttempts):
        for _ in range(20):
            try:
                svc.change_password(p, "wrong-current-password", "another-Quite-Long-Pass-9")
            except InvalidCredentials:
                pass


def test_password_expiry_forces_change(tmp_path, clock):
    svc = make_service(tmp_path, clock=clock, overrides={"password": {"max_age_days": 30}})
    svc.bootstrap_admin("r@example.org", STRONG)
    admin = login_principal(svc, "r@example.org", STRONG)
    new_user(svc, admin, "w@example.org")
    assert svc.login("w@example.org", STRONG, ip=IP).status == "ok"
    clock.advance(days=31)
    out = svc.login("w@example.org", STRONG, ip=IP)
    assert out.status == "password_change_required"
    p = svc.authenticate_session(out.session_token)
    svc.change_password(p, STRONG, "fresh-Rotated-Password-3!")
    assert svc.authenticate_session(out.session_token).restricted is None
    svc.store.close()


# ------------------------------------------------------------------------------------------------ invites & resets
def test_invite_flow_single_use_and_expiry(svc, admin, mailer, clock):
    r = svc.create_user(admin, email="new@example.org", full_name="New Person", role_ids=["watchstander"], send_invite=True)
    assert r["email_sent"] and mailer.sent[-1]["to"] == ["new@example.org"]
    assert "access_token=" in mailer.sent[-1]["body"] and "geoint.example" in mailer.sent[-1]["body"]
    tok = r["invite_token"]
    assert r["user"]["status"] == "invited"
    with pytest.raises(PolicyViolation):
        svc.accept_invite(tok, "short")
    email = svc.accept_invite(tok, STRONG)
    assert email == "new@example.org" and svc.login("new@example.org", STRONG, ip=IP).status == "ok"
    with pytest.raises(InvalidCredentials):                              # single use
        svc.accept_invite(tok, "another-Quite-Long-Pass-9")
    r2 = svc.create_user(admin, email="late@example.org", full_name="Late", role_ids=["watchstander"], send_invite=False)
    clock.advance(hours=73)
    with pytest.raises(InvalidCredentials):
        svc.accept_invite(r2["invite_token"], STRONG)
    with svc.store.read() as c:                                          # token is stored only as a hash
        assert not c.one("SELECT 1 AS x FROM one_time_tokens WHERE token_hash = ?", (r2["invite_token"],))


def test_self_service_reset_has_no_enumeration_and_is_off_by_default(svc, admin, mailer):
    new_user(svc, admin, "w@example.org")
    n = len(mailer.sent)
    svc.request_reset("w@example.org", ip=IP)
    svc.request_reset("ghost@example.org", ip=IP)
    assert len(mailer.sent) == n                                         # self_service is off by default


def test_self_service_reset_flow(tmp_path, clock, mailer):
    svc = make_service(tmp_path, clock=clock, mailer=mailer, overrides={"reset": {"self_service": True, "minutes": 30}})
    svc.bootstrap_admin("r@example.org", STRONG)
    admin = login_principal(svc, "r@example.org", STRONG)
    new_user(svc, admin, "w@example.org")
    old = svc.login("w@example.org", STRONG, ip=IP)
    n = len(mailer.sent)
    svc.request_reset("ghost@example.org", ip=IP)
    assert len(mailer.sent) == n                                          # unknown account: silent, same observable behaviour
    svc.request_reset("w@example.org", ip=IP)
    assert len(mailer.sent) == n + 1
    token = mailer.sent[-1]["body"].split("access_token=")[1].split("&")[0]
    with pytest.raises(PolicyViolation):
        svc.confirm_reset(token, "short")
    svc.confirm_reset(token, "reset-Quite-Long-Pass-5!")
    svc.invalidate_all()
    assert svc.authenticate_session(old.session_token) is None            # all sessions revoked by a reset
    assert svc.login("w@example.org", "reset-Quite-Long-Pass-5!", ip=IP).status == "ok"
    with pytest.raises(InvalidCredentials):
        svc.confirm_reset(token, "reset-Another-Long-Pass-6!")            # token single-use
    svc.store.close()


def test_admin_issued_reset(svc, admin):
    r = new_user(svc, admin, "w@example.org")
    out = svc.admin_issue_reset(admin, r["user"]["user_id"], send_email=False)
    assert out["kind"] == "reset"
    svc.confirm_reset(out["token"], "admin-Reset-Long-Pass-5!")
    assert svc.login("w@example.org", "admin-Reset-Long-Pass-5!", ip=IP).status == "ok"


# ------------------------------------------------------------------------------------------------ step-up
def test_step_up_required_then_granted_then_expires(svc, admin, clock):
    out = svc.login("root@example.org", STRONG, ip=IP)
    p = svc.authenticate_session(out.session_token)
    with pytest.raises(StepUpRequired):
        svc.require_step_up(p)
    with pytest.raises(InvalidCredentials):
        svc.step_up(p, password="wrong-password-xyz", ip=IP)
    until = svc.step_up(p, password=STRONG, ip=IP)
    assert until
    p = svc.authenticate_session(out.session_token)
    svc.require_step_up(p)
    clock.advance(minutes=svc.settings.step_up_minutes + 1)
    svc.invalidate_all()
    with pytest.raises(StepUpRequired):
        svc.require_step_up(svc.authenticate_session(out.session_token))


def test_step_up_with_the_password_for_an_ordinary_user(svc, admin):
    new_user(svc, admin, "w@example.org")
    out = svc.login("w@example.org", STRONG, ip=IP)
    p = svc.authenticate_session(out.session_token)
    with pytest.raises(InvalidCredentials):
        svc.step_up(p, password="wrong-password-xyz")
    svc.step_up(p, password=STRONG)
    svc.require_step_up(svc.authenticate_session(out.session_token))


def test_a_locked_person_shows_as_locked_to_the_administrator_until_unlocked(svc, admin):
    r = new_user(svc, admin, "w@example.org")
    uid = r["user"]["user_id"]
    assert svc.get_user(uid)["status"] == "active"
    for _ in range(svc.settings.lockout.max_failures):
        with pytest.raises(InvalidCredentials):
            svc.login("w@example.org", "wrong-password-xyz", ip=IP)
    view = svc.get_user(uid)
    assert view["status"] == "locked" and view["locked_for_seconds"] > 0
    assert [u["user_id"] for u in svc.list_users(status="locked")["items"]] == [uid]       # the "Locked" filter finds them
    assert uid not in [u["user_id"] for u in svc.list_users(status="disabled")["items"]]
    svc.unlock_user(admin, uid)
    assert svc.get_user(uid)["status"] == "active" and svc.list_users(status="locked")["total"] == 0


def test_the_ip_lock_tells_the_real_wait_not_a_fixed_five_minutes(tmp_path, clock):
    svc = make_service(tmp_path, clock=clock, overrides={"lockout": {"max_failures": 50, "ip_max_failures": 5}})
    try:
        with pytest.raises(TooManyAttempts) as e:
            for i in range(10):
                try:
                    svc.login(f"user{i}@example.org", "wrong-password-xyz", ip="192.0.2.1")
                except InvalidCredentials:
                    pass
        window = svc.settings.lockout.window_minutes * 60
        retry = e.value.extra["retry_after"]
        assert window - 30 <= retry <= window + 5                           # free again when the oldest of its failures leaves the window
        clock.advance(seconds=retry + 2)
        with pytest.raises(InvalidCredentials):                              # no longer locked: an ordinary wrong password
            svc.login("user1@example.org", "wrong-password-xyz", ip="192.0.2.1")
    finally:
        svc.store.close()


def test_changing_to_the_same_password_is_told_plainly(svc, admin):
    new_user(svc, admin, "w@example.org")
    p = login_principal(svc, "w@example.org", STRONG)
    with pytest.raises(PolicyViolation, match="different from your current"):
        svc.change_password(p, STRONG, STRONG, ip=IP)


def test_a_password_with_the_product_name_gets_its_own_reason(svc):
    with pytest.raises(PolicyViolation, match="name of this product"):
        svc.validate_new_password(f"{str(svc.app_name).lower()}-Tundra-8472!", email="someone@example.org", full_name="Some One")


@pytest.mark.parametrize("password,missing", [
    ("onlylowercaseletters", ["uppercase", "number", "symbol"]),
    ("NoNumberOrSymbolHere", ["number", "symbol"]),
    ("NoSymbolButNumber123", ["symbol"]),
    ("no-upper-case-9999-x", ["uppercase"]),
    ("NO-LOWER-CASE-9999-X", ["lowercase"]),
])
def test_a_new_password_needs_upper_lower_number_and_symbol(svc, password, missing):
    with pytest.raises(PolicyViolation) as e:
        svc.validate_new_password(password, email="someone@example.org", full_name="Some One")
    assert all(word in str(e.value) for word in missing) and "must also contain" in str(e.value)
    svc.validate_new_password(STRONG, email="someone@example.org", full_name="Some One")           # a full password passes


def test_the_complexity_rule_applies_to_every_way_a_password_is_set(svc, admin):
    with pytest.raises(PolicyViolation, match="uppercase"):
        svc.create_user(admin, email="p@example.org", full_name="P", role_ids=["watchstander"], send_invite=False, password="nouppercase-but-9-and-!")
    r = new_user(svc, admin, "w@example.org")
    pr = svc.authenticate_session(svc.login("w@example.org", STRONG, ip=IP).session_token)
    with pytest.raises(PolicyViolation, match="symbol"):
        svc.change_password(pr, STRONG, "NoSymbolButNumber123")
    out = svc.admin_issue_reset(admin, r["user"]["user_id"], send_email=False)
    with pytest.raises(PolicyViolation, match="number"):
        svc.confirm_reset(out["token"], "NoNumberOrSymbolHere!")
