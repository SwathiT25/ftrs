"""Lane config (feeds.yaml) -> validated Feed objects. Unknown keys are an error: typos must not
silently change behaviour."""
from __future__ import annotations
import re
import os
from dataclasses import dataclass, field
from pathlib import Path
import yaml
from .schedule import Schedule, parse

CLASSES = {"http", "browser", "session", "stream", "bulk", "compute"}   # compute: processing jobs (DB/GPU work, no crawling)
KINDS = {"job", "service"}
MODES = {"direct", "shadow", "landing"}


def to_landing(value: str) -> str:
    """shadow-pg / shadow_<db> -> landing-pg / landing_<db>; the mail and OpenSearch sinks stay the shadow ones."""
    return re.sub(r"\bshadow_(news|social|flight)\b", r"landing_\1", value.replace("shadow-pg", "landing-pg").replace(".shadow.env", ".landing.env"))


PROFILES = {"direct", "open-web", "vpn-commercial", "warp", "tor"}   # open-web: news lane only (gateway enforces)
FEED_KEYS = {"name", "kind", "class", "cmd", "cwd", "schedule", "timeout_s", "secrets", "egress_profile",
             "env", "env_alias", "env_file_overlay", "requires_tcp", "mode_env", "modes", "enabled", "max_restarts_per_hour", "owner", "notes"}

class ConfigError(ValueError):
    pass

@dataclass
class Feed:
    lane: str
    name: str
    kind: str
    klass: str
    cmd: list[str]
    cwd: str | None = None
    schedule: Schedule | None = None
    timeout_s: int = 3600
    secrets: list[str] = field(default_factory=list)
    egress_profile: str = "direct"
    env: dict[str, str] = field(default_factory=dict)
    mode_env: dict[str, dict[str, str]] = field(default_factory=dict)
    env_alias: dict[str, str] = field(default_factory=dict)   # TARGET <- SOURCE, after secrets and mode_env
    # env vars whose value is the path of an env file the feed's own scripts SOURCE after the kit's env (Q-X21/G-61): the
    # kit gives the child a per-run copy of that file in which every key the deployment set wins over the file's value
    env_file_overlay: list[str] = field(default_factory=list)
    # "HOSTVAR:PORTVAR" (env var names; the port may be a number): the run does not start until each is reachable.
    # For code that silently falls back when its database is down (KeywordScout -> local SQLite, G-63/Q-X19).
    requires_tcp: list[str] = field(default_factory=list)
    enabled: bool = True
    max_restarts_per_hour: int = 6
    owner: str = ""

    @property
    def key(self) -> str:
        return f"{self.lane}.{self.name}"

@dataclass
class Lane:
    lane: str
    write_mode: str
    feeds: list[Feed]

def load(path: str | os.PathLike) -> Lane:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    lane = raw.get("lane")
    if not lane or not str(lane).replace("-", "").replace("_", "").isalnum():
        raise ConfigError("'lane' is required and must be a simple name")
    mode = os.environ.get("WRITE_MODE", raw.get("write_mode", "direct"))
    if mode not in MODES:
        raise ConfigError(f"write_mode must be one of {sorted(MODES)}")
    feeds, seen = [], set()
    for i, f in enumerate(raw.get("feeds") or []):
        extra = set(f) - FEED_KEYS
        if extra:
            raise ConfigError(f"feed #{i}: unknown keys {sorted(extra)}")
        name = f.get("name")
        if not name or name in seen:
            raise ConfigError(f"feed #{i}: missing or duplicate name {name!r}")
        seen.add(name)
        kind, klass = f.get("kind", "job"), f.get("class")
        if kind not in KINDS or klass not in CLASSES:
            raise ConfigError(f"feed {name}: kind must be {sorted(KINDS)}, class must be {sorted(CLASSES)}")
        cmd = f.get("cmd")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) for c in cmd):
            raise ConfigError(f"feed {name}: cmd must be a non-empty list of strings (no shell strings)")
        sched = f.get("schedule")
        if kind == "job" and not sched:
            raise ConfigError(f"feed {name}: a job needs a schedule")
        if kind == "service" and sched:
            raise ConfigError(f"feed {name}: a service runs continuously; remove schedule")
        prof = f.get("egress_profile", "direct")
        if prof not in PROFILES:
            raise ConfigError(f"feed {name}: egress_profile must be one of {sorted(PROFILES)}")
        if prof == "tor":
            raise ConfigError(f"feed {name}: the tor profile is disabled by policy (plan 15 §5)")
        me = dict(f.get("mode_env") or {})
        if set(me) - MODES:
            raise ConfigError(f"feed {name}: mode_env keys must be write modes")
        if "shadow" in me:
            # v2 landing (DB_SEPARATION_PLAN S2/S3): the same overrides as shadow, aimed at the landing DB instead of the
            # scratch one (no feed can be forgotten), plus the feed's own `landing:` entries on top (they win)
            me["landing"] = {**{k: to_landing(str(v)) for k, v in me["shadow"].items()}, **(me.get("landing") or {})}
        modes = f.get("modes")   # write modes this feed may run in (default: all); e.g. app work that cannot be shadowed
        if modes is not None and (not isinstance(modes, list) or not modes or set(modes) - MODES):
            raise ConfigError(f"feed {name}: modes must be a non-empty list of write modes")
        alias = f.get("env_alias") or {}
        if not isinstance(alias, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in alias.items()):
            raise ConfigError(f"feed {name}: env_alias must map TARGET: SOURCE env names")
        overlay = f.get("env_file_overlay") or []
        if not isinstance(overlay, list) or not all(isinstance(x, str) for x in overlay):
            raise ConfigError(f"feed {name}: env_file_overlay must be a list of env var names")
        req = f.get("requires_tcp") or []
        if not isinstance(req, list) or not all(isinstance(x, str) and x.count(":") == 1 for x in req):
            raise ConfigError(f"feed {name}: requires_tcp must be a list of HOSTVAR:PORTVAR")
        feeds.append(Feed(lane=lane, name=name, kind=kind, klass=klass, cmd=cmd, cwd=f.get("cwd"),
                          schedule=parse(sched) if sched else None, timeout_s=int(f.get("timeout_s", 3600)),
                          secrets=list(f.get("secrets") or []), egress_profile=prof,
                          env={k: str(v) for k, v in (f.get("env") or {}).items()},
                          mode_env={m: {k: str(v) for k, v in d.items()} for m, d in me.items()},
                          env_alias=dict(alias), env_file_overlay=list(overlay), requires_tcp=list(req),
                          enabled=bool(f.get("enabled", True)) and (modes is None or mode in modes),
                          max_restarts_per_hour=int(f.get("max_restarts_per_hour", 6)), owner=f.get("owner", "")))
    if not feeds:
        raise ConfigError("no feeds")
    return Lane(lane=lane, write_mode=mode, feeds=feeds)
