"""Small SQLite helper for the Element collector database (kashmirfight.db)."""
import sqlite3

from socialmon_backend.services.element_paths import DB_FILE


def get_connection():
    conn = sqlite3.connect(str(DB_FILE), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def query(sql, params=()):
    """Rows as dicts. Returns [] if the DB or a table does not exist yet."""
    if not DB_FILE.exists():
        return []
    conn = get_connection()
    try:
        return [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]
    except sqlite3.OperationalError as exc:
        print(f"[Element] SQLite query failed: {exc}")
        return []
    finally:
        conn.close()


def scalar(sql, params=(), default=0):
    rows = query(sql, params)
    if not rows:
        return default
    value = next(iter(rows[0].values()), default)
    return default if value is None else value