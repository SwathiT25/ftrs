#!/usr/bin/env python3
"""Pre-flight gate that runs INSIDE the GeoInt image (`python -m geoint.ops.gate`), at the start of the backend container, before anything is served.

The backend container runs this first (its entrypoint); it only goes on to start when this exits 0, so a deployment
with a missing database, empty weights, a missing secret or an unreachable / unprepared Sakthi database stops here with a
plain message instead of starting half-working. NAS mount connectivity is surfaced in the administrative Health dashboard.

It sees exactly what the backend will see (same image, same `.env`, same mounts). It is READ-ONLY: it copies nothing, restores nothing and never prints a
secret or a connection string. A missing database or empty weights folder is a WARNING (GeoInt starts; the database is created empty and change detection
runs without weights until you copy the files in by hand). Credentials come only from `.env`.

  GEOINT_PREFLIGHT=enforce   (default) a FAIL stops the deploy
  GEOINT_PREFLIGHT=warn      report everything, never block (use while fixing a server)
  GEOINT_PREFLIGHT=off       skip
"""
from __future__ import annotations

import base64
import ipaddress
import os
import re
import shutil
import socket
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

RESULTS: list[tuple[str, str, str]] = []


def add(level: str, check: str, msg: str) -> None:
    RESULTS.append((level, check, msg))


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def decode_key(text: str) -> bytes | None:
    t = text.strip()
    try:
        raw = bytes.fromhex(t)
        if len(raw) == 32:
            return raw
    except ValueError:
        pass
    try:
        raw = base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))
        return raw if len(raw) == 32 else None
    except Exception:                                      # noqa: BLE001
        return None


def tcp(host: str, port: int, timeout: float = 4.0) -> str | None:
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return None
    except OSError as exc:
        return exc.__class__.__name__


def check_leaks() -> None:
    if env("GEOINT_SAT_ADMIN_DSN"):
        add("FAIL", "secrets", "GEOINT_SAT_ADMIN_DSN is in .env, which every GeoInt container reads: move it to .env.admin (read only by the one-time Sakthi setup "
                               "container) or give it on the command line of that one run")


def own_subnet() -> "ipaddress.IPv4Network | None":
    """This container's own network (from its routing table): the Docker network GeoInt runs on."""
    try:
        for line in Path("/proc/net/route").read_text().splitlines()[1:]:
            f = line.split()
            if f[0] != "lo" and f[2] == "00000000" and f[7] != "00000000":          # a directly connected network (no gateway)
                dest = ipaddress.ip_address(int.from_bytes(bytes.fromhex(f[1]), "little"))
                mask = ipaddress.ip_address(int.from_bytes(bytes.fromhex(f[7]), "little"))
                return ipaddress.ip_network(f"{dest}/{mask}")
    except (OSError, ValueError, IndexError):
        pass
    return None


def check_network() -> None:
    """A Docker network must not overlap the LAN: that is what cut this host off from 192.168.200.x. Hosts named in .env must be OUTSIDE it."""
    net = own_subnet()
    if net is None:
        return
    hosts = set()
    for key in ("GEOINT_SSO_SNSF_URL", "GEOINT_SSO_SNSF_URLS", "GEOINT_SAT_DB_DSN"):
        for m in re.finditer(r"(?:https?://|@)([0-9]{1,3}(?:\.[0-9]{1,3}){3})", env(key)):
            hosts.add(m.group(1))
    clash = [h for h in sorted(hosts) if ipaddress.ip_address(h) in net]
    if clash:
        add("FAIL", "network", f"GeoInt's Docker network {net} contains {', '.join(clash)}, which .env names as outside machines: traffic to them would go into "
                               "the bridge and time out. Set GEOINT_SUBNET in .env to a range that does not contain them")
    else:
        add("OK", "network", f"GeoInt's Docker network {net} does not overlap the machines named in .env")


def check_backups() -> None:
    if not backup_enabled():
        add("OK", "backup", "backups are off (GEOINT_BACKUP=off): the database is treated as static")
        return
    from geoint.platform import backup
    root = backup.backup_root()
    found = backup.list_backups(root)
    if not found:
        add("OK", "backup", "no backup yet: the first one is taken about 90 seconds after the backend starts, then every night")
        return
    newest = found[0]
    age = (datetime.now() - backup._parse_stamp(newest)).total_seconds() / 3600
    status = backup.read_status(root)
    size = backup.dir_size(newest) / 2**20
    daily, weekly = backup.keep_counts()
    add("WARN" if age > 26 else "OK", "backup", f"{len(found)} kept (daily {daily} + weekly {weekly}); newest {newest.name}, {age:.0f} h old, {size:.0f} MB"
        + (f"; last error: {status['last_error']}" if status.get("last_error") else ""))


