"""Shadow-mode guard: a feed in WRITE_MODE=shadow must not be able to reach a production write target.

Why: mode_env overrides only the variables the kit sets. Some scrapers load their own env file afterwards and
win over the kit (GDELT's run_hourly_pipeline.sh sources $GDELT_PIPELINE_ENV with `set -a`, and that file holds
the production PGHOST). A shadow run would then write production while looking like a shadow run.

So before a shadow child starts, every write-target variable is checked, both in the final child env and in any
env file the child is pointed at (a value that is a path to an existing *.env file or a file in the secrets dir).
Each target host must be one of FC_SHADOW_HOSTS (default: shadow-pg, shadow-os, shadow-mail). Mail hosts must be the
shadow sink and Twilio/SMS credentials empty, so a shadow run never alerts real users twice. Otherwise it is refused.
Values are never printed: the error names only the feed, the variable and where it came from.
"""
from __future__ import annotations
import os, re
from pathlib import Path
from urllib.parse import urlsplit

TARGET_KEY = re.compile(r"(^PGHOST$|^POSTGRES_HOST$|(^|_)DB_HOST$|(^|_)DSN$|DATABASE_URL$|_DB_URL$|(^|_)OPENSEARCH_URL$"
                        r"|^PG_HOST$|_PG_HOST$)")
NOTIFY_HOST_KEY = re.compile(r"(^|_)(SMTP|MAIL)_HOST$")      # mail must go to the shadow sink, never to users
NOTIFY_CRED_KEY = re.compile(r"^(TWILIO_|SMS_API_)")          # SMS credentials must be empty in shadow
DEFAULT_SHADOW_HOSTS = ("shadow-pg", "shadow-os", "shadow-mail")
# v2 landing: the crawler zone's own database. During the parallel run (S3) the old direct write continues, so the
# landing run must not alert users either: mail stays on the sink, SMS off.
DEFAULT_LANDING_HOSTS = ("landing-pg", "shadow-os", "shadow-mail")


def landing_hosts() -> tuple[str, ...]:
    raw = os.environ.get("FC_LANDING_HOSTS", "")
    return tuple(h.strip().lower() for h in raw.split(",") if h.strip()) or DEFAULT_LANDING_HOSTS


class ShadowLeak(RuntimeError):
    pass


def _host(value: str) -> str:
    v = value.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    if not v:
        return ""
    if "://" in v:
        try:
            return (urlsplit(v).hostname or "").lower()
        except ValueError:
            return v.lower()
    m = re.search(r"(?:^|\s)host\s*=\s*'?([^\s']+)", v)   # libpq key=value DSN
    if m:
        return m.group(1).lower()
    return v.split(",")[0].rsplit(":", 1)[0].strip("[]").lower()   # plain host, host:port


def _parse_env_file(p: Path) -> dict[str, str]:
    out = {}
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip().removeprefix("export ").strip()] = v.strip()
    return out


def _referenced_files(env: dict[str, str], secrets_dir: Path) -> list[tuple[str, Path]]:
    files = []
    for k, v in env.items():
        if not v or len(v) > 4096 or "\n" in v:
            continue
        p = Path(v)
        try:
            if p.is_file() and (p.suffix == ".env" or p.name.endswith(".env") or secrets_dir in p.parents):
                files.append((k, p))
        except OSError:
            continue
    return files


def check(feed_key: str, env: dict[str, str], secrets_dir: Path, allowed: tuple[str, ...] | None = None) -> None:
    if allowed is None:
        raw = os.environ.get("FC_SHADOW_HOSTS", "")
        allowed = tuple(h.strip().lower() for h in raw.split(",") if h.strip()) or DEFAULT_SHADOW_HOSTS
    sources = [("env", env)] + [(f"file {p.name} (via ${k})", _parse_env_file(p)) for k, p in _referenced_files(env, secrets_dir)]
    bad = []
    for where, values in sources:
        for k, v in values.items():
            if TARGET_KEY.search(k) or NOTIFY_HOST_KEY.search(k):
                h = _host(v)
                if h and h not in allowed:
                    bad.append(f"{k} in {where}")
            elif NOTIFY_CRED_KEY.search(k) and v.strip().strip('"').strip("'"):
                bad.append(f"{k} in {where} (SMS must be off in shadow)")
    if bad:
        raise ShadowLeak(f"run refused for {feed_key}: write target outside the allowed hosts {list(allowed)}: "
                         + ", ".join(bad) + " (values not shown)")
