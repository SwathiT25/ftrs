"""Operations CLI for a module's access data (owned by the customer).

    python -m geoint.access.cli <command> [options]

Runs against the customer module selected by ``GEOINT_CUSTOMER`` and its Customer Data Home
(``GEOINT_CUSTOMER_DATA_DIR``), whatever the access mode. Secrets come from the environment exactly as for the
service (``ACCESS_PEPPER`` ...). Every state-changing command is audited as ``service:cli``.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .errors import AccessError, ConfigurationError
from .models import Principal


def _engine(*, need_secrets: bool = True):
    from ..platform.modules_loader import load_customer_runtime
    from ..sdk import set_current
    from .bootstrap import build_access_engine

    runtime = load_customer_runtime()
    set_current(runtime)
    if not runtime.active or runtime.access_policy is None:
        raise ConfigurationError("No customer module with an access policy is loaded (GEOINT_CUSTOMER)")
    engine = build_access_engine(runtime, force=True)
    engine.service.start()
    return engine


def _cli_principal(svc) -> Principal:
    return Principal(kind="service", subject="cli", label="cli", roles=frozenset({"platform_admin"}),
                     permissions=frozenset(svc.permission_universe()), region_scope="all", locations=None)


def _password(args: argparse.Namespace) -> str:
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\n")
    env = os.environ.get("ACCESS_CLI_PASSWORD")
    if env:
        return env
    first = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != first:
        raise SystemExit("Passwords do not match")
    return first


def cmd_create_admin(args) -> int:
    eng = _engine()
    pw = _password(args)
    out = eng.service.bootstrap_admin(args.email, pw, args.name or "Administrator", source="cli")
    print(f"Created platform administrator {out['email']} (id {out['user_id']}). The password must be changed at first login.")
    return 0


def cmd_add_admin(args) -> int:
    """Recovery: add a Super admin although users exist (nobody can sign in any more). Audited."""
    eng = _engine()
    pw = _password(args)
    out = eng.service.bootstrap_admin(args.email, pw, args.name or "Administrator", source="cli", allow_existing=True)
    print(f"Added Super admin {out['email']} (id {out['user_id']}). They must change the password at first sign-in.")
    return 0


def cmd_set_status(args) -> int:
    """Enable/disable an account from the host (their sessions end at once)."""
    eng = _engine()
    svc = eng.service
    with svc.store.read() as c:
        u = svc._user_by_email(c, args.email)
    if not u:
        print("No such user")
        return 1
    svc.set_status(_cli_principal(svc), u["user_id"], args.status)
    print(f"{u['email']} is now {args.status}.")
    return 0


def cmd_list_users(args) -> int:
    eng = _engine()
    for u in eng.service.list_users(limit=500)["items"]:
        roles = ",".join(r["role_id"] for r in u["roles"]) or "-"
        print(f"{u['email']:40s} {u['status']:9s} roles={roles}")
    return 0


def cmd_export(args) -> int:
    eng = _engine()
    data = eng.service.export_data(include_hashes=args.include_hashes)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
    os.chmod(out, 0o600)
    eng.service.audit.append(actor="service:cli", action="admin.export", resource_type="access", details={"include_hashes": args.include_hashes, "users": len(data["users"])})
    print(f"Exported {len(data['users'])} users, {len(data['audit_log'])} audit rows to {out} (mode 600)"
          f"{' INCLUDING PASSWORD HASHES: protect this file' if args.include_hashes else ''}")
    return 0


def cmd_import(args) -> int:
    eng = _engine()
    counts = eng.service.import_data(json.loads(Path(args.file).read_text(encoding="utf-8")), actor="service:cli")
    print("Imported:", json.dumps(counts))
    return 0


def cmd_backup(args) -> int:
    eng = _engine()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    ext = "" if eng.service.store.engine == "duckdb" else ".sqlite"   # DuckDB: a directory of per-table Parquet files
    dest = Path(args.output) if args.output else eng.service.data_dir / "access" / "backups" / f"access-{stamp}{ext}"
    eng.service.store.backup_to(dest)
    eng.service.audit.append(actor="service:cli", action="admin.backup", resource_type="access", details={"file": dest.name})
    print(f"Backup written to {dest} (mode 600). Store it OFF this host as well; it contains password hashes.")
    return 0


def cmd_restore(args) -> int:
    from .settings import parse_access_settings
    from ..platform.modules_loader import load_customer_runtime

    runtime = load_customer_runtime()
    settings = parse_access_settings(runtime.access_settings, mode_override="shadow")
    if settings.store.engine == "postgres":
        raise ConfigurationError("restore is only built in for DuckDB and SQLite; use pg_restore for PostgreSQL")
    if settings.store.engine == "duckdb":
        from .bootstrap import make_store

        src = Path(args.file)
        if not src.is_dir():
            raise ConfigurationError(f"{src} is not a DuckDB access backup directory")
        if not args.yes:
            print(f"This REPLACES the access tables with the contents of {src}. STOP the service first. Re-run with --yes to proceed.")
            return 2
        n = make_store(runtime, settings, os.environ).restore_from(src)
        print(f"Restored {n} tables. Start the service, then run `verify-audit`.")
        return 0
    target = Path(runtime.data_dir) / settings.store.path
    src = Path(args.file)
    if not src.is_file():
        raise ConfigurationError(f"{src} not found")
    if not args.yes:
        print(f"This REPLACES {target} with {src}. STOP the service first. Re-run with --yes to proceed.")
        return 2
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        keep = target.with_name(target.name + f".before-restore-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}")
        shutil.copy2(target, keep)
        print(f"Existing store saved as {keep}")
    for suffix in ("-wal", "-shm"):
        Path(str(target) + suffix).unlink(missing_ok=True)
    shutil.copy2(src, target)
    os.chmod(target, 0o600)
    print(f"Restored {target}. Start the service, then run `verify-audit`.")
    return 0


def cmd_migrate_store(args) -> int:
    """Copy this module's access data into another store (the usual case: DuckDB -> PostgreSQL)."""
    from ..platform.modules_loader import load_customer_runtime
    from .bootstrap import make_store
    from .db import Store
    from .migrate import copy_store
    from .settings import parse_access_settings

    runtime = load_customer_runtime()
    settings = parse_access_settings(runtime.access_settings, mode_override="shadow")
    src = make_store(runtime, settings, os.environ)
    if args.to == "postgres":
        dsn = (args.dsn or os.environ.get("GEOINT_ACCESS_DSN", "")).strip()
        if not dsn:
            raise ConfigurationError("give the PostgreSQL DSN with --dsn or GEOINT_ACCESS_DSN")
        dst = Store("postgres", dsn=dsn)
    else:
        if not args.path:
            raise ConfigurationError(f"--path is required for --to {args.to}")
        dst = Store(args.to, path=Path(args.path))
    if not args.yes:
        print(f"This COPIES the access data from the {src.engine} store into a new {dst.engine} store. "
              f"STOP the service first. Re-run with --yes to proceed.")
        return 2
    counts = copy_store(src, dst, progress=print)
    print(f"Copied {sum(counts.values())} rows. Switch the module's access.json store.engine to '{dst.engine}' "
          f"(PostgreSQL: set GEOINT_ACCESS_DSN), restart, then run `verify-audit`.")
    return 0