def backup_enabled() -> bool:
    return env("GEOINT_BACKUP", "on").lower() not in ("off", "0", "false", "no")


def check_secrets() -> None:
    mode = env("GEOINT_ACCESS_MODE", "enforce").lower()
    if mode == "off":
        add("OK", "secrets", "access mode is off: no keys needed")
        return
    pepper = env("ACCESS_PEPPER")
    if len(pepper) < 32:
        add("FAIL", "secrets", "ACCESS_PEPPER is missing or shorter than 32 characters (set it in .env; keep the SAME value as the database it protects)")
    else:
        add("OK", "secrets", "ACCESS_PEPPER is set (value not shown)")


def check_address_and_sso() -> None:
    pub = env("FORTRESS_PUBLIC_BASE_URL")
    if pub:
        add("OK", "address", f"public address {pub}")
    else:
        port = env("GEOINT_UI_PORT") or "8096"
        add("OK", "address", f"port {port} (relative browser routing, auto-detected)")
    if env("GEOINT_SSO_MODE").lower() == "production":
        raw_urls = [u for u in re.split(r"[,\s]+", env("GEOINT_SSO_SNSF_URLS") + " " + env("GEOINT_SSO_SNSF_URL")) if u]
        urls = []
        bad = []
        for u in raw_urls:
            s = urlsplit(u)
            if s.scheme in ("http", "https") and s.netloc:
                urls.append(f"{s.scheme}://{s.netloc}")
            else:
                bad.append(u)
        if not urls:
            add("FAIL", "sso", "GEOINT_SSO_MODE=production but no SNSF is trusted (GEOINT_SSO_SNSF_URL / GEOINT_SSO_SNSF_URLS)")
        elif bad:
            add("FAIL", "sso", "trusted SNSF must look like http(s)://host[:port]: " + ", ".join(bad[:3]))
        else:
            down = []
            for u in sorted(set(urls)):
                s = urlsplit(u)
                if tcp(s.hostname, s.port or (443 if s.scheme == "https" else 80), 3):
                    down.append(u)
            add("WARN" if down else "OK", "sso", ("SNSF not reachable from the container: " + ", ".join(down)) if down
                else f"{len(set(urls))} trusted SNSF address(es), all reachable")


def non_empty_dir(path: str) -> int | None:
    p = Path(path)
    if not p.is_dir():
        return None
    try:
        return sum(1 for _ in p.iterdir())
    except OSError:
        return None


def check_data() -> None:
    scope = env("GEOINT_SERVICE_SCOPE", "all").lower()
    if scope == "nightlight":
        nl_db = Path(env("GEOINT_NIGHTLIGHT_DB_PATH") or str(Path(env("GEOINT_MASTER_DB_PATH", "/app/db/geoint_master.duckdb")).with_name("nightlight.duckdb")))
        if not nl_db.parent.is_dir():
            add("FAIL", "database", f"{nl_db.parent} is not mounted")
        elif not os.access(nl_db.parent, os.W_OK):
            add("FAIL", "database", f"{nl_db.parent} is not writable by this user")
        else:
            add("OK", "database", f"nightlight store ready at {nl_db}")
        nl_root = env("GEOINT_NIGHTLIGHT_ROOT", "/mnt/geoint-nightlight")
        add("OK" if Path(nl_root).is_dir() else "WARN", "nightlight", f"night-light volume {nl_root}")
        free = shutil.disk_usage(nl_db.parent if nl_db.parent.is_dir() else "/").free / 1e9
        add("FAIL" if free < 10 else "WARN" if free < 50 else "OK", "disk", f"{free:.0f} GB free where the database lives")
        return
    if scope == "osm":
        osm_db = Path(env("FORTRESS_OPS_DB_PATH") or env("GEOINT_MASTER_DB_PATH", "/app/db/osm.duckdb"))
        if not osm_db.parent.is_dir():
            add("FAIL", "database", f"{osm_db.parent} is not mounted")
        elif not os.access(osm_db.parent, os.W_OK):
            add("FAIL", "database", f"{osm_db.parent} is not writable by this user")
        else:
            add("OK", "database", f"osm store ready at {osm_db}")
        free = shutil.disk_usage(osm_db.parent if osm_db.parent.is_dir() else "/").free / 1e9
        add("FAIL" if free < 10 else "WARN" if free < 50 else "OK", "disk", f"{free:.0f} GB free where the database lives")
        return
    db = Path(env("GEOINT_MASTER_DB_PATH", "/app/db/geoint_master.duckdb"))
    require = env("GEOINT_REQUIRE_DB", "").lower() in ("1", "true", "yes")
    if not db.parent.is_dir():
        add("FAIL", "database", f"{db.parent} is not mounted")
    elif not db.exists():
        add("FAIL" if require else "WARN", "database",
            f"{db.name} is not there: GeoInt would start with a NEW EMPTY database. Copy the file into ./data/db (stop the backend first when replacing a "
            "database it has already created: docker compose stop backend), or leave it for a brand-new deployment")
    elif db.stat().st_size == 0:
        add("FAIL", "database", f"{db.name} is empty (0 bytes)")
    else:
        add("OK", "database", f"{db.name} is {db.stat().st_size / 1e9:.1f} GB")
    if not os.access(db.parent, os.W_OK):
        add("FAIL", "database", f"{db.parent} is not writable by this user (GEOINT_RUNTIME_UID/GID must match the folder owner)")
    weights = env("GEOINT_CD_WEIGHTS_DIR", "/app/weights")
    n = non_empty_dir(weights)
    add("OK" if n else "WARN", "weights", f"{n} file(s) in {weights}" if n else f"{weights} is empty: change detection will not run until the weights are copied into ./services/geoint/weights and the backend is restarted (docker compose restart backend)")
    free = shutil.disk_usage(db.parent if db.parent.is_dir() else "/").free / 1e9
    add("FAIL" if free < 10 else "WARN" if free < 50 else "OK", "disk", f"{free:.0f} GB free where the database lives")


