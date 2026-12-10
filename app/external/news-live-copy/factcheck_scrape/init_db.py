"""Create tables (idempotent). usage: python init_db.py"""
from pathlib import Path
import db

c = db.connect()
with c, c.cursor() as cur:
    cur.execute((Path(__file__).resolve().parent / "schema.sql").read_text())
print("schema ok")