def cmd_verify_audit(args) -> int:
    eng = _engine()
    v = eng.service.audit.verify()
    print(f"Checked {v.checked} audit rows: {'OK' if v.ok else 'PROBLEMS FOUND'}")
    for p in v.problems:
        print("  -", p)
    return 0 if v.ok else 1


def cmd_purge_sessions(args) -> int:
    eng = _engine()
    svc = eng.service
    with svc.store.tx() as c:
        n = c.execute("UPDATE sessions SET revoked_at = ?, revoked_reason = 'purged_by_cli' WHERE revoked_at IS NULL", (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),))
        svc._audit(c, "admin.sessions.purge_all", "session", None, actor="service:cli", details={"count": n})
    print(f"Revoked {n} sessions.")
    return 0


def cmd_system_info(args) -> int:
    print(json.dumps(_engine().service.system_info(), indent=1, default=str))
    return 0


def cmd_rotate_pepper(args) -> int:
    eng = _engine()
    svc = eng.service
    with svc.store.read() as c:
        rows = c.query("SELECT user_id, password_hash FROM users WHERE password_hash IS NOT NULL")
    current = svc.secrets.current_pepper_kid
    stale = [r for r in rows if (r["password_hash"].split("$") + ["", ""])[1] != current]
    print(f"Current pepper key id: {current}. {len(stale)} of {len(rows)} password hashes use an older pepper.")
    print("Procedure: set ACCESS_PEPPER=<new>, ACCESS_PEPPER_PREVIOUS=<old>, restart. Hashes upgrade transparently at each user's next login;")
    print("remove ACCESS_PEPPER_PREVIOUS once this command reports 0 (users who never log in again must be re-invited or reset).")
    return 0


