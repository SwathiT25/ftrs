"""Schedules: 'every:SECONDS', 'daily:HH:MM[:offset_min]', 'times:HH:MM,HH:MM[@offset_min]', 'manual'.
Same grammar as the SICD kit, plus optional jitter ('every:3600~120' = up to 120 s random delay)."""
from __future__ import annotations
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

@dataclass(frozen=True)
class Schedule:
    kind: str
    seconds: int = 0
    times: tuple = ()
    offset_min: int = 0
    jitter_s: int = 0

    def next_after(self, t: datetime, rng: random.Random | None = None) -> datetime:
        j = timedelta(seconds=(rng or random).randint(0, self.jitter_s)) if self.jitter_s else timedelta(0)
        if self.kind == "manual":
            return datetime.max.replace(tzinfo=timezone.utc)
        if self.kind == "every":
            return t + timedelta(seconds=self.seconds) + j
        tz = timezone(timedelta(minutes=self.offset_min))
        local = t.astimezone(tz)
        cands = [(local + timedelta(days=d)).replace(hour=h, minute=m, second=0, microsecond=0)
                 for d in (0, 1) for h, m in self.times]
        return min(c for c in cands if c > local).astimezone(timezone.utc) + j

def parse(text: str) -> Schedule:
    body, _, jit = text.partition("~")
    jitter = int(jit) if jit else 0
    kind, _, rest = body.partition(":")
    if kind == "manual":
        return Schedule("manual")
    if kind == "every":
        s = int(rest)
        if s <= 0:
            raise ValueError("every: needs a positive number of seconds")
        return Schedule("every", seconds=s, jitter_s=jitter)
    if kind in ("daily", "times"):
        spec, _, off = rest.partition("@")
        if kind == "daily":
            p = spec.split(":")
            spec, off = f"{p[0]}:{p[1] if len(p) > 1 else '0'}", (p[2] if len(p) > 2 else off)
        ts = tuple(sorted({(int(x.split(":")[0]), int(x.split(":")[1])) for x in spec.split(",") if x}))
        if not ts or any(not (0 <= h < 24 and 0 <= m < 60) for h, m in ts):
            raise ValueError(f"bad times in {text!r}")
        return Schedule("times", times=ts, offset_min=int(off) if off else 0, jitter_s=jitter)
    raise ValueError(f"unknown schedule {text!r}")
