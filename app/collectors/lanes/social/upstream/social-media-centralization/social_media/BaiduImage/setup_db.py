"""Creates the Baidu image tables in shaktidb_social. Safe to re-run (IF NOT EXISTS)."""
from pathlib import Path
from src.db import ENGINE

sql = (Path(__file__).parent / "sql" / "baidu_image_tables.sql").read_text(encoding="utf-8")
with ENGINE.begin() as conn:
    conn.exec_driver_sql(sql)
    rows = conn.exec_driver_sql(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_name IN ('baidu_images','baidu_image_pipeline_run') ORDER BY 1"
    ).fetchall()
print("Tables ready:", [r[0] for r in rows])
