"""Create the per-lane roles on a PRODUCTION database, additive mode only (approved by the project owner 01/12/2026).

What it does, per target (news / social / flight):
  1. connects as an existing superuser (DSN read from a local file, never printed) and checks it may create roles
  2. DRY RUN: runs lane_roles.sql inside BEGIN ... ROLLBACK and reports what it would create
  3. APPLY (only with --apply): runs lane_roles.sql in ADDITIVE mode, i.e. WITHOUT lane_owner_group:
       CREATE ROLE <lane role> (non-superuser) + GRANTs on the lane's tables + ALTER DEFAULT PRIVILEGES.
     It does NOT change any table's owner, does not alter, rotate or drop any existing role, writes no rows.
     (The owner-group hand-over, G-65, takes table locks and changes ownership: it is a separate, later step.)
  4. sets the role's password as a SCRAM verifier computed here, so the plaintext never reaches the server or its logs;
     the plaintext goes to --out (a gitignored vault file)
  5. VERIFY: logs in AS the new role in a read-only session and checks privileges with has_*_privilege (no writes)
psql runs in a throwaway postgres container (no local psql needed).

usage: python apply_lane_roles.py --admin-dsn-file F --target news|social|flight --out VAULT.env [--apply]
"""
from __future__ import annotations
import argparse, base64, hashlib, hmac, os, secrets, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TARGETS = {
    "news":   {"role": "collector_news", "vars": {"lane_schema": "raw"},
               "may": ["raw.gdelt_events", "raw.scraped_articles", "raw.satp_incidents"], "may_not": []},
    "social": {"role": "collector_social", "vars": {"lane_schema": "public"}, "tables_regex": True,
               "may": ["public.reddit_posts"], "may_not": ["public.users", "public.social_posts"]},
    "flight": {"role": "collector_adsb", "vars": {"lane_schema": "flight_tracking_adsb"},
               "may": ["flight_tracking_adsb.tactical_flights", "flight_tracking_adsb.tactical_flight_history"], "may_not": []},
}
IMAGE = "pgvector/pgvector:pg18"


def scram(password: str, iterations: int = 4096) -> str:
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", "sha256").digest()
    stored = hashlib.sha256(client_key).digest()
    server = hmac.new(salted, b"Server Key", "sha256").digest()
    b = lambda x: base64.b64encode(x).decode()
    return f"SCRAM-SHA-256${iterations}:{b(salt)}${b(stored)}:{b(server)}"


def psql(dsn: str, sql: str, files: dict[str, str] | None = None, variables: dict[str, str] | None = None) -> str:
    """Run psql in a container; the DSN goes in through the environment, never on a command line or in output."""
    cmd = ["docker", "run", "--rm", "-i", "-e", "PGDSN", "-v", f"{HERE}:/db:ro", IMAGE,
           "sh", "-c", 'exec psql "$PGDSN" -X -v ON_ERROR_STOP=1 -At "$@"', "psql"]
    for k, v in (variables or {}).items():
        cmd += ["-v", f"{k}={v}"]
    r = subprocess.run(cmd, input=sql, text=True, capture_output=True, env={**os.environ, "PGDSN": dsn, "MSYS_NO_PATHCONV": "1"})
    out = (r.stdout + r.stderr).replace(dsn, "<dsn>")
    if r.returncode:
        raise SystemExit(f"psql failed:\n{out[-2000:]}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(); ap.add_argument("--admin-dsn-file", required=True); ap.add_argument("--target", required=True, choices=TARGETS)
    ap.add_argument("--out", required=True); ap.add_argument("--apply", action="store_true"); a = ap.parse_args()
    t = TARGETS[a.target]; role = t["role"]; dsn = Path(a.admin_dsn_file).read_text(encoding="utf-8").strip()
    v = dict(t["vars"], lane_role=role)
    if t.get("tables_regex"):
        v["lane_tables"] = (HERE / "social_tables.regex").read_text().strip()
        v["lane_exclude"] = (HERE / "social_exclude.regex").read_text().strip()
    who = psql(dsn, "SELECT current_user, rolsuper OR rolcreaterole, current_database() FROM pg_roles WHERE rolname = current_user;")
    print(f"[{a.target}] connected: {who.split('|')[1:]} (may create roles | database)")
    if "|t|" not in who:
        raise SystemExit("this account may not create roles")
    exists = psql(dsn, f"SELECT count(*) FROM pg_roles WHERE rolname = '{role}';").strip()
    print(f"[{a.target}] {role} exists already: {exists == '1'}")
    body = "\\i /db/lane_roles.sql\n"
    dry = psql(dsn, "BEGIN;\n" + body + "SELECT 'would grant on ' || count(*) || ' tables' FROM information_schema.role_table_grants "
               f"WHERE grantee = '{role}' AND privilege_type = 'INSERT';\nROLLBACK;\n", variables=v)
    print(f"[{a.target}] dry run (rolled back): {[l for l in dry.splitlines() if l.startswith('would')]}")
    if not a.apply:
        print("dry run only; pass --apply to create"); return
    psql(dsn, body, variables=v)
    pw = secrets.token_urlsafe(24)
    psql(dsn, f"ALTER ROLE {role} PASSWORD '{scram(pw)}';")
    out = Path(a.out); lines = [l for l in (out.read_text().splitlines() if out.exists() else []) if not l.startswith(f"{role.upper()}_PASSWORD=")]
    out.write_text("\n".join(lines + [f"{role.upper()}_PASSWORD={pw}"]) + "\n", encoding="utf-8")
    print(f"[{a.target}] {role} created; password stored in {out.name} (not shown)")
    # verify AS the new role, read-only, no writes
    host_part = dsn.split("@", 1)[1]
    role_dsn = f"postgresql://{role}:{pw}@{host_part}"
    checks = " UNION ALL ".join([f"SELECT '{x} insert', has_table_privilege('{x}', 'INSERT')" for x in t["may"]] +
                                [f"SELECT '{x} select', has_table_privilege('{x}', 'SELECT')" for x in t["may_not"]])
    res = psql(role_dsn.replace(pw, pw), "SET default_transaction_read_only = on;\n"
               f"SELECT current_user, (SELECT rolsuper FROM pg_roles WHERE rolname = current_user);\n{checks};\n")
    print(f"[{a.target}] verify as {role}: " + "; ".join(res.replace(pw, "***").splitlines()))


if __name__ == "__main__":
    main()
