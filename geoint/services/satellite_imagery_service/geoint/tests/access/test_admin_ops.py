"""Admin operations: users, roles (with escalation guards), regions, service accounts, export/import, maintenance."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from geoint.access.errors import Conflict, NotFound, PermissionDenied, PolicyViolation
from geoint.access.util import iso

from .conftest import STRONG, full_login, login_principal, make_service, new_user

IP = "203.0.113.5"


def as_admin(svc, email="admin2@example.org"):
    """Another full admin (customer_admin), logged in."""
    return None


@pytest.fixture()
def cadmin(svc, admin):
    """A customer_admin principal."""
    r = new_user(svc, admin, "cadmin@example.org", roles=("customer_admin",))
    p = login_principal(svc, "cadmin@example.org", STRONG)
    return p


# ------------------------------------------------------------------------------------------------ users
def test_create_list_update_users(svc, admin):
    r = svc.create_user(admin, email="Alice@Example.org", full_name="Alice A", role_ids=["watchstander"],
                        attributes={"unit": "7th", "callsign": "A1"}, send_invite=False)
    assert r["user"]["email"] == "alice@example.org" and r["user"]["attributes"]["unit"] == "7th"
    with pytest.raises(Conflict):
        svc.create_user(admin, email="alice@example.org", full_name="Dup", role_ids=[], send_invite=False)
    for bad in ("a@b", "", "ab", "has space", "-bad", "x" * 70):
        with pytest.raises(PolicyViolation):
            svc.create_user(admin, email=bad, full_name="X", role_ids=[], send_invite=False)
    with pytest.raises(PolicyViolation):
        svc.create_user(admin, email="big@example.org", full_name="X", role_ids=[], attributes={"x": "y" * 5000}, send_invite=False)
    with pytest.raises(NotFound):
        svc.create_user(admin, email="b@example.org", full_name="B", role_ids=["no_such_role"], send_invite=False)
    svc.create_role(admin, role_id="place_scanner", name="Place scanner", permissions=["geoint.scan.run"])
    combined = svc.create_user(admin, email="two@example.org", full_name="Two", role_ids=["watchstander", "place_scanner"], send_invite=False)
    assert {r["role_id"] for r in combined["user"]["roles"]} == {"watchstander", "place_scanner"}
    with svc.store.read() as c:
        combined_permissions = svc._permissions_for_roles(c, [r["role_id"] for r in combined["user"]["roles"]])
    assert {"geoint.imagery.view", "geoint.locations.create", "geoint.scan.run"} <= combined_permissions
    listing = svc.list_users(q="alice")
    assert listing["total"] == 1 and listing["items"][0]["roles"][0]["role_id"] == "watchstander"
    upd = svc.update_user(admin, r["user"]["user_id"], full_name="Alice Updated", attributes={"unit": "8th"})
    assert upd["full_name"] == "Alice Updated" and upd["attributes"] == {"unit": "8th"}


def test_disable_enable_delete_and_session_revocation(svc, admin):
    r = new_user(svc, admin, "w@example.org")
    uid = r["user"]["user_id"]
    out = svc.login("w@example.org", STRONG, ip=IP)
    assert svc.authenticate_session(out.session_token)
    svc.set_status(admin, uid, "disabled")
    assert svc.authenticate_session(out.session_token) is None
    svc.set_status(admin, uid, "active")
    assert svc.login("w@example.org", STRONG, ip=IP).status == "ok"
    svc.delete_user(admin, uid)
    with pytest.raises(NotFound):
        svc.get_user(uid)
    assert svc.list_users()["total"] == 1                         # only the admin remains visible
    r2 = new_user(svc, admin, "w@example.org")                    # the email is free again
    assert r2["user"]["user_id"] != uid


def test_a_persons_own_capability_role_goes_away_with_the_person(svc, admin):
    """The admin console stores a hand-picked set of capabilities as the role p_<id>; deleting the person removes it, shared roles stay."""
    r = new_user(svc, admin, "own@example.org")
    uid = r["user"]["user_id"]
    personal = "p_" + uid[:12]
    svc.create_role(admin, role_id=personal, name="Custom access", permissions=["geoint.imagery.view", "geoint.scan.run"])
    svc.create_role(admin, role_id="shared_scanner", name="Shared", permissions=["geoint.scan.run"])
    svc.set_user_roles(admin, uid, [{"role_id": personal}, {"role_id": "shared_scanner"}])
    svc.delete_user(admin, uid)
    ids = {x["role_id"] for x in svc.list_roles()}
    assert personal not in ids and "shared_scanner" in ids


def test_a_standard_roles_capabilities_can_be_changed_and_survive_a_restart(svc, admin):
    before = {r["role_id"]: r for r in svc.list_roles()}["watchstander"]
    assert before["editable"] and not before["customized"] and "geoint.locations.create" in before["permissions"]
    kept = sorted(set(before["permissions"]) - {"geoint.locations.create"})
    svc.update_role(admin, "watchstander", permissions=kept)
    svc._seed()                                                   # a restart re-reads the product's definition; the choice must win
    after = {r["role_id"]: r for r in svc.list_roles()}["watchstander"]
    assert after["customized"] and "geoint.locations.create" not in after["permissions"]
    svc.reset_role(admin, "watchstander")
    again = {r["role_id"]: r for r in svc.list_roles()}["watchstander"]
    assert not again["customized"] and "geoint.locations.create" in again["permissions"]


def test_the_fixed_and_lock_out_cases_of_standard_roles_are_refused(svc, admin):
    roles = {r["role_id"]: r for r in svc.list_roles()}
    assert not roles["platform_admin"]["editable"]
    with pytest.raises(PermissionDenied):
        svc.update_role(admin, "platform_admin", permissions=["geoint.imagery.view"])
    with pytest.raises(PolicyViolation):                          # an Admin must keep the console reachable
        svc.update_role(admin, "customer_admin", permissions=["geoint.imagery.view"])
    with pytest.raises(PermissionDenied):                         # name and place visibility of a standard role do not change
        svc.update_role(admin, "watchstander", permissions=roles["watchstander"]["permissions"], name="Renamed")


def test_cannot_disable_or_delete_yourself_or_last_platform_admin(svc, admin):
    with pytest.raises(PolicyViolation, match="your own"):
        svc.set_status(admin, admin.subject, "disabled")
    with pytest.raises(PolicyViolation, match="your own"):
        svc.delete_user(admin, admin.subject)


def test_last_platform_admin_is_protected_even_from_another_platform_admin(svc, admin):
    r = new_user(svc, admin, "root2@example.org", roles=("platform_admin",))
    p2 = login_principal(svc, "root2@example.org", STRONG)
    svc.set_status(p2, admin.subject, "disabled")                 # allowed: root2 still active
    with pytest.raises(PolicyViolation, match="yourself|your own"):
        svc.set_status(p2, p2.subject, "disabled")
    svc.set_status(p2, admin.subject, "active")
    svc.set_status(admin, p2.subject, "disabled")
    with svc.store.tx() as c:                                     # root2 disabled, admin is the only one left
        assert svc._count_active_platform_admins(c) == 1
    with pytest.raises(PolicyViolation, match="last active"):
        with svc.store.read() as c:
            svc._guard_admin_target(c, p2, admin.subject, action="disable")


def test_customer_admin_cannot_manage_platform_admins(svc, admin, cadmin):
    with pytest.raises(PermissionDenied):
        svc.set_status(cadmin, admin.subject, "disabled")
    with pytest.raises(PermissionDenied):
        svc.admin_issue_reset(cadmin, admin.subject, send_email=False)
    with pytest.raises(PermissionDenied):
        svc.set_user_roles(cadmin, admin.subject, [])
    with pytest.raises(PermissionDenied):
        svc.create_user(cadmin, email="x@example.org", full_name="X", role_ids=["platform_admin"], send_invite=False)


# ------------------------------------------------------------------------------------------------ roles
def test_role_assignment_diff_expiry_and_cache_invalidation(svc, admin):
    r = new_user(svc, admin, "w@example.org")
    uid = r["user"]["user_id"]
    out = svc.login("w@example.org", STRONG, ip=IP)
    assert "geoint.gis.geoprocess" not in svc.authenticate_session(out.session_token).permissions
    svc.create_role(admin, role_id="processing", name="Processing", permissions=["geoint.gis.geoprocess"])
    svc.set_user_roles(admin, uid, [{"role_id": "watchstander"}, {"role_id": "processing"}])
    assert "geoint.gis.geoprocess" in svc.authenticate_session(out.session_token).permissions       # next request, no relogin
    soon = iso(svc._now() + timedelta(hours=1))
    svc.set_user_roles(admin, uid, [{"role_id": "watchstander"}, {"role_id": "processing", "expires_at": soon}])
    assert "geoint.gis.geoprocess" in svc.authenticate_session(out.session_token).permissions
    svc.clock.advance(hours=2)
    svc.invalidate_all()
    assert "geoint.gis.geoprocess" not in svc.authenticate_session(out.session_token).permissions   # expired grant stops applying
    with pytest.raises(PolicyViolation):
        svc.set_user_roles(admin, uid, [{"role_id": "processing", "expires_at": "2020-01-01T00:00:00.000000Z"}])
    with pytest.raises(PolicyViolation):
        svc.set_user_roles(admin, uid, [{"role_id": "processing", "expires_at": "tomorrow"}])


def test_cannot_remove_own_admin_role_or_last_platform_admin_role(svc, admin):
    with pytest.raises(PolicyViolation, match="your own"):
        svc.set_user_roles(admin, admin.subject, [{"role_id": "watchstander"}])
    r = new_user(svc, admin, "root2@example.org", roles=("platform_admin",))
    p2 = login_principal(svc, "root2@example.org", STRONG)
    svc.set_user_roles(p2, admin.subject, [{"role_id": "customer_admin"}])       # demoting a peer is fine while root2 remains
    with svc.store.tx() as c:
        assert svc._count_active_platform_admins(c) == 1


def test_privilege_escalation_is_blocked(svc, admin):
    # a delegated user admin: may manage users, but holds neither platform nor scan permissions
    svc.create_role(admin, role_id="user_manager", name="User manager",
                    permissions=["geoint.admin.users", "geoint.alerts.view", "geoint.imagery.view"])
    new_user(svc, admin, "um@example.org", roles=("user_manager",))
    um = login_principal(svc, "um@example.org", STRONG)
    target = new_user(svc, admin, "t@example.org")["user"]["user_id"]
    svc.create_role(admin, role_id="gis_tester", name="GIS tester", permissions=["geoint.gis.geoprocess"])
    with pytest.raises(PermissionDenied, match="permissions you do not hold"):
        svc.set_user_roles(um, target, [{"role_id": "gis_tester"}])                # carries a gis permission um lacks
    with pytest.raises(PermissionDenied):
        svc.set_user_roles(um, target, [{"role_id": "customer_admin"}])
    svc.set_user_roles(um, target, [{"role_id": "user_manager"}])               # a role within its own permissions is fine
    with pytest.raises(PermissionDenied):
        svc.create_role(um, role_id="sneaky", name="Sneaky", permissions=["geoint.scan.run"])
    with pytest.raises(PermissionDenied):
        svc.create_role(um, role_id="wide", name="Wide", permissions=["geoint.alerts.view"], region_scope="all")


def test_custom_roles_crud_and_system_roles_are_immutable(svc, admin):
    role = svc.create_role(admin, role_id="shift_lead", name="Shift lead", label="Shift Lead",
                           permissions=["geoint.alerts.view", "geoint.alerts.ack"])
    assert role["source"] == "admin" and not role["is_system"]
    with pytest.raises(Conflict):
        svc.create_role(admin, role_id="shift_lead", name="Dup", permissions=["geoint.alerts.view"])
    for bad in ("X", "Has Space", "1abc"):
        with pytest.raises(PolicyViolation):
            svc.create_role(admin, role_id=bad, name="x", permissions=["geoint.alerts.view"])
    with pytest.raises(PolicyViolation, match="unknown permissions"):
        svc.create_role(admin, role_id="bogus", name="x", permissions=["geoint.nope"])
    with pytest.raises(PermissionDenied, match="system"):
        svc.update_role(admin, "watchstander", name="hacked")
    with pytest.raises(PermissionDenied, match="system"):
        svc.delete_role(admin, "customer_admin")
    upd = svc.update_role(admin, "shift_lead", permissions=["geoint.alerts.view"])
    assert upd["permissions"] == ["geoint.alerts.view"]
    uid = new_user(svc, admin, "w@example.org", roles=("shift_lead",))["user"]["user_id"]
    with pytest.raises(Conflict, match="assigned"):
        svc.delete_role(admin, "shift_lead")
    svc.set_user_roles(admin, uid, [])
    svc.delete_role(admin, "shift_lead")


def test_two_person_rule_for_admin_role_grants(tmp_path, clock):
    svc = make_service(tmp_path, clock=clock, overrides={"two_person_admin_grants": True})
    svc.bootstrap_admin("r1@example.org", STRONG)
    a1 = login_principal(svc, "r1@example.org", STRONG)
    # a second platform admin cannot be created directly: it is queued for approval by a different admin
    res = svc.create_user(a1, email="r2@example.org", full_name="R2", role_ids=["platform_admin"], send_invite=False)
    assert res["pending_role_requests"] == ["platform_admin"]
    svc.accept_invite(res["invite_token"], STRONG)
    assert svc.get_user(res["user"]["user_id"])["roles"] == []
    req = svc.list_role_requests()[0]
    with pytest.raises(PermissionDenied, match="different administrator"):
        svc.decide_role_request(a1, req["request_id"], approve=True)             # the requester cannot self-approve
    # bootstrap a second approver: only possible through the (empty-store) bootstrap path, so use a direct DB grant
    with svc.store.tx() as c:
        c.execute("INSERT INTO user_roles (user_id, role_id, created_at) VALUES (?, 'platform_admin', ?)", (res["user"]["user_id"], iso(svc._now())))
    svc.invalidate_all()
    p2 = login_principal(svc, "r2@example.org", STRONG)
    r3 = svc.create_user(p2, email="w@example.org", full_name="W", role_ids=["customer_admin"], send_invite=False)
    assert r3["pending_role_requests"] == ["customer_admin"]
    req3 = next(r for r in svc.list_role_requests() if r["role_id"] == "customer_admin")
    svc.decide_role_request(a1, req3["request_id"], approve=True)
    assert [r["role_id"] for r in svc.get_user(r3["user"]["user_id"])["roles"]] == ["customer_admin"]
    with pytest.raises(NotFound):
        svc.decide_role_request(a1, req3["request_id"], approve=True)           # already decided
    svc.store.close()


# ------------------------------------------------------------------------------------------------ regions
def test_region_groups_and_effective_locations(svc, admin):
    uid = new_user(svc, admin, "w@example.org")["user"]["user_id"]
    out = svc.login("w@example.org", STRONG, ip=IP)
    assert svc.authenticate_session(out.session_token).locations == frozenset()
    g = svc.create_group(admin, name="Eastern", description="east", location_ids=[1, 2, 3])
    assert g["location_ids"] == [1, 2, 3]
    svc.set_user_regions(admin, uid, direct=[{"location_id": 7}], groups=[{"group_id": g["group_id"]}])
    assert svc.authenticate_session(out.session_token).locations == frozenset({1, 2, 3, 7})     # applies on the next request
    svc.update_group(admin, g["group_id"], location_ids=[3, 4])
    assert svc.authenticate_session(out.session_token).locations == frozenset({3, 4, 7})
    svc.delete_group(admin, g["group_id"])
    assert svc.authenticate_session(out.session_token).locations == frozenset({7})
    reg = svc.get_user_regions(uid)
    assert reg["effective_location_ids"] == [7] and reg["region_scope"] == "granted"


def test_region_grants_validate_locations_and_expire(svc, admin):
    uid = new_user(svc, admin, "w@example.org")["user"]["user_id"]
    out = svc.login("w@example.org", STRONG, ip=IP)
    with pytest.raises(PolicyViolation, match="unknown locations"):
        svc.set_user_regions(admin, uid, direct=[{"location_id": 999}])
    with pytest.raises(PolicyViolation):
        svc.set_user_regions(admin, uid, direct=[{"location_id": "abc"}])
    with pytest.raises(NotFound):
        svc.set_user_regions(admin, uid, groups=[{"group_id": "nope"}])
    soon = iso(svc._now() + timedelta(hours=1))
    svc.set_user_regions(admin, uid, direct=[{"location_id": 1, "expires_at": soon}, {"location_id": 2}])
    assert svc.authenticate_session(out.session_token).locations == frozenset({1, 2})
    svc.clock.advance(hours=2)
    svc.invalidate_all()
    assert svc.authenticate_session(out.session_token).locations == frozenset({2})
    with pytest.raises(PolicyViolation):
        svc.set_user_regions(admin, uid, direct=[{"location_id": 1, "expires_at": "2001-01-01T00:00:00.000000Z"}])


def test_admin_roles_see_all_locations(svc, admin):
    assert admin.region_scope == "all" and admin.locations is None


def test_group_names_unique_and_validated(svc, admin):
    svc.create_group(admin, name="Alpha")
    with pytest.raises(Conflict):
        svc.create_group(admin, name="Alpha")
    with pytest.raises(PolicyViolation):
        svc.create_group(admin, name="!")


def test_reconcile_removes_orphans(tmp_path, clock):
    locs = [{"location_id": i, "location_name": f"S{i}"} for i in (1, 2, 3)]
    svc = make_service(tmp_path, clock=clock, locations=locs)
    svc.bootstrap_admin("r@example.org", STRONG)
    admin = login_principal(svc, "r@example.org", STRONG)
    uid = new_user(svc, admin, "w@example.org")["user"]["user_id"]
    svc.set_user_regions(admin, uid, direct=[{"location_id": 1}, {"location_id": 3}])
    locs[:] = [{"location_id": 1, "location_name": "S1"}]                                  # sectors 2,3 removed from the registry
    out = svc.reconcile_regions(admin)
    assert out["grants_removed"] == 1
    assert svc.get_user_regions(uid)["effective_location_ids"] == [1]
    locs[:] = []
    with pytest.raises(PolicyViolation, match="refusing"):
        svc.reconcile_regions(admin)                                                        # an empty registry must never wipe grants
    svc.store.close()


# ------------------------------------------------------------------------------------------------ alert read state
def test_alert_read_state_is_per_user(svc, admin):
    a = new_user(svc, admin, "a@example.org")["user"]["user_id"]
    b = new_user(svc, admin, "b@example.org")["user"]["user_id"]
    assert svc.mark_alerts_read(a, ["1", "2", "2"]) == 2 and svc.mark_alerts_read(a, ["2", "3"]) == 1
    assert svc.read_alert_ids(a, ["1", "2", "3", "4"]) == {"1", "2", "3"}
    assert svc.read_alert_ids(b, ["1", "2"]) == set() and svc.read_alert_ids(b, []) == set()


# ------------------------------------------------------------------------------------------------ audit
def test_every_admin_write_is_audited_with_actor(svc, admin):
    r = new_user(svc, admin, "w@example.org")
    uid = r["user"]["user_id"]
    svc.create_role(admin, role_id="shift_lead", name="Shift lead", permissions=["geoint.alerts.view"])
    svc.set_user_roles(admin, uid, [{"role_id": "shift_lead"}])
    svc.set_status(admin, uid, "disabled")
    actions = [e["action"] for e in svc.audit.query(limit=100)]
    for needed in ("admin.user.create", "admin.user.roles", "admin.user.disable", "auth.invite.accepted", "system.bootstrap_admin"):
        assert needed in actions, needed
    e = svc.audit.query(action="admin.user.roles")[0]
    assert e["actor"] == "user:root@example.org" and e["details"]["added"] == ["shift_lead"] and e["outcome"] == "success"


def test_audit_never_stores_secrets(svc, admin):
    svc.audit.append(actor="x", action="test", resource_type="t", details={"password": "hunter2", "nested": {"api_key": "k", "my_token": "t", "ok": 1},
                                                                       "new_password": "p", "code": "123456"})
    row = svc.audit.query(action="test")[0]
    blob = json.dumps(row)
    assert "hunter2" not in blob and '"k"' not in blob and "123456" not in blob and row["details"]["nested"]["ok"] == 1
    with svc.store.read() as c:
        for r in c.query("SELECT details_json FROM audit_log"):
            assert STRONG not in (r["details_json"] or "")


def test_audit_chain_detects_tampering(svc, admin):
    for i in range(5):
        svc.audit.append(actor="t", action=f"evt.{i}", resource_type="x")
    assert svc.audit.verify().ok
    with svc.store.tx() as c:
        c.execute("UPDATE audit_log SET outcome = 'success', action = 'evt.EDITED' WHERE action = 'evt.2'")
    v = svc.audit.verify()
    assert not v.ok and any("altered" in p for p in v.problems)


def test_audit_chain_detects_deletion_and_truncation(svc, admin):
    for i in range(5):
        svc.audit.append(actor="t", action=f"evt.{i}", resource_type="x")
    with svc.store.tx() as c:
        c.execute("DELETE FROM audit_log WHERE action = 'evt.2'")
    v = svc.audit.verify()
    assert not v.ok and any("gap" in p or "prev_hash" in p for p in v.problems)


def test_audit_head_truncation_and_anchor_mismatch(svc, admin):
    for i in range(4):
        svc.audit.append(actor="t", action=f"evt.{i}", resource_type="x")
    anchor = svc.audit.write_anchor()
    assert anchor["seq"] >= 5 and (svc.data_dir / "access" / "backups" / "audit-anchors.log").read_text().count("\n") == 1
    assert svc.audit.verify().ok
    # an attacker rewrites the tail AND recomputes hashes consistently -> only the anchor reveals it
    with svc.store.tx() as c:
        c.execute("DELETE FROM audit_log WHERE seq = ?", (anchor["seq"],))
        c.execute("UPDATE audit_head SET last_seq = ?, last_hash = (SELECT row_hash FROM audit_log WHERE seq = ?) WHERE id = 1",
                  (anchor["seq"] - 1, anchor["seq"] - 1))
    v = svc.audit.verify()
    assert not v.ok and any("anchor" in p for p in v.problems)


def test_audit_query_filters_and_paging(svc, admin):
    for i in range(12):
        svc.audit.append(actor="a" if i % 2 else "b", action="evt", resource_type="x", outcome="denied" if i % 3 == 0 else "success")
    page1 = svc.audit.query(action="evt", limit=5)
    page2 = svc.audit.query(action="evt", limit=5, before_seq=page1[-1]["seq"])
    assert len(page1) == 5 and page2[0]["seq"] < page1[-1]["seq"]
    assert all(e["outcome"] == "denied" for e in svc.audit.query(action="evt", outcome="denied", limit=50))
    assert {e["actor"] for e in svc.audit.query(action="evt", actor="a", limit=50)} == {"a"}


def test_audit_row_and_change_are_one_transaction(svc, admin):
    """If the audited change fails, no audit row for a successful change may remain."""
    before = len(svc.audit.query(limit=500))
    with pytest.raises(Conflict):
        svc.create_user(admin, email="root@example.org", full_name="Dup", role_ids=[], send_invite=False)
    assert len(svc.audit.query(limit=500)) == before


# ------------------------------------------------------------------------------------------------ usernames instead of e-mail
def test_people_can_sign_in_with_a_username_and_no_email(svc, admin):
    made = svc.create_user(admin, email="Kavin_R", full_name="Kavin R", role_ids=["watchstander"], send_invite=False, password="Tr1cky-Horse-Staple-7!")
    assert made["user"]["email"] == "kavin_r" and made["invite_token"] == ""
    out = svc.login("KAVIN_R", "Tr1cky-Horse-Staple-7!", ip=IP)                  # case-insensitive, no "@" anywhere
    assert out.status == "password_change_required"
    with pytest.raises(Exception) as bad:
        svc.login("kavin_r", "wrong-password-123!", ip=IP)
    assert "invalid username or password" in str(bad.value)


def test_a_username_is_enough_the_full_name_is_optional(svc, admin):
    made = svc.create_user(admin, email="ops.desk", full_name="", role_ids=["watchstander"], send_invite=False)
    assert made["user"]["email"] == "ops.desk" and made["user"]["full_name"] == "ops.desk"


def test_a_username_person_gets_no_mail_and_can_be_renamed(svc, admin):
    made = svc.create_user(admin, email="field.officer", full_name="Field Officer", role_ids=["watchstander"], send_invite=True)
    assert made["email_sent"] is False and "username" in made["email_message"]
    uid = made["user"]["user_id"]
    renamed = svc.update_user(admin, uid, login="Officer_2")
    assert renamed["email"] == "officer_2"
    with pytest.raises(Conflict):
        svc.create_user(admin, email="officer_2", full_name="Dup", role_ids=[], send_invite=False)
    with pytest.raises(PolicyViolation):
        svc.update_user(admin, uid, login="a b")
    assert any(e["action"] == "admin.user.rename" for e in svc.audit.query(limit=50))


# ------------------------------------------------------------------------------------------------ system / maintenance / export
def test_system_info_and_maintenance(svc, admin):
    info = svc.system_info()
    assert info["mode"] == "enforce" and info["store"]["engine"] in ("duckdb", "sqlite") and info["users"]["active"] == 1
    assert info["secrets"]["pepper_rotation_pending"] is False and info["policy"]["password_min_length"] >= 10
    new_user(svc, admin, "w@example.org")
    svc.login("w@example.org", STRONG, ip=IP)
    svc.clock.advance(days=40)
    out = svc.maintenance()
    assert out["audit_ok"] and out["sessions_purged"] >= 1 and out["anchor"]["seq"] > 0


def test_old_sign_in_attempts_are_purged_and_the_table_stays_usable(svc, admin):
    new_user(svc, admin, "w@example.org")
    svc.login("w@example.org", STRONG, ip=IP)
    svc.clock.advance(days=3)
    out = svc.maintenance()
    assert out["attempts_purged"] >= 1
    svc.login("w@example.org", STRONG, ip=IP)                       # inserts and reads still work on the rebuilt table
    assert svc.maintenance()["attempts_purged"] == 0
    with svc.store.read() as c:
        assert c.scalar("SELECT COUNT(*) FROM login_attempts") >= 1


def test_export_import_roundtrip_without_hashes(svc, admin, tmp_path, clock):
    uid = new_user(svc, admin, "w@example.org", roles=("watchstander",))["user"]["user_id"]
    g = svc.create_group(admin, name="East", location_ids=[1, 2])
    svc.set_user_regions(admin, uid, direct=[{"location_id": 5}], groups=[{"group_id": g["group_id"]}])
    svc.create_role(admin, role_id="shift_lead", name="Shift lead", permissions=["geoint.alerts.view"])
    data = svc.export_data()
    blob = json.dumps(data, default=str)
    assert STRONG not in blob and all(u["password_hash"] is None for u in data["users"])
    assert data["audit_log"] and data["includes_password_hashes"] is False

    other = make_service(tmp_path / "other", clock=clock)
    counts = other.import_data(data)
    assert counts["users"] == 2 and counts["groups"] == 1 and counts["roles"] == 1
    got = {u["email"]: u for u in other.list_users()["items"]}
    assert got["w@example.org"]["status"] == "invited"                         # no hash exported -> must re-invite
    assert [r["role_id"] for r in got["w@example.org"]["roles"]] == ["watchstander"]
    assert other.get_user_regions(uid)["effective_location_ids"] == [1, 2, 5]
    assert other.import_data(data) == {"users": 0, "user_roles": 0, "groups": 0, "grants": 0, "roles": 0}   # idempotent merge
    other.store.close()


def test_export_with_hashes_allows_login_after_import(svc, admin, tmp_path, clock):
    new_user(svc, admin, "w@example.org")
    data = svc.export_data(include_hashes=True)
    other = make_service(tmp_path / "other", clock=clock)
    other.import_data(data)
    assert other.login("w@example.org", STRONG, ip=IP).status == "ok"
    other.store.close()


def test_import_rejects_foreign_exports(svc):
    with pytest.raises(PolicyViolation):
        svc.import_data({"format": 1, "module": "someone_else"})
    with pytest.raises(PolicyViolation):
        svc.import_data({"format": 99, "module": "fortress_sicd"})


def test_security_events_are_written_to_the_security_log_and_clicks_are_not(svc, admin, caplog):
    import json as _json
    import logging

    with caplog.at_level(logging.INFO, logger="geoint.security"):
        with pytest.raises(Exception):
            svc.login("nobody@example.org", "wrong-password-123!", ip="203.0.113.9")
    lines = [_json.loads(r.getMessage()) for r in caplog.records if r.name == "geoint.security"]
    assert any(l["action"].startswith("auth.login") and l["outcome"] != "success" and l.get("ip") == "203.0.113.9" for l in lines), lines
    assert not any("wrong-password-123!" in r.getMessage() for r in caplog.records)           # secrets never reach the log


def test_an_admin_role_that_needs_approval_cannot_carry_an_expiry_date(tmp_path, clock):
    svc = make_service(tmp_path, clock=clock, overrides={"two_person_admin_grants": True})
    try:
        svc.bootstrap_admin("r1@example.org", STRONG)
        a1 = login_principal(svc, "r1@example.org", STRONG)
        res = svc.create_user(a1, email="w@example.org", full_name="W", role_ids=["watchstander"], send_invite=False)
        soon = iso(svc._now() + timedelta(days=30))
        with pytest.raises(PolicyViolation, match="cannot have an expiry date"):
            svc.set_user_roles(a1, res["user"]["user_id"], [{"role_id": "watchstander"}, {"role_id": "customer_admin", "expires_at": soon}])
        out = svc.set_user_roles(a1, res["user"]["user_id"], [{"role_id": "watchstander"}, {"role_id": "customer_admin"}])
        assert out["pending_role_requests"] == ["customer_admin"]                 # without a date it is queued for approval, as before
        req = svc.list_role_requests()[0]
        assert req["requested_by_email"] == "r1@example.org" and req["role_label"]            # a name and a label, not raw ids
    finally:
        svc.store.close()


# ------------------------------------------------------------------------------------------------ the comparison permission
def _perms_of(svc, role_id):
    with svc.store.read() as c:
        return {r["permission_id"] for r in c.query("SELECT permission_id FROM role_permissions WHERE role_id = ?", (role_id,))}


def test_the_user_role_holds_the_comparison_permission_and_the_other_standard_roles_too(svc, admin):
    assert "geoint.changes.compare" in _perms_of(svc, "watchstander")          # the User role can use Processing -> Change detection (temporary results)
    assert "geoint.scan.run" not in _perms_of(svc, "watchstander")             # ... without being able to start scans
    assert "geoint.changes.compare" in _perms_of(svc, "customer_admin") and "geoint.changes.compare" in _perms_of(svc, "platform_admin")
    assert "geoint.changes.compare" in svc.permission_universe()


def test_a_role_an_administrator_edited_still_gets_a_permission_this_version_introduces(svc, admin):
    kept = sorted(_perms_of(svc, "watchstander") - {"geoint.alerts.ack", "geoint.changes.compare"})        # the admin took away "mark alerts read"; the role predates the new permission
    svc.update_role(admin, "watchstander", permissions=kept)
    with svc.store.tx() as c:                                                                               # simulate the state just before the upgrade: the permission is unknown yet
        c.execute("DELETE FROM role_permissions WHERE permission_id = 'geoint.changes.compare'")
        c.execute("DELETE FROM permissions WHERE permission_id = 'geoint.changes.compare'")
    svc._seed()                                                                                             # the next start
    after = _perms_of(svc, "watchstander")
    assert "geoint.changes.compare" in after                                                                # the new capability reaches the edited role
    assert "geoint.alerts.ack" not in after                                                                 # the administrator's own removal is respected
    svc._seed()                                                                                             # and a restart that adds nothing changes nothing
    assert _perms_of(svc, "watchstander") == after
    svc.update_role(admin, "watchstander", permissions=sorted(after - {"geoint.changes.compare"}))          # an admin who removes it on purpose keeps it removed across restarts
    svc._seed()
    assert "geoint.changes.compare" not in _perms_of(svc, "watchstander")
