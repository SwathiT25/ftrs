"""Moving a module's access data between stores keeps logins and the audit chain intact."""
from __future__ import annotations

import os

import pytest

from geoint.access.db import Store
from geoint.access.errors import ConfigurationError
from geoint.access.migrate import copy_store

from .conftest import STRONG, make_service, make_store, pg_isolated_dsn

IP = "198.51.100.7"


def _populate(svc):
    admin = svc.bootstrap_admin("root@example.org", STRONG)
    return admin


def _destinations(tmp_path):
    yield Store("sqlite", path=tmp_path / "dst" / "a.sqlite")
    yield Store("duckdb", path=tmp_path / "dst" / "a.duckdb")
    if os.environ.get("GEOINT_TEST_PG_DSN"):
        yield Store("postgres", dsn=pg_isolated_dsn())


def test_copy_preserves_logins_roles_and_audit_chain(tmp_path):
    src_svc = make_service(tmp_path / "src", store=make_store(tmp_path / "src", "duckdb"))
    admin_user = src_svc.bootstrap_admin("root@example.org", STRONG)
    with src_svc.store.read() as c:
        before_audit = c.scalar("SELECT COUNT(*) FROM audit_log")
        before_roles = c.scalar("SELECT COUNT(*) FROM roles")
    assert before_audit >= 1
    for dst in _destinations(tmp_path):
        counts = copy_store(src_svc.store, dst)
        assert counts["users"] == 1 and counts["audit_log"] == before_audit and counts["roles"] == before_roles
        # a service on the destination authenticates the same user with the same pepper, and the chain verifies
        dst_svc = make_service(tmp_path / f"svc-{dst.engine}", store=dst)
        out = dst_svc.login("root@example.org", STRONG, ip=IP)
        assert out.session_token or getattr(out, "challenge", None) or getattr(out, "restricted", None) is not None
        assert dst_svc.audit.verify().ok


def test_copy_refuses_a_populated_destination(tmp_path):
    a = make_service(tmp_path / "a", store=make_store(tmp_path / "a", "duckdb"))
    a.bootstrap_admin("root@example.org", STRONG)
    b = make_service(tmp_path / "b", store=make_store(tmp_path / "b", "duckdb"))
    b.bootstrap_admin("other@example.org", STRONG)
    with pytest.raises(ConfigurationError, match="not empty"):
        copy_store(a.store, b.store)
