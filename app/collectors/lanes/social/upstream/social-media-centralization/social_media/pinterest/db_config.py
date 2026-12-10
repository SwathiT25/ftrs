import os
import psycopg2
from dotenv import load_dotenv
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env")


def get_db_connection():
    return psycopg2.connect(
        host=os.getenv("PINTEREST_DB_HOST"),
        port=os.getenv("PINTEREST_DB_PORT"),
        dbname=os.getenv("PINTEREST_DB_NAME"),
        user=os.getenv("PINTEREST_DB_USER"),
        password=os.getenv("PINTEREST_DB_PASSWORD"),
    )