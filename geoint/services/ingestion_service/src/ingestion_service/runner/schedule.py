from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol


class Schedule(Protocol):
    def next_after(self, t: datetime) -> datetime: ...


@dataclass(frozen=True)
class Every:
    """Run every `seconds` seconds."""
    seconds: int

    def next_after(self, t: datetime) -> datetime:
        return t + timedelta(seconds=self.seconds)


@dataclass(frozen=True)
class DailyAt:
    """Run once a day at HH:MM in a fixed UTC offset (minutes), e.g. DailyAt(2, 30, 330) = 02:30 IST."""
    hour: int
    minute: int = 0
    utc_offset_min: int = 0

    def next_after(self, t: datetime) -> datetime:
        tz = timezone(timedelta(minutes=self.utc_offset_min))
        local = t.astimezone(tz)
        cand = local.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        if cand <= local:
            cand += timedelta(days=1)
        return cand.astimezone(timezone.utc)


@dataclass(frozen=True)
class AtTimes:
    """Run every day at each of these local times (a fixed UTC offset), e.g. AtTimes(((2, 30), (14, 30)), 330) = 02:30 and 14:30 IST."""
    times: "tuple[tuple[int, int], ...]"
    utc_offset_min: int = 0

    def next_after(self, t: datetime) -> datetime:
        tz = timezone(timedelta(minutes=self.utc_offset_min))
        local = t.astimezone(tz)
        cands = []
        for day in (0, 1):
            for h, m in self.times:
                c = (local + timedelta(days=day)).replace(hour=h, minute=m, second=0, microsecond=0)
                if c > local:
                    cands.append(c)
        return min(cands).astimezone(timezone.utc)


@dataclass(frozen=True)
class Manual:
    """Never runs by itself: only when someone triggers it (API / operator). `due()` knows this and does not start it on the first tick."""
    manual: bool = True

    def next_after(self, t: datetime) -> datetime:
        return datetime.max.replace(tzinfo=timezone.utc)


def parse_schedule(text: str) -> Schedule:
    """'every:900' (seconds) or 'daily:HH:MM[:offset_min]'."""
    kind, _, rest = text.partition(":")
    if kind == "manual":
        return Manual()
    if kind == "every":
        return Every(int(rest))
    if kind == "times":                       # times:02:30,14:30[@offset_min]
        body, _, off = rest.partition("@")
        ts = tuple((int(x.split(":")[0]), int(x.split(":")[1])) for x in body.split(",") if x)
        if not ts or any(not (0 <= h < 24 and 0 <= m < 60) for h, m in ts):
            raise ValueError("times must be HH:MM")
        return AtTimes(tuple(sorted(set(ts))), int(off) if off else 0)
    if kind == "daily":
        p = rest.split(":")
        return DailyAt(int(p[0]), int(p[1]) if len(p) > 1 else 0, int(p[2]) if len(p) > 2 else 0)
    raise ValueError(f"unknown schedule {text!r}")


def describe(schedule: Schedule) -> str:
    """The schedule in plain words (shown on the Settings tab and the Health tab)."""
    if getattr(schedule, "manual", False):
        return "manual: only when someone presses Scan now"
    if isinstance(schedule, Every):
        h = schedule.seconds / 3600
        return f"every {h:g} hour{'' if h == 1 else 's'}"
    tz = lambda o: "IST" if o == 330 else f"UTC{o // 60:+d}" if o else "UTC"
    if isinstance(schedule, DailyAt):
        return f"every day at {schedule.hour:02d}:{schedule.minute:02d} {tz(schedule.utc_offset_min)}"
    if isinstance(schedule, AtTimes):
        return "every day at " + ", ".join(f"{h:02d}:{m:02d}" for h, m in schedule.times) + f" {tz(schedule.utc_offset_min)}"
    return str(schedule)


def from_settings(mode: str, times: "list[str] | None" = None, every_hours: "float | None" = None, offset_min: int = 330) -> str:
    """The stored spec for what the Settings tab sends: mode manual | daily | interval. Raises ValueError with a plain sentence."""
    if mode == "manual":
        return "manual"
    if mode == "interval":
        if every_hours is None or not 0.25 <= float(every_hours) <= 168:
            raise ValueError("choose an interval between 15 minutes and 7 days")
        return f"every:{int(float(every_hours) * 3600)}"
    if mode == "daily":
        ts = sorted({t.strip() for t in (times or [])})
        if not ts or len(ts) > 24:
            raise ValueError("choose at least one time of day (at most 24)")
        for t in ts:
            hh, _, mm = t.partition(":")
            if not (hh.isdigit() and mm.isdigit() and 0 <= int(hh) < 24 and 0 <= int(mm) < 60):
                raise ValueError(f"{t!r} is not a time of day (HH:MM)")
        return "times:" + ",".join(ts) + f"@{int(offset_min)}"
    raise ValueError("mode must be manual, daily or interval")


def to_settings(spec: str) -> "dict[str, object]":
    """The reverse: what the Settings tab shows for a stored spec."""
    sch = parse_schedule(spec)
    if getattr(sch, "manual", False):
        return {"mode": "manual", "times": [], "every_hours": None}
    if isinstance(sch, Every):
        return {"mode": "interval", "times": [], "every_hours": sch.seconds / 3600}
    if isinstance(sch, AtTimes):
        return {"mode": "daily", "times": [f"{h:02d}:{m:02d}" for h, m in sch.times], "every_hours": None}
    if isinstance(sch, DailyAt):
        return {"mode": "daily", "times": [f"{sch.hour:02d}:{sch.minute:02d}"], "every_hours": None}
    return {"mode": "daily", "times": [], "every_hours": None}
