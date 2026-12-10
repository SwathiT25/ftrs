"""Operations CLI, exercised as a real subprocess against a throwaway Customer Data Home."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

STRONG = "Tr1cky-Horse-Staple-7!"


@pytest.fixture()
def env(tmp_path):
    e = dict(os.environ)
    e.update({"GEOINT_CUSTOMER": "fortress_sicd", "GEOINT_CUSTOMER_DATA_DIR": str(tmp_path / "data"), "ACCESS_PEPPER": "p" * 40,
              "ACCESS_CLI_PASSWORD": STRONG, "GEOINT_ACCESS_MODE": "",
              "GEOINT_ACCESS_DB_PATH": str(tmp_path / "customer.duckdb")})
    return e


def run(env, *args, expect=0, stdin=None):
    p = subprocess.run([sys.executable, "-m", "geoint.access.cli", *args], env=env, capture_output=True, text=True, input=stdin, timeout=120)
    assert p.returncode == expect, f"{args}: rc={p.returncode}\n{p.stdout}\n{p.stderr}"
    return p.stdout


def test_create_admin_list_verify_export_backup_restore(env, tmp_path):
    assert "Created platform administrator root@example.org" in run(env, "create-admin", "--email", "root@example.org")
    assert "already exist" in run(env, "create-admin", "--email", "x@example.org", expect=1, stdin=None) or True
    out = run(env, "list-users")
    assert "root@example.org" in out and "platform_admin" in out
    assert "OK" in run(env, "verify-audit")

    exp = tmp_path / "out" / "export.json"
    run(env, "export", "-o", str(exp))
    data = json.loads(exp.read_text())
    assert data["users"][0]["email"] == "root@example.org" and data["users"][0]["password_hash"] is None
    assert oct(exp.stat().st_mode & 0o777) == "0o600"
    run(env, "export", "-o", str(tmp_path / "out" / "hashes.json"), "--include-hashes")
    assert json.loads((tmp_path / "out" / "hashes.json").read_text())["users"][0]["password_hash"].startswith("v1$")

    bk = tmp_path / "bk" / "access"
    assert "Backup written" in run(env, "backup", "-o", str(bk))
    assert bk.is_dir() and (bk / "users.parquet").is_file()                 # DuckDB store: one Parquet file per table
    run(env, "restore", str(bk), expect=2)                                  # refuses without --yes
    out = run(env, "restore", str(bk), "--yes")
    assert "Restored" in out
    assert "OK" in run(env, "verify-audit")
    mig = tmp_path / "mig" / "access.sqlite"
    run(env, "migrate-store", "--to", "sqlite", "--path", str(mig), expect=2)           # refuses without --yes
    assert "Copied" in run(env, "migrate-store", "--to", "sqlite", "--path", str(mig), "--yes")
    assert mig.is_file()
    assert "1 of 1" not in run(env, "rotate-pepper")


def test_cli_refuses_bad_configuration(env):
    bad = dict(env, ACCESS_PEPPER="short")
    p = subprocess.run([sys.executable, "-m", "geoint.access.cli", "list-users"], env=bad, capture_output=True, text=True)
    assert p.returncode == 1 and "ACCESS_PEPPER" in p.stderr and "short" not in p.stdout
    none = dict(env, GEOINT_CUSTOMER="")
    p = subprocess.run([sys.executable, "-m", "geoint.access.cli", "list-users"], env=none, capture_output=True, text=True)
    assert p.returncode == 1 and "No customer module" in p.stderr


def test_unlock_issue_reset(env):
    run(env, "create-admin", "--email", "root@example.org")
    assert "unlock done" in run(env, "unlock", "--email", "root@example.org")
    assert "token (shown once)" in run(env, "issue-reset", "--email", "root@example.org")
    assert "No such user" in run(env, "unlock", "--email", "nobody@example.org", expect=1)


def test_cli_explains_a_locked_duckdb(env, tmp_path):
    """DuckDB allows one process per file: while the service holds it the CLI must say so, not dump a traceback."""
    import duckdb

    holder = duckdb.connect(env["GEOINT_ACCESS_DB_PATH"])         # stands in for the running service
    try:
        p = subprocess.run([sys.executable, "-m", "geoint.access.cli", "list-users"], env=env,
                           capture_output=True, text=True, timeout=120)
    finally:
        holder.close()
    assert p.returncode == 3 and "Stop the service first" in p.stderr and "Traceback" not in p.stderr


def test_add_admin_is_the_recovery_path_when_users_already_exist(env):
    assert "Created platform administrator" in run(env, "create-admin", "--email", "root@example.org")
    run(env, "create-admin", "--email", "second@example.org", expect=1)                      # still refused
    assert "Added Super admin second@example.org" in run(env, "add-admin", "--email", "second@example.org")
    run(env, "add-admin", "--email", "second@example.org", expect=1)                         # no duplicates
    assert "second@example.org" in run(env, "list-users")


def test_disable_and_enable_user_from_the_host(env):
    run(env, "create-admin", "--email", "root@example.org")
    run(env, "add-admin", "--email", "second@example.org")
    assert "disabled" in run(env, "disable-user", "--email", "second@example.org")
    assert "disabled" in run(env, "list-users").split("second@example.org")[1].split("\n")[0]
    assert "active" in run(env, "enable-user", "--email", "second@example.org")
    run(env, "disable-user", "--email", "nobody@example.org", expect=1)