def _user_cmd(args, action: str) -> int:
    eng = _engine()
    svc = eng.service
    with svc.store.read() as c:
        u = svc._user_by_email(c, args.email)
    if not u:
        print("No such user")
        return 1
    p = _cli_principal(svc)
    if action == "unlock":
        svc.unlock_user(p, u["user_id"])
    elif action == "issue-reset":
        out = svc.admin_issue_reset(p, u["user_id"], send_email=False)
        print(f"One-time {out['kind']} token (shown once): {out['token']}")
        return 0
    print(f"{action} done for {u['email']}")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="access", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("create-admin", help="create the first platform administrator (empty store only)")
    s.add_argument("--email", required=True)
    s.add_argument("--name")
    s.add_argument("--password-stdin", action="store_true", help="read the password from stdin (otherwise prompt, or ACCESS_CLI_PASSWORD)")
    s.set_defaults(fn=cmd_create_admin)
    s = sub.add_parser("add-admin", help="recovery: add another Super admin although users exist")
    s.add_argument("--email", required=True)
    s.add_argument("--name")
    s.add_argument("--password-stdin", action="store_true")
    s.set_defaults(fn=cmd_add_admin)
    for name, status in (("disable-user", "disabled"), ("enable-user", "active")):
        s = sub.add_parser(name, help=f"set an account to {status}")
        s.add_argument("--email", required=True)
        s.set_defaults(fn=lambda a, st=status: cmd_set_status(argparse.Namespace(**{**vars(a), "status": st})))
    sub.add_parser("list-users").set_defaults(fn=cmd_list_users)
    s = sub.add_parser("export", help="export users/roles/grants/audit as JSON")
    s.add_argument("-o", "--output", required=True)
    s.add_argument("--include-hashes", action="store_true")
    s.set_defaults(fn=cmd_export)
    s = sub.add_parser("import", help="merge an export into this store")
    s.add_argument("file")
    s.set_defaults(fn=cmd_import)
    s = sub.add_parser("backup", help="online backup of the access store (DuckDB: a directory of Parquet files)")
    s.add_argument("-o", "--output")
    s.set_defaults(fn=cmd_backup)
    s = sub.add_parser("restore", help="replace the access store from a backup (service must be stopped)")
    s.add_argument("file")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_restore)
    s = sub.add_parser("migrate-store", help="copy the access data into another store (e.g. DuckDB -> PostgreSQL)")
    s.add_argument("--to", choices=("postgres", "duckdb", "sqlite"), required=True)
    s.add_argument("--dsn", help="PostgreSQL DSN (or GEOINT_ACCESS_DSN)")
    s.add_argument("--path", help="destination file for duckdb/sqlite")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(fn=cmd_migrate_store)
    sub.add_parser("verify-audit").set_defaults(fn=cmd_verify_audit)
    sub.add_parser("purge-sessions", help="sign everyone out").set_defaults(fn=cmd_purge_sessions)
    sub.add_parser("system-info").set_defaults(fn=cmd_system_info)
    sub.add_parser("rotate-pepper", help="report pepper rotation progress").set_defaults(fn=cmd_rotate_pepper)
    for name in ("unlock", "issue-reset"):
        s = sub.add_parser(name)
        s.add_argument("--email", required=True)
        s.set_defaults(fn=lambda a, n=name: _user_cmd(a, n))
    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except (AccessError, ConfigurationError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        if "DuckDB" not in str(exc):
            raise
        print("ERROR: the access database (DuckDB) is in use by the running service, and DuckDB allows one process per file.\n"
              "Stop the service first (docker compose stop backend) and run this command in a one-off container\n"
              "(docker compose run --rm backend python -m geoint.access.cli ...), or use the admin console.\n"
              f"Detail: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