def check_sakthi() -> None:
    dsn = env("GEOINT_SAT_DB_DSN")
    if not dsn:
        add("OK", "sakthi", "GEOINT_SAT_DB_DSN not set: people are linked in DuckDB only")
        return
    try:
        import psycopg2
    except ImportError:
        add("WARN", "sakthi", "psycopg2 is not available in this image; Sakthi was not checked")
        return
    try:
        conn = psycopg2.connect(dsn, connect_timeout=6)
    except Exception as exc:                               # noqa: BLE001
        text = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
        text = re.sub(r"(password|user)=\S+", r"\1=<hidden>", text)
        if "password authentication failed" in text:
            reason = "the restricted role or its password in GEOINT_SAT_DB_DSN is wrong"
        elif "timeout" in text.lower() or "could not connect" in text.lower() or "refused" in text.lower():
            reason = "the database server is not reachable from this container (host, port, firewall, or a Docker network overlapping the LAN)"
        else:
            reason = text[:140]
        add("FAIL" if env("GEOINT_SSO_MODE").lower() == "production" else "WARN", "sakthi", f"cannot connect to the satellite_users database: {reason}")
        return
    try:
        conn.autocommit = True
        cur = conn.cursor()
        problems = []
        for table, cols in (("satellite_users", "user_id"), ("app_users", "id, username")):
            try:
                cur.execute(f"SELECT {cols} FROM {table} LIMIT 1")
            except Exception as exc:                       # noqa: BLE001
                msg = str(exc).lower()
                problems.append(f"{table}: " + ("does not exist" if "does not exist" in msg else "permission denied" if "permission" in msg else "unreadable"))
        if problems:
            add("FAIL", "sakthi", "connected, but " + "; ".join(problems) + ". GeoInt never creates these: the database owner runs the one-time setup "
                "(once: docker compose run --rm sakthi-setup, with the admin connection in .env.admin; restricted role geoint_sat, table satellite_users)")
        else:
            add("OK", "sakthi", "connected as the restricted role; satellite_users and app_users are readable")
    finally:
        conn.close()


def main() -> int:
    mode = env("GEOINT_PREFLIGHT", "enforce").lower()
    if mode == "off":
        print("preflight: skipped (GEOINT_PREFLIGHT=off)")
        return 0
    for fn in (check_leaks, check_secrets, check_address_and_sso, check_network, check_data, check_sakthi, check_backups):
        try:
            fn()
        except Exception as exc:                           # noqa: BLE001
            add("WARN", fn.__name__, f"check could not run: {exc.__class__.__name__}")
    width = max(len(c) for _, c, _ in RESULTS)
    print("GeoInt pre-flight (inside the image)")
    for level, check, msg in RESULTS:
        print(f"  {level:<5} {check:<{width}}  {msg}")
    fails = [r for r in RESULTS if r[0] == "FAIL"]
    warns = [r for r in RESULTS if r[0] == "WARN"]
    print(f"preflight: {len(fails)} failure(s), {len(warns)} warning(s)")
    if fails and mode == "enforce":
        print("preflight: BLOCKED. Fix the FAIL lines above, or set GEOINT_PREFLIGHT=warn in .env to start anyway.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
