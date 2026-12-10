"""A small daily download limiter: 100 per person and 100 overall by default.

Both counters live in the operations database beside the change items they
guard. A limit of 0 means "block all downloads"; the admin can change any
person's limit and the overall limit without a restart. Usage rows are keyed by
UTC date, so yesterday's downloads never count against today.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Optional

from .schema import with_ops_read, with_ops_write

DEFAULT_DAILY_LIMIT = 100
GLOBAL_SCOPE = "global"


class QuotaExceeded(Exception):
    def __init__(self, scope_key: str, limit: int) -> None:
        self.scope_key = scope_key
        self.limit = limit
        super().__init__(f"Download limit reached ({limit} per day). Ask an administrator to raise it.")


def _today() -> date:
    return datetime.now(timezone.utc).date()


def user_scope(owner: Optional[str]) -> str:
    """Canonical scope key for a person: `user:<email>`.

    Accept both an actor (`user:alice@example.org`) and a bare e-mail, so the
    admin UI and the request scope always reach the same counter.
    """
    value = str(owner or "local").strip()
    return value if value.startswith("user:") else f"user:{value}"


def get_limit(scope_key: str) -> int:
    row = with_ops_read(lambda conn: conn.execute(
        "SELECT daily_limit FROM monitoring_download_quota_config WHERE scope_key = ?", [scope_key],
    ).fetchone())
    return DEFAULT_DAILY_LIMIT if row is None else int(row[0])


def set_limit(scope_key: str, daily_limit: int) -> int:
    value = max(0, int(daily_limit))
    if scope_key == GLOBAL_SCOPE:
        raise ValueError("The overall limit is stored under the 'global' scope")  # defensive: callers use set_global_limit

    def write(conn: Any) -> None:
        conn.execute(
            """INSERT INTO monitoring_download_quota_config (scope_key, daily_limit) VALUES (?, ?)
               ON CONFLICT(scope_key) DO UPDATE SET daily_limit = excluded.daily_limit""",
            [scope_key, value],
        )

    with_ops_write(write)
    return value


def set_global_limit(daily_limit: int) -> int:
    value = max(0, int(daily_limit))

    def write(conn: Any) -> None:
        conn.execute(
            """INSERT INTO monitoring_download_quota_config (scope_key, daily_limit) VALUES (?, ?)
               ON CONFLICT(scope_key) DO UPDATE SET daily_limit = excluded.daily_limit""",
            [GLOBAL_SCOPE, value],
        )

    with_ops_write(write)
    return value


def list_limits() -> list[dict[str, Any]]:
    rows = with_ops_read(lambda conn: conn.execute(
        "SELECT scope_key, daily_limit FROM monitoring_download_quota_config ORDER BY scope_key",
    ).fetchall())
    out = [{"scope_key": key, "daily_limit": int(limit)} for key, limit in rows]
    if not any(row["scope_key"] == GLOBAL_SCOPE for row in out):
        out.insert(0, {"scope_key": GLOBAL_SCOPE, "daily_limit": DEFAULT_DAILY_LIMIT})
    return out


def usage_today(owner: Optional[str]) -> dict[str, Any]:
    day = _today()
    keys = [GLOBAL_SCOPE, user_scope(owner)]
    rows = with_ops_read(lambda conn: conn.execute(
        f"SELECT scope_key, download_count FROM monitoring_download_usage WHERE usage_date = ? AND scope_key IN ({','.join('?' for _ in keys)})",
        [day, *keys],
    ).fetchall())
    counts = {key: 0 for key in keys}
    for key, count in rows:
        counts[key] = int(count)
    return {"date": day.isoformat(), "user": counts[user_scope(owner)], "global": counts[GLOBAL_SCOPE]}


def usage_for_all() -> dict[str, int]:
    """Today's download count for every scope key that has been used (for the admin list)."""
    rows = with_ops_read(lambda conn: conn.execute(
        "SELECT scope_key, download_count FROM monitoring_download_usage WHERE usage_date = ?", [_today()],
    ).fetchall())
    return {str(key): int(count) for key, count in rows}


def check_and_record(owner: Optional[str]) -> dict[str, Any]:
    """Consume one download from both the person's and the overall allowance, or refuse it."""
    day = _today()
    user_key = user_scope(owner)

    def write(conn: Any) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for key in (user_key, GLOBAL_SCOPE):
            row = conn.execute(
                "SELECT daily_limit FROM monitoring_download_quota_config WHERE scope_key = ?", [key],
            ).fetchone()
            limit = DEFAULT_DAILY_LIMIT if row is None else int(row[0])
            used_row = conn.execute(
                "SELECT download_count FROM monitoring_download_usage WHERE usage_date = ? AND scope_key = ?",
                [day, key],
            ).fetchone()
            used = int(used_row[0]) if used_row else 0
            if used >= limit:
                raise QuotaExceeded(key, limit)
            counts[key] = used + 1
        for key, count in counts.items():
            conn.execute(
                """INSERT INTO monitoring_download_usage (usage_date, scope_key, download_count) VALUES (?, ?, ?)
                   ON CONFLICT(usage_date, scope_key) DO UPDATE SET download_count = excluded.download_count""",
                [day, key, count],
            )
        return {"date": day.isoformat(), "user": counts[user_key], "global": counts[GLOBAL_SCOPE]}

    return with_ops_write(write)
