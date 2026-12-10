"""One-time Sakthi database setup, run on demand: `docker compose run --rm sakthi-setup` (not part of `docker compose up`).

What it creates is small and low-risk: ONE restricted login (`geoint_sat`, read access to six columns of app_users) and ONE extra table
(`satellite_users`: the link snsf_user_id -> app_users plus GeoInt's own approval/status columns). Nothing in SNSF's tables is changed.

  * Already set up (the restricted login can read both tables)?  Nothing to do: exits 0. This is what happens on every normal start.
  * Not set up, and the administrator connection was given for THIS run?  It creates the role and table, then proves them.
  * Not set up and no administrator connection?  It says so and exits 0; the gate (start of the backend) reports the missing table.

The administrator connection goes to THIS container only, from either place:
  * a file `.env.admin` next to `.env` (git-ignored; only this container reads it):  GEOINT_SAT_ADMIN_DSN=postgresql://<admin>:<password>@<host>:<port>/<database>
  * or the command line of that one run:  GEOINT_SAT_ADMIN_DSN='postgresql://...' docker compose run --rm sakthi-setup
It is never given to the backend, the gate or the test; if it is found in the main .env (which they all read) the gate stops the deploy.
An existing role's password is never changed. Nothing is printed that contains a password.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

SQL_FILE = Path(__file__).resolve().parents[1] / "access" / "sakthi" / "satellite_users.sql"


def say(msg: str) -> None:
    print(f"sakthi-setup: {msg}", flush=True)


def ready(dsn: str) -> tuple[bool, str]:
    import psycopg2
    try:
        conn = psycopg2.connect(dsn, connect_timeout=6)
    except Exception as exc:                                   # noqa: BLE001
        text = re.sub(r"(password|user)=\S+", r"\1=<hidden>", (str(exc).strip().splitlines() or [exc.__class__.__name__])[0])
        return False, text[:140]
    try:
        conn.autocommit = True
        cur = conn.cursor()
        for table, cols in (("satellite_users", "user_id"), ("app_users", "id, username")):
            try:
                cur.execute(f"SELECT {cols} FROM {table} LIMIT 1")
            except Exception as exc:                           # noqa: BLE001
                return False, f"{table}: " + ("does not exist" if "does not exist" in str(exc) else "not readable")
        return True, ""
    finally:
        conn.close()


def provision(admin_dsn: str, target_dsn: str) -> list[str]:
    import psycopg2
    from psycopg2 import sql
    from psycopg2.extensions import parse_dsn

    t = parse_dsn(target_dsn)
    role, password, dbname = t.get("user"), t.get("password"), t.get("dbname")
    if not (role and password and dbname):
        raise SystemExit("GEOINT_SAT_DB_DSN must carry the restricted role, its password and the database name")
    if parse_dsn(admin_dsn).get("dbname") != dbname:
        raise SystemExit(f"the administrator connection must be to the same database as GEOINT_SAT_DB_DSN ({dbname})")
    conn = psycopg2.connect(admin_dsn, connect_timeout=8)
    conn.autocommit = False
    cur = conn.cursor()
    ident = sql.Identifier
    done = []
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
    if cur.fetchone() is None:
        cur.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE").format(ident(role), sql.Literal(password)))
        done.append("created the restricted role")
    else:
        done.append("the restricted role already exists (its password was left as it is)")
    cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(ident(dbname), ident(role)))
    cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(ident(role)))
    cur.execute(sql.SQL("GRANT SELECT (id, username, full_name, email, role, is_active) ON app_users TO {}").format(ident(role)))
    cur.execute(SQL_FILE.read_text(encoding="utf-8"))
    cur.execute(sql.SQL("ALTER TABLE satellite_users OWNER TO {}").format(ident(role)))
    conn.commit()                                               # all or nothing
    conn.close()
    done.append("granted read access to six app_users columns and created satellite_users (owned by the restricted role)")
    return done


def main() -> int:
    target = os.environ.get("GEOINT_SAT_DB_DSN", "").strip()
    if not target:
        say("GEOINT_SAT_DB_DSN is not set: people are linked in GeoInt's own database only. Nothing to do.")
        return 0
    try:
        import psycopg2  # noqa: F401
    except ImportError:
        say("psycopg2 is not available in this image; skipped")
        return 0
    ok, why = ready(target)
    if ok:
        say("already set up: the restricted login reads satellite_users and app_users.")
        return 0
    once = os.environ.get("GEOINT_SAT_ADMIN_DSN", "").strip()
    if not once:
        say(f"not ready ({why}). To create the role and table once, put GEOINT_SAT_ADMIN_DSN=postgresql://<admin>:<password>@<host>:<port>/<db> in a file "
            ".env.admin (or in front of the command: GEOINT_SAT_ADMIN_DSN='...' docker compose run --rm sakthi-setup), then run: docker compose run --rm sakthi-setup")
        return 0
    try:
        for line in provision(once, target):
            say(line)
        ok, why = ready(target)
        say("verified: the restricted login can read satellite_users and app_users." if ok else f"created, but the check failed: {why}")
    except SystemExit as exc:
        say(str(exc))
    except Exception as exc:                                    # noqa: BLE001
        text = re.sub(r"(password|user)=\S+", r"\1=<hidden>", (str(exc).strip().splitlines() or [exc.__class__.__name__])[0])[:200]
        say(f"FAILED, nothing was committed: {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
