"""Run each feed in its OWN process and restart it with backoff when it dies: one crashing or hanging scraper never touches the others."""
from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Optional


@dataclass
class Child:
    feed: str
    argv: list[str]
    proc: Optional[subprocess.Popen] = None
    restarts: int = 0
    next_start: float = 0.0
    last_start: float = 0.0


@dataclass
class Supervisor:
    feeds: list[str]
    argv_for: Callable[[str], list[str]] = lambda f: [sys.executable, "-m", "ingestion_service.main", "loop", "--feed", f]
    backoff_base: float = 2.0
    backoff_cap: float = 300.0
    stable_after: float = 60.0                 # a child that ran this long resets its backoff
    clock: Callable[[], float] = time.monotonic
    children: dict[str, Child] = field(default_factory=dict)

    def __post_init__(self):
        for f in self.feeds:
            self.children[f] = Child(f, self.argv_for(f))

    def poll(self) -> None:
        now = self.clock()
        for c in self.children.values():
            if c.proc is not None and c.proc.poll() is None:
                continue
            if c.proc is not None:                                     # it exited: schedule a restart
                ran = now - c.last_start
                c.restarts = 0 if ran >= self.stable_after else c.restarts + 1
                c.next_start = now + min(self.backoff_cap, self.backoff_base * (2 ** max(0, c.restarts - 1)))
                c.proc = None
            if now >= c.next_start:
                c.proc = subprocess.Popen(c.argv)
                c.last_start = now

    def stop(self) -> None:
        for c in self.children.values():
            if c.proc is not None and c.proc.poll() is None:
                c.proc.terminate()
        for c in self.children.values():
            if c.proc is not None:
                try:
                    c.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    c.proc.kill()

    def status(self) -> dict[str, dict]:
        return {f: {"running": c.proc is not None and c.proc.poll() is None, "restarts": c.restarts} for f, c in self.children.items()}
