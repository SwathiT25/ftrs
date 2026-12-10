"""Create the Rocket.Chat tables / view (safe to run repeatedly).

    python utils/setup_db.py

or with psql:
    psql "postgresql://USER:PASSWORD@HOST:PORT/DBNAME" -f utils/sql/rocketchat_tables.sql
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.db_env import build_engine  # noqa: E402

SQL_FILE = Path(__file__).resolve().parent / "sql" / "rocketchat_tables.sql"


def main():
    sql = SQL_FILE.read_text(encoding="utf-8")
    engine = build_engine()

    with engine.begin() as conn:
        conn.exec_driver_sql(sql)

    print(f"Applied {SQL_FILE.name}")


if __name__ == "__main__":
    main()
