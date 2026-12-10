"""Who sees which night-light regions. Night light has its own regions (the 20 JPSS presets, areas people add or draw), its own region GROUPS, and its own grants to people: nothing here touches the
satellite-imagery places or their groups.

A night-light viewer sees the regions granted to them (directly, or through a group) and the regions they add themselves; a night-light manager and an administrator see every region. Code that
runs without a signed-in caller (the nightly run, tests, access mode off) is unrestricted, like everywhere else in GeoInt."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from geoint.sdk import host, scope

MANAGE = "fortress_sicd.nightlight.manage"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{1,63}$")


class BadGroup(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


# ------------------------------------------------------------------ what the caller sees
def visible_region_ids() -> Optional[frozenset[int]]:
    """None = every region (managers, administrators, system code); otherwise exactly the regions this caller may see."""
    s = scope.current_scope()
    if s is None or not s.enforcing or scope.can(MANAGE):
        return None
    return granted_region_ids(s.user_id) if s.user_id else frozenset()


def region_visible(region_id: int) -> bool:
    allowed = visible_region_ids()
    return allowed is None or int(region_id) in allowed


def filter_regions(rows: Iterable[dict[str, Any]], key: str = "region_id") -> list[dict[str, Any]]:
    allowed = visible_region_ids()
    return list(rows) if allowed is None else [r for r in rows if int(r[key]) in allowed]


def granted_region_ids(user_id: Optional[str]) -> frozenset[int]:
    """The regions a person was given: each one directly and every member of each group given."""
    if not user_id:
        return frozenset()

    def read(c: Any) -> frozenset[int]:
        direct = {int(r[0]) for r in c.execute("SELECT ref_id FROM nightlight_user_regions WHERE user_id = ? AND kind = 'region'", [user_id]).fetchall()}
        grouped = {int(r[0]) for r in c.execute("SELECT m.region_id FROM nightlight_region_group_members m JOIN nightlight_user_regions u ON u.ref_id = m.group_id AND u.kind = 'group' WHERE u.user_id = ?", [user_id]).fetchall()}
        return frozenset(direct | grouped)
    return host.nightlight_read(read)


def grant_region(user_id: Optional[str], region_id: int, by: Optional[str] = None) -> None:
    """Give one person one region (a person who adds an area keeps seeing it)."""
    if not user_id:
        return

    def write(c: Any) -> None:
        c.execute("INSERT OR REPLACE INTO nightlight_user_regions (user_id, kind, ref_id, granted_by, granted_at) VALUES (?, 'region', ?, ?, ?)", [user_id, int(region_id), by, _now()])
    host.nightlight_write(write)


# ------------------------------------------------------------------ groups
def _clean_name(name: Any) -> str:
    text = " ".join(str(name or "").split())
    if not NAME_RE.match(text):
        raise BadGroup("A group name is 2-64 letters, digits, spaces, dots, dashes or underscores, starting with a letter or digit.")
    return text


def list_groups() -> list[dict[str, Any]]:
    def read(c: Any) -> list[dict[str, Any]]:
        members: dict[int, list[int]] = {}
        for g, r in c.execute("SELECT group_id, region_id FROM nightlight_region_group_members ORDER BY region_id").fetchall():
            members.setdefault(int(g), []).append(int(r))
        people: dict[int, int] = {}
        for g, n in c.execute("SELECT ref_id, COUNT(*) FROM nightlight_user_regions WHERE kind = 'group' GROUP BY ref_id").fetchall():
            people[int(g)] = int(n)
        return [{"group_id": int(r[0]), "name": r[1], "description": r[2] or "", "created_by": r[3], "created_at": r[4].isoformat() + "Z" if r[4] else None,
                 "region_ids": members.get(int(r[0]), []), "people": people.get(int(r[0]), 0)}
                for r in c.execute("SELECT group_id, name, description, created_by, created_at FROM nightlight_region_groups ORDER BY lower(name)").fetchall()]
    return host.nightlight_read(read)


def get_group(group_id: int) -> Optional[dict[str, Any]]:
    return next((g for g in list_groups() if g["group_id"] == int(group_id)), None)


def _valid_regions(c: Any, ids: Iterable[int]) -> list[int]:
    wanted = sorted({int(i) for i in ids})
    if not wanted:
        return []
    marks = ",".join("?" * len(wanted))
    have = {int(r[0]) for r in c.execute(f"SELECT region_id FROM monitoring_nightlight_regions WHERE region_id IN ({marks})", wanted).fetchall()}
    missing = [i for i in wanted if i not in have]
    if missing:
        raise BadGroup(f"Unknown region number(s): {', '.join(map(str, missing[:5]))}.")
    return wanted


def create_group(name: Any, description: Any, region_ids: Iterable[int], actor: Optional[str]) -> dict[str, Any]:
    nm = _clean_name(name)

    def write(c: Any) -> int:
        if c.execute("SELECT 1 FROM nightlight_region_groups WHERE lower(name) = lower(?)", [nm]).fetchone():
            raise BadGroup(f"There is already a group called {nm!r}.")
        ids = _valid_regions(c, region_ids)
        gid = int(c.execute("SELECT COALESCE(MAX(group_id), 0) + 1 FROM nightlight_region_groups").fetchone()[0])
        c.execute("INSERT INTO nightlight_region_groups (group_id, name, description, created_by, created_at) VALUES (?, ?, ?, ?, ?)", [gid, nm, str(description or "")[:300], actor, _now()])
        for r in ids:
            c.execute("INSERT INTO nightlight_region_group_members (group_id, region_id) VALUES (?, ?)", [gid, r])
        return gid
    return get_group(host.nightlight_write(write)) or {}


def update_group(group_id: int, name: Any, description: Any, region_ids: Iterable[int]) -> Optional[dict[str, Any]]:
    nm = _clean_name(name)

    def write(c: Any) -> bool:
        if not c.execute("SELECT 1 FROM nightlight_region_groups WHERE group_id = ?", [int(group_id)]).fetchone():
            return False
        if c.execute("SELECT 1 FROM nightlight_region_groups WHERE lower(name) = lower(?) AND group_id <> ?", [nm, int(group_id)]).fetchone():
            raise BadGroup(f"There is already a group called {nm!r}.")
        ids = _valid_regions(c, region_ids)
        c.execute("UPDATE nightlight_region_groups SET name = ?, description = ? WHERE group_id = ?", [nm, str(description or "")[:300], int(group_id)])
        c.execute("DELETE FROM nightlight_region_group_members WHERE group_id = ?", [int(group_id)])
        for r in ids:
            c.execute("INSERT INTO nightlight_region_group_members (group_id, region_id) VALUES (?, ?)", [int(group_id), r])
        return True
    return get_group(group_id) if host.nightlight_write(write) else None


def delete_group(group_id: int) -> bool:
    def write(c: Any) -> bool:
        if not c.execute("SELECT 1 FROM nightlight_region_groups WHERE group_id = ?", [int(group_id)]).fetchone():
            return False
        for sql in ("DELETE FROM nightlight_region_group_members WHERE group_id = ?", "DELETE FROM nightlight_user_regions WHERE kind = 'group' AND ref_id = ?", "DELETE FROM nightlight_region_groups WHERE group_id = ?"):
            c.execute(sql, [int(group_id)])
        return True
    return host.nightlight_write(write)


def forget_region(region_id: int) -> None:
    """A region that was deleted leaves its groups and its grants."""
    def write(c: Any) -> None:
        c.execute("DELETE FROM nightlight_region_group_members WHERE region_id = ?", [int(region_id)])
        c.execute("DELETE FROM nightlight_user_regions WHERE kind = 'region' AND ref_id = ?", [int(region_id)])
    host.nightlight_write(write)


# ------------------------------------------------------------------ a person's grants
def user_grants(user_id: str) -> dict[str, list[int]]:
    def read(c: Any) -> dict[str, list[int]]:
        rows = c.execute("SELECT kind, ref_id FROM nightlight_user_regions WHERE user_id = ? ORDER BY ref_id", [user_id]).fetchall()
        return {"groups": [int(r[1]) for r in rows if r[0] == "group"], "regions": [int(r[1]) for r in rows if r[0] == "region"]}
    return host.nightlight_read(read)


def set_user_grants(user_id: str, groups: Iterable[int], regions: Iterable[int], by: Optional[str]) -> dict[str, list[int]]:
    """Replace what a person was given (the groups and the single regions). Unknown groups or regions are refused, nothing is half-saved."""
    def write(c: Any) -> None:
        gids = sorted({int(g) for g in groups})
        if gids:
            marks = ",".join("?" * len(gids))
            have = {int(r[0]) for r in c.execute(f"SELECT group_id FROM nightlight_region_groups WHERE group_id IN ({marks})", gids).fetchall()}
            if set(gids) - have:
                raise BadGroup("Unknown group.")
        rids = _valid_regions(c, regions)
        c.execute("DELETE FROM nightlight_user_regions WHERE user_id = ?", [user_id])
        for g in gids:
            c.execute("INSERT INTO nightlight_user_regions (user_id, kind, ref_id, granted_by, granted_at) VALUES (?, 'group', ?, ?, ?)", [user_id, g, by, _now()])
        for r in rids:
            c.execute("INSERT INTO nightlight_user_regions (user_id, kind, ref_id, granted_by, granted_at) VALUES (?, 'region', ?, ?, ?)", [user_id, r, by, _now()])
    host.nightlight_write(write)
    return user_grants(user_id)
