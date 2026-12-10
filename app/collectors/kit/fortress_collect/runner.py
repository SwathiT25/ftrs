"""Runs a lane: scheduled `job` feeds and long-running `service` feeds, each as a child process.

The child gets a CLEAN environment (not the kit's own): a minimal base, the feed's env, its secret
files, the write-mode overrides, PGAPPNAME=<lane>.<feed> (libpq names the DB session with no code
change in the scraper) and the proxy settings of its egress profile.
"""
from __future__ import annotations
import os, re, shlex, signal, socket, subprocess, sys, tempfile, threading, time
from datetime import datetime, timezone
from .config import Feed, Lane
from . import secrets as sec
from . import shadow_guard
from .ledger import Ledger

BASE_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "PYTHONPATH", "PYTHONUNBUFFERED", "DISPLAY",
                 "SYSTEMROOT", "TEMP", "TMP", "PLAYWRIGHT_BROWSERS_PATH", "VIRTUAL_ENV")
PROFILE_PORTS = {"direct": 3128, "vpn-commercial": 3129, "warp": 3130, "open-web": 3131}
DEFAULT_CONCURRENCY = {"http": 4, "browser": 2, "session": 2, "stream": 4, "bulk": 2, "compute": 2}

_ENV_LINE = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)=.*$")


def overlay_env_file(src: str, values: dict, dest_dir: str, name: str) -> str:
    """Copy of the env file at `src` in which every key present in `values` is set to that value (shell-quoted).
    Lines for other keys, comments and blank lines are kept as they are. Written mode 600; returns its path."""
    out = []
    with open(src, encoding="utf-8") as fh:
        for line in fh.read().splitlines():
            m = _ENV_LINE.match(line)
            out.append(f"{m.group(1)}{m.group(2)}={shlex.quote(values[m.group(2)])}" if m and m.group(2) in values else line)
    os.makedirs(dest_dir, mode=0o700, exist_ok=True)
    path = os.path.join(dest_dir, f"{name}.env")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
    return path


def unreachable(requires: list[str], env: dict, timeout: float = 5.0) -> list[str]:
    """The HOST:PORT targets (named by env vars, e.g. "POSTGRES_HOST:POSTGRES_PORT=5432") that do not accept a TCP
    connection; [] when all do."""
    bad = []
    for spec in requires:
        hv, pv = spec.split(":")
        pv, _, default = pv.partition("=")   # PORTVAR=5432: the code's own default when the var is unset
        host, port = env.get(hv, ""), env.get(pv) or default or pv
        try:
            socket.create_connection((host, int(port)), timeout).close()
        except (OSError, ValueError):
            bad.append(f"{hv}={host or '(unset)'}:{port}")
    return bad


def child_env(feed: Feed, mode: str, run_id: int | None = None, base: dict | None = None) -> tuple[dict, list[str]]:
    base = os.environ if base is None else base
    env = {k: base[k] for k in BASE_ENV_KEYS if k in base}
    env.update(feed.env)
    secret_vals = sec.load(feed.secrets) if feed.secrets else {}
    env.update(secret_vals)
    env.update(feed.mode_env.get(mode, {}))
    if mode == "landing":
        # landing mode_env is usually derived from the shadow one, whose DSNs carry no password (shadow-pg trusts all);
        # the landing secrets hold the same targets WITH the lane role's password, so they win. The guard below still
        # checks the final env, and the landing secrets only ever name landing hosts (make_landing_secrets.py).
        env.update(secret_vals)
    # one setting under several names (e.g. code that reads PGHOST with a production default next to code reading
    # DB_HOST): the alias always wins, so no name is left to fall back to a hardcoded target
    for target, source in feed.env_alias.items():
        if source in env:
            env[target] = env[source]
    if feed.env_file_overlay:
        # the deployment's own settings (feed env, secrets, write-mode overrides, aliases), never the inherited base
        deployed = {k: v for k, v in env.items() if k not in BASE_ENV_KEYS}
        overlay_dir = base.get("FC_OVERLAY_DIR") or os.path.join(tempfile.gettempdir(), "fc-overlay")
        for var in feed.env_file_overlay:
            if env.get(var) and os.path.isfile(env[var]):
                env[var] = overlay_env_file(env[var], deployed, overlay_dir, f"{feed.key}.{var}")
    env["PGAPPNAME"] = feed.key
    if mode == "landing" and run_id is not None:
        # the landing DB fills its envelope columns from the session name (_feed, _lane, _run_id): no code change
        env["PGAPPNAME"] = f"{feed.key}#{run_id}"
    env["WRITE_MODE"] = mode
    env["FC_FEED"] = feed.key
    if run_id is not None:
        env["FC_RUN_ID"] = str(run_id)
    gw = base.get("FC_EGRESS_HOST")
    if gw:  # without a gateway (local dev) nothing is proxied
        url = f"http://{gw}:{PROFILE_PORTS[feed.egress_profile]}"
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env[k] = url
        env["FC_SOCKS_PROXY"] = f"socks5h://{gw}:1080"
        no_proxy = ",".join(x for x in ["localhost", "127.0.0.1", base.get("FC_NO_PROXY", "")] if x)
        env["NO_PROXY"] = env["no_proxy"] = no_proxy
    if mode == "shadow":  # refuse a shadow run that could still reach a production write target
        shadow_guard.check(feed.key, env, sec.secrets_dir())
    elif mode == "landing":  # same guard: a landing run writes the landing DB only, mail/SMS go to the sinks
        shadow_guard.check(feed.key, env, sec.secrets_dir(), allowed=shadow_guard.landing_hosts())
    return env, list(secret_vals.values())

