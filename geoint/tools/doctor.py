#!/usr/bin/env python3
"""GeoInt preflight: tells you, before anything is built or started, what on THIS machine would stop the stack, and how to fix it.

    python3 tools/doctor.py [--env .env] [--fix] [--json]

Standard library only. Exit status 0 = nothing blocks the start (warnings may remain), 1 = at least one blocking problem.
`--fix` only does safe things: creates the data folders the stack writes to, with the owner the containers run as. It never edits your env file,
never touches a mounted share and never starts or stops a container.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

ROOT = Path(__file__).resolve().parents[1]
OK, WARN, FAIL = "ok", "warn", "FAIL"

# compose cannot start without these (no default): the pictures, the annotations, the live pictures, the model weights, this server's address
REQUIRED = ("GEOINT_MOSAIC_MOUNT_HOST_PATH", "GEOINT_ANNOTATIONS_MOUNT_HOST_PATH", "FORTRESS_LIVE_IMAGE_ROOT_HOST_PATH", "GEOINT_WEIGHTS_HOST_PATH")
SECRETS = ("ACCESS_PEPPER",)                                   # must be long and random; an empty or example value is refused
SECRET_PLACEHOLDER = re.compile(r"^(|change-?me.*|replace.*|<.*>|your-.*|example.*|xxx+|password|secret|test)$", re.I)
DATA_DIRS = ("db", "logs", "backups", "workspace", "cache/mosaics", "tmp/cd-outputs", "tmp/fortress-change-outputs", "border-images")
MIN_FREE_GB = 20


@dataclass
class Result:
    name: str
    level: str
    message: str
    fix: str = ""


@dataclass
class Ctx:
    env: dict[str, str]
    env_path: Path
    fix: bool = False
    run: Callable[..., "subprocess.CompletedProcess[str]"] = field(default=None)  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.run is None:
            self.run = lambda *a, **k: subprocess.run(*a, capture_output=True, text=True, timeout=k.pop("timeout", 20), **k)

    def get(self, key: str, default: str = "") -> str:
        return (self.env.get(key) or os.environ.get(key) or default).strip()

    def path(self, key: str, default: str = "") -> Path:
        p = Path(self.get(key, default)).expanduser()
        return p if p.is_absolute() else (ROOT / p).resolve()


# ---------------------------------------------------------------------------------------------------------------------- pure helpers (unit-tested)
def parse_env(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        elif " #" in v:
            v = v.split(" #", 1)[0].strip()
        out[k.strip()] = v
    return out


def weak_secret(value: str) -> Optional[str]:
    if SECRET_PLACEHOLDER.match(value or ""):
        return "is empty or still the example value"
    if len(value) < 32:
        return f"is only {len(value)} characters; use at least 32 random ones (openssl rand -hex 32)"
    if len(set(value)) < 8:
        return "has too few different characters to be random"
    return None


def overlapping(nets: "dict[str, str]") -> "list[tuple[str, str]]":
    """Pairs of (name, name) whose IPv4 networks overlap. Invalid networks are reported by the caller."""
    parsed = {}
    for name, cidr in nets.items():
        try:
            parsed[name] = ipaddress.ip_network(cidr, strict=False)
        except ValueError:
            continue
    names = sorted(parsed)
    return [(a, b) for i, a in enumerate(names) for b in names[i + 1:] if parsed[a].overlaps(parsed[b])]


def port_free(port: int, host: str = "0.0.0.0") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def compose_version(text: str) -> Optional[tuple[int, int]]:
    m = re.search(r"v?(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


# ---------------------------------------------------------------------------------------------------------------------------------------- checks
def check_docker(c: Ctx) -> Iterable[Result]:
    if not shutil.which("docker"):
        yield Result("docker", FAIL, "docker is not installed or not on PATH", "install Docker Engine 24+ and the compose plugin")
        return
    v = c.run(["docker", "compose", "version", "--short"])
    ver = compose_version(v.stdout) if v.returncode == 0 else None
    if ver is None:
        yield Result("docker compose", FAIL, "the docker compose v2 plugin is missing", "install docker-compose-plugin (the old docker-compose v1 is not supported)")
    elif ver < (2, 20):
        yield Result("docker compose", FAIL, f"compose {ver[0]}.{ver[1]} is too old (needs 2.20+ for additional_contexts and env_file options)", "upgrade the compose plugin")
    else:
        yield Result("docker compose", OK, f"compose {ver[0]}.{ver[1]}")
    info = c.run(["docker", "info", "--format", "{{.ServerVersion}}"])
    if info.returncode != 0:
        yield Result("docker daemon", FAIL, "cannot talk to the docker daemon", "start docker, and add your user to the docker group (or use sudo)")
    else:
        yield Result("docker daemon", OK, f"engine {info.stdout.strip()}")


def check_env(c: Ctx) -> Iterable[Result]:
    if not c.env_path.exists():
        yield Result("env file", FAIL, f"{c.env_path} does not exist", "cp .env.example .env  and fill it in (docs/DEPLOY.md)")
        return
    mode = c.env_path.stat().st_mode & 0o077
    yield Result("env file", OK if not mode else WARN, f"{c.env_path.name} found" + ("" if not mode else " but readable by other users"),
                 "" if not mode else f"chmod 600 {c.env_path}")
    missing = [k for k in REQUIRED if not c.get(k)]
    if not c.get("FORTRESS_PUBLIC_BASE_URL") and not c.get("GEOINT_HOST"):          # one of the two tells GeoInt the address people open it at
        missing.insert(0, "GEOINT_HOST (or FORTRESS_PUBLIC_BASE_URL)")
    if missing:
        yield Result("required settings", FAIL, "not set: " + ", ".join(missing), "set them in the env file (see .env.example for what each means)")
    else:
        yield Result("required settings", OK, f"{len(REQUIRED)} required settings present")
    for k in SECRETS:
        why = weak_secret(c.get(k))
        yield Result(k, FAIL if why else OK, f"{k} {why}" if why else f"{k} looks random", f"put `{k}=$(openssl rand -hex 32)` in the env file" if why else "")
    for k in ("GEOINT_INGEST_TOKEN", "GEOINT_INGEST_CONTROL_TOKEN"):
        why = weak_secret(c.get(k))
        yield Result(k, WARN if why else OK, f"{k} {why}; the ingestion container and the backend will refuse each other" if why else f"{k} looks random",
                     f"{k}=$(openssl rand -hex 32)" if why else "")
    mode_sso = c.get("GEOINT_SSO_MODE", "off").lower()
    if mode_sso not in ("off", "development", "production"):
        yield Result("GEOINT_SSO_MODE", FAIL, f"{mode_sso!r} is not off, development or production")
    elif mode_sso != "off":
        have = c.get("GEOINT_SSO_SNSF_URLS") or c.get("GEOINT_SSO_SNSF_URL")
        yield Result("SNSF sign-in", OK if have else FAIL, f"mode {mode_sso}, SNSF at {have}" if have else "GEOINT_SSO_SNSF_URL(S) is not set: nobody could sign in")
    if c.get("GEOINT_ACCESS_MODE", "enforce").lower() == "off":
        yield Result("access engine", FAIL, "GEOINT_ACCESS_MODE=off switches the access guard off", "remove it or set enforce")


def check_paths(c: Ctx) -> Iterable[Result]:
    for key in ("GEOINT_MOSAIC_MOUNT_HOST_PATH", "GEOINT_ANNOTATIONS_MOUNT_HOST_PATH"):
        if not c.get(key):
            continue
        p = c.path(key)
        if not p.is_dir():
            yield Result(key, FAIL, f"{p} does not exist", "mount the share first (sudo mount -a), then run again")
        elif not any(p.iterdir()):
            yield Result(key, FAIL, f"{p} is empty: the share is probably not mounted", "mount the share; an empty folder here would make GeoInt look empty")
        elif not os.access(p, os.R_OK | os.X_OK):
            yield Result(key, FAIL, f"{p} is not readable by this user")
        else:
            yield Result(key, OK, f"{p} is mounted and readable (read-only in the stack)")
    if c.get("GEOINT_NIGHTLIGHT_HOST_PATH"):
        nl = c.path("GEOINT_NIGHTLIGHT_HOST_PATH")
        if not nl.is_dir():
            yield Result("GEOINT_NIGHTLIGHT_HOST_PATH", WARN, f"{nl} does not exist: the night-light panel will show no nights", "mount or create it, or unset the variable")
        elif not ((nl / "nights").is_dir() or (nl / "nightly").is_dir()):
            yield Result("GEOINT_NIGHTLIGHT_HOST_PATH", WARN, f"{nl} has no nights/ or nightly/ folder: no night can be registered from it", "point it at the unified Geoint_Night_Light folder holding nights/ and catalogue.csv")
        else:
            yield Result("GEOINT_NIGHTLIGHT_HOST_PATH", OK, f"{nl} holds night-light products (read-only in the stack)")
    live = c.path("FORTRESS_LIVE_IMAGE_ROOT_HOST_PATH") if c.get("FORTRESS_LIVE_IMAGE_ROOT_HOST_PATH") else None
    if live is not None:
        if not live.is_dir():
            yield Result("FORTRESS_LIVE_IMAGE_ROOT_HOST_PATH", FAIL, f"{live} does not exist", "create it or mount the share that holds the live pictures")
        elif not os.access(live, os.W_OK):
            yield Result("FORTRESS_LIVE_IMAGE_ROOT_HOST_PATH", WARN, f"{live} is not writable by this user: new daily pictures cannot be saved there",
                         "fix the mount's uid/gid, or the stack's UID/GID setting")
        else:
            yield Result("FORTRESS_LIVE_IMAGE_ROOT_HOST_PATH", OK, f"{live} is writable")
    uid, gid = int(c.get("UID", str(os.getuid())) or os.getuid()), int(c.get("GID", str(os.getgid())) or os.getgid())
    bases = {"db": ("GEOINT_DB_HOST_PATH", "./data/db"), "logs": ("GEOINT_LOG_HOST_PATH", "./data/logs"), "backups": ("GEOINT_BACKUP_HOST_PATH", "./data/backups"),
             "workspace": ("GEOINT_CONVERSION_ROOT_HOST_PATH", "./data/workspace"), "cache/mosaics": ("GEOINT_MOSAIC_CACHE_HOST_PATH", "./data/cache/mosaics"),
             "tmp/cd-outputs": ("GEOINT_CD_OUTPUT_DIR_HOST_PATH", "./data/tmp/cd-outputs"),
             "tmp/fortress-change-outputs": ("FORTRESS_CHANGE_OUTPUT_ROOT_HOST_PATH", "./data/tmp/fortress-change-outputs"),
             "border-images": ("FORTRESS_BORDER_IMAGE_ROOT_HOST_PATH", "./data/border-images")}
    made, bad = [], []
    for name, (key, default) in bases.items():
        p = c.path(key, default)
        if not p.exists():
            if c.fix:
                p.mkdir(parents=True, exist_ok=True)
                try:
                    os.chown(p, uid, gid)
                except PermissionError:
                    pass
                made.append(str(p))
            else:
                bad.append(f"{p} (missing)")
        elif p.stat().st_uid != uid and os.access(p, os.W_OK) is False:
            bad.append(f"{p} (owned by uid {p.stat().st_uid}, containers run as {uid})")
    if made:
        yield Result("data folders", OK, f"created {len(made)} folder(s) owned by {uid}:{gid}")
    if bad:
        yield Result("data folders", FAIL, "; ".join(bad[:4]), "run `python3 tools/doctor.py --fix` (creates them) or `sudo chown -R UID:GID <folder>`")
    elif not made:
        yield Result("data folders", OK, "all data folders exist and are writable")


def check_models(c: Ctx) -> Iterable[Result]:
    if not c.get("GEOINT_WEIGHTS_HOST_PATH"):
        return
    w = c.path("GEOINT_WEIGHTS_HOST_PATH")
    if not w.is_dir():
        yield Result("model weights", FAIL, f"{w} does not exist", "copy the weights folder here (docs/MODELS.md); the change-detection engine cannot start without it")
        return
    manifest = w / "MANIFEST.json"
    if not manifest.exists():
        have = sorted(p.parent.name for p in w.glob("*/best_model.pt"))
        yield Result("model weights", WARN if have else FAIL, f"no MANIFEST.json; found models: {', '.join(have) or 'none'}",
                     "python3 tools/models.py manifest  (records size and sha256 so a damaged copy is caught)")
        return
    r = c.run([sys.executable, str(ROOT / "tools" / "models.py"), "verify", "--dir", str(w), "--json"], timeout=600)
    try:
        rep = json.loads(r.stdout)
    except ValueError:
        yield Result("model weights", FAIL, "could not read the models report", "python3 tools/models.py verify")
        return
    bad = [m for m in rep["models"] if m["status"] != "ok" and m.get("required", True)]
    yield Result("model weights", FAIL if bad else OK,
                 ("problems: " + "; ".join(f"{m['name']} {m['status']}" for m in bad)) if bad else f"{len(rep['models'])} model(s) verified against the manifest",
                 "re-copy the damaged file from the source" if bad else "")


def check_ports(c: Ctx) -> Iterable[Result]:
    own = _own_ports(c)
    for key, default, label in (("GEOINT_UI_PORT", "8396", "web UI"), ("GEOINT_TLS_PORT", "8743", "https"), ("PHOENIX_PORT", "6396", "tracing UI")):
        try:
            port = int(c.get(key, default))
        except ValueError:
            yield Result(key, FAIL, f"{c.get(key)!r} is not a port number")
            continue
        if port in own:
            yield Result(key, OK, f"{label} port {port} is held by this stack already")
        elif port_free(port):
            yield Result(key, OK, f"{label} port {port} is free")
        else:
            yield Result(key, FAIL, f"{label} port {port} is already used by something else", f"set {key} to a free port in the env file")


def _own_ports(c: Ctx) -> set[int]:
    proj = c.get("COMPOSE_PROJECT_NAME", "geoint")
    r = c.run(["docker", "ps", "--filter", f"label=com.docker.compose.project={proj}", "--format", "{{.Ports}}"])
    return {int(p) for p in re.findall(r":(\d+)->", r.stdout)} if r.returncode == 0 else set()


def check_networks(c: Ctx) -> Iterable[Result]:
    mine = {"GEOINT_SUBNET": c.get("GEOINT_SUBNET", "172.16.254.0/24"), "GEOINT_INGEST_LINK_SUBNET": c.get("GEOINT_INGEST_LINK_SUBNET", "172.16.247.0/24"),
            "GEOINT_INGEST_EGRESS_SUBNET": c.get("GEOINT_INGEST_EGRESS_SUBNET", "172.16.246.0/24")}
    for k, v in mine.items():
        try:
            ipaddress.ip_network(v, strict=False)
        except ValueError:
            yield Result(k, FAIL, f"{v!r} is not a network like 172.16.254.0/24")
            return
    clash = overlapping(mine)
    if clash:
        yield Result("subnets", FAIL, "overlap each other: " + ", ".join(f"{a}/{b}" for a, b in clash), "give each network its own range")
    proj = c.get("COMPOSE_PROJECT_NAME", "geoint")
    nets = c.run(["docker", "network", "ls", "-q"])
    others: dict[str, str] = {}
    if nets.returncode == 0 and nets.stdout.split():
        r = c.run(["docker", "network", "inspect", *nets.stdout.split(), "--format", "{{.Name}}|{{index .Labels \"com.docker.compose.project\"}}|{{range .IPAM.Config}}{{.Subnet}} {{end}}"])
        for line in r.stdout.splitlines():
            name, _, rest = line.partition("|")
            owner, _, subs = rest.partition("|")
            if owner == proj:
                continue
            for s in subs.split():
                if ":" not in s:
                    others[f"{name} ({s})"] = s
    hits = []
    for k, v in mine.items():
        n = ipaddress.ip_network(v, strict=False)
        for label, s in others.items():
            if n.overlaps(ipaddress.ip_network(s, strict=False)):
                hits.append(f"{k} {v} overlaps docker network {label}")
    route = c.run(["ip", "-4", "route"]) if shutil.which("ip") else None
    if route and route.returncode == 0:
        for line in route.stdout.splitlines():
            m = re.match(r"^(\d+\.\d+\.\d+\.\d+/\d+)\s+dev\s+(\S+)", line)
            if m and not m.group(2).startswith(("br-", "docker")):
                for k, v in mine.items():
                    if ipaddress.ip_network(v, strict=False).overlaps(ipaddress.ip_network(m.group(1), strict=False)):
                        hits.append(f"{k} {v} overlaps the host's own route {m.group(1)} on {m.group(2)} (it would cut the host off from that network)")
    if hits:
        yield Result("subnets", FAIL, "; ".join(hits[:3]), "pick unused ranges in the env file (a clash can cut the server off from its LAN)")
    elif not clash:
        yield Result("subnets", OK, "the three networks are valid, distinct and do not clash with other docker networks or host routes")
    names = {"GEOINT_NETWORK_NAME": c.get("GEOINT_NETWORK_NAME", "geoint-net"), "GEOINT_INGEST_LINK_NETWORK_NAME": c.get("GEOINT_INGEST_LINK_NETWORK_NAME", "geoint-ingest-link"),
             "GEOINT_INGEST_EGRESS_NETWORK_NAME": c.get("GEOINT_INGEST_EGRESS_NETWORK_NAME", "geoint-ingest-egress")}
    existing = c.run(["docker", "network", "ls", "--format", "{{.Name}}|{{.Label \"com.docker.compose.project\"}}"])
    foreign = [n for line in existing.stdout.splitlines() for n, _, o in [line.partition("|")] if n in names.values() and o not in ("", proj)] if existing.returncode == 0 else []
    if foreign:
        yield Result("network names", FAIL, f"{', '.join(foreign)} already belong to another compose project", "set distinct *_NETWORK_NAME values (two stacks on one host must not share networks)")


def check_resources(c: Ctx) -> Iterable[Result]:
    for label, p in (("data folder", c.path("GEOINT_DB_HOST_PATH", "./data/db").parent), ("docker", Path("/var/lib/docker"))):
        try:
            probe = p if p.exists() else ROOT
            free = shutil.disk_usage(probe).free / 1e9
        except OSError:
            continue
        yield Result(f"disk ({label})", OK if free >= MIN_FREE_GB else WARN, f"{free:,.0f} GB free", "" if free >= MIN_FREE_GB else f"free at least {MIN_FREE_GB} GB (images, pictures and backups grow)")
    gpu = shutil.which("nvidia-smi")
    if not gpu:
        yield Result("GPU", WARN, "no NVIDIA driver found: the change-detection engine needs a GPU (the rest of GeoInt runs without)", "install the NVIDIA driver and nvidia-container-toolkit")
        return
    g = c.run([gpu, "--query-gpu=name,memory.total", "--format=csv,noheader"])
    rt = c.run(["docker", "info", "--format", "{{json .Runtimes}}"])
    if g.returncode != 0:
        yield Result("GPU", WARN, "nvidia-smi fails: check the driver")
    elif "nvidia" not in (rt.stdout or ""):
        yield Result("GPU", WARN, f"{g.stdout.strip().splitlines()[0]}, but docker has no nvidia runtime", "install nvidia-container-toolkit and restart docker")
    else:
        yield Result("GPU", OK, g.stdout.strip().splitlines()[0])


def check_build_inputs(c: Ctx) -> Iterable[Result]:
    tag = c.get("GEOINT_IMAGE_TAG", "local")
    have = (
        c.run(["docker", "image", "inspect", f"geoint-backend-mrs:{tag}"]).returncode == 0
        or c.run(["docker", "image", "inspect", f"geoint-backend:{tag}"]).returncode == 0
    )
    src = c.get("YUKTA_SRC_DIR")
    if src and not (Path(src).expanduser().is_dir() and any(Path(src).expanduser().iterdir())):
        yield Result("YUKTA_SRC_DIR", FAIL, f"{src} is not a folder with the Yukta package", "point it at a copy of the package, or unset it and provide GITHUB_TOKEN")
    elif have:
        yield Result("backend image", OK, f"geoint-backend-mrs:{tag} is already built")
    elif src or c.get("GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN"):
        yield Result("backend image", OK, "not built yet; the Yukta package will come from " + ("the local copy" if src else "GitHub"))
    else:
        yield Result("backend image", FAIL, "not built yet and there is no source for the private Yukta package",
                     "set YUKTA_SRC_DIR=<copy of the package>  or  export GITHUB_TOKEN=<read-only token>")


CHECKS = (check_docker, check_env, check_paths, check_models, check_ports, check_networks, check_resources, check_build_inputs)


def run_all(c: Ctx) -> list[Result]:
    out: list[Result] = []
    for chk in CHECKS:
        try:
            out.extend(chk(c))
        except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
            out.append(Result(chk.__name__.replace("check_", ""), WARN, f"could not run this check: {type(exc).__name__}: {exc}"))
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--env", default=os.environ.get("GEOINT_ENV_FILE", ".env"))
    ap.add_argument("--fix", action="store_true", help="create the missing data folders")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    env_path = Path(a.env) if Path(a.env).is_absolute() else (Path.cwd() / a.env if (Path.cwd() / a.env).exists() else ROOT / a.env)
    env = parse_env(env_path.read_text()) if env_path.exists() else {}
    results = run_all(Ctx(env, env_path, fix=a.fix))
    if a.json:
        print(json.dumps([r.__dict__ for r in results], indent=1))
    else:
        mark = {OK: "  ok  ", WARN: " warn ", FAIL: " FAIL "}
        for r in results:
            print(f"[{mark[r.level]}] {r.name}: {r.message}")
            if r.fix and r.level != OK:
                print(f"         -> {r.fix}")
        n = {k: sum(1 for r in results if r.level == k) for k in (OK, WARN, FAIL)}
        print(f"\n{n[OK]} ok, {n[WARN]} warning(s), {n[FAIL]} blocking problem(s)")
    return 1 if any(r.level == FAIL for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