def _popen(cmd: list[str], cwd: str | None, env: dict) -> subprocess.Popen:
    kw = {"start_new_session": True} if os.name == "posix" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, bufsize=1, text=True, errors="replace", **kw)

def _kill(p: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
        else:
            p.kill()
    except (ProcessLookupError, OSError):
        pass

class LaneRunner:
    def __init__(self, lane: Lane, ledger: Ledger, out=sys.stdout, clock=time.time):
        self.lane, self.ledger, self.out, self.clock = lane, ledger, out, clock
        self.stop_event = threading.Event()
        self.running: dict[str, subprocess.Popen | None] = {}
        self.next_at: dict[str, float] = {}
        self.restarts: dict[str, list[float]] = {}
        self.restart_total: dict[str, int] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._out_lock = threading.Lock()
        lim = {c: int(os.environ.get(f"FC_MAX_CONCURRENT_{c.upper()}", n)) for c, n in DEFAULT_CONCURRENCY.items()}
        self.slots = {c: threading.BoundedSemaphore(n) for c, n in lim.items()}
        now = datetime.now(timezone.utc)
        for f in lane.feeds:
            if f.kind == "job" and f.schedule:
                # first run: right away for interval jobs, at the next slot for clock-time jobs
                self.next_at[f.key] = self.clock() if f.schedule.kind == "every" else f.schedule.next_after(now).timestamp()

    def log(self, feed: str, line: str, redact: list[str] = ()) -> None:
        with self._out_lock:
            self.out.write(f"[{feed}] {sec.redact(line.rstrip(), list(redact))}\n")
            self.out.flush()

    def _run_once(self, f: Feed, trigger: str) -> str:
        """Run one job (or one service life) to the end; returns the status written to the ledger."""
        run_id = self.ledger.start(f.key, self.lane.write_mode, f.egress_profile, trigger)
        try:
            env, secret_vals = child_env(f, self.lane.write_mode, run_id)
        except (FileNotFoundError, shadow_guard.ShadowLeak) as e:
            self.ledger.finish(run_id, "failed", None, str(e)); self.log(f.key, f"cannot start: {e}")
            return "failed"
        down = unreachable(f.requires_tcp, env)
        if down:   # never start code that would quietly fall back to somewhere else (KeywordScout -> SQLite)
            msg = "required target unreachable: " + ", ".join(down)
            self.ledger.finish(run_id, "failed", None, msg); self.log(f.key, f"cannot start: {msg}")
            return "failed"
        p = _popen(f.cmd, f.cwd, env)
        self.running[f.key] = p
        timer, fired = None, threading.Event()

        def on_timeout():
            fired.set(); self.log(f.key, f"timeout after {f.timeout_s}s, killing"); _kill(p)
        if f.kind == "job":
            timer = threading.Timer(f.timeout_s, on_timeout)
            timer.daemon = True; timer.start()
        tail: list[str] = []
        for line in p.stdout:  # stream the child's output (container logs -> Loki)
            self.log(f.key, line, secret_vals)
            tail = (tail + [sec.redact(line.rstrip(), secret_vals)])[-20:]
        code = p.wait()
        if timer:
            timer.cancel()
        self.running[f.key] = None
        status = "timeout" if fired.is_set() else ("ok" if code == 0 else "failed")
        if code != 0 and (self.stop_event.is_set() or self.ledger.control(f.key)[0]):
            status = "stopped"   # killed by shutdown or by a pause, not a failure of the feed
        self.ledger.finish(run_id, status, code, None if code == 0 else "\n".join(tail))
        return status

    def _job_thread(self, f: Feed, trigger: str) -> None:
        sem = self.slots[f.klass]
        with sem:
            self._run_once(f, trigger)

    def _service_thread(self, f: Feed) -> None:
        delay = 2.0
        while not self.stop_event.is_set():
            if self.ledger.control(f.key)[0]:
                self.stop_event.wait(5); continue
            started = self.clock()
            self._run_once(f, "service")
            if self.stop_event.is_set():
                break
            self.restart_total[f.key] = self.restart_total.get(f.key, 0) + 1
            hist = [t for t in self.restarts.get(f.key, []) if t > self.clock() - 3600] + [self.clock()]
            self.restarts[f.key] = hist
            delay = 2.0 if self.clock() - started > 60 else min(300.0, delay * 2)
            if len(hist) > f.max_restarts_per_hour:
                self.log(f.key, f"crash loop: {len(hist)} restarts in 1 h, backing off 300 s")
                delay = 300.0
            self.stop_event.wait(delay)

    def tick(self) -> None:
        now = self.clock()
        for f in self.lane.feeds:
            if not f.enabled or f.kind != "job":
                continue
            t = self._threads.get(f.key)
            if t and t.is_alive():
                continue
            paused, run_now = self.ledger.control(f.key)
            due = now >= self.next_at.get(f.key, float("inf"))
            if run_now or (due and not paused):
                trigger = "manual" if run_now else "schedule"
                if run_now:
                    self.ledger.set_control(f.key, run_now=False)
                if due:
                    self.next_at[f.key] = f.schedule.next_after(datetime.fromtimestamp(now, timezone.utc)).timestamp()
                t = threading.Thread(target=self._job_thread, args=(f, trigger), name=f.key, daemon=True)
                self._threads[f.key] = t; t.start()

    def run_once(self, only: list[str] | None = None) -> list[tuple[str, str]]:
        """Run the enabled job feeds one after another in file order (the pipeline order) and stop at the first one that
        does not end 'ok'. Services are skipped (they are long-running). Returns [(feed, status)] for what ran.
        Used by tests and by `fortress.sh processing run-once`; the ledger records every run (trigger 'once')."""
        names = {f.name for f in self.lane.feeds}
        bad = sorted(set(only or []) - names)
        if bad:
            raise ValueError(f"unknown feed(s): {', '.join(bad)}")
        done: list[tuple[str, str]] = []
        for f in self.lane.feeds:
            if not f.enabled or f.kind != "job" or (only and f.name not in only):
                continue
            status = self._run_once(f, "once")
            done.append((f.name, status))
            if status != "ok":
                break
        return done

    def start_services(self) -> None:
        for f in self.lane.feeds:
            if f.enabled and f.kind == "service":
                t = threading.Thread(target=self._service_thread, args=(f,), name=f.key, daemon=True)
                self._threads[f.key] = t; t.start()

    def run_forever(self, tick_s: float = 1.0) -> None:
        self.start_services()
        while not self.stop_event.is_set():
            self.tick()
            self.stop_event.wait(tick_s)

    def stop_feed(self, key: str) -> bool:
        """Stop the feed's running process now (used by pause). Returns True if something was running."""
        p = self.running.get(key)
        if p is not None and p.poll() is None:
            _kill(p)
            return True
        return False

    def stop(self) -> None:
        self.stop_event.set()
        for p in list(self.running.values()):
            if p is not None and p.poll() is None:
                _kill(p)
