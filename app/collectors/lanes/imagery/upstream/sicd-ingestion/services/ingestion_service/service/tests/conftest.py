import os
import sys
import tempfile
from pathlib import Path

# Tests must never read or write the live DuckDB (data/nightlight.duckdb): point the store at a throwaway
# file BEFORE any jpss_live module is imported (change_detection_store reads this once, at import).
os.environ["JPSS_NIGHTLIGHT_DB"] = str(Path(tempfile.mkdtemp(prefix="jpss_test_db_")) / "test.duckdb")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "service"))

# The store also seeds itself from data/aoi_monitors.json on first use: keep it away from the real registry.
try:
    sys.path.insert(0, str(PROJECT_ROOT / "service"))
    from jpss_live import change_detection_store as _cds

    _cds.AOI_FILE = Path(os.environ["JPSS_NIGHTLIGHT_DB"]).with_name("no_registry.json")
except ImportError:  # duckdb not installed: nothing to protect
    pass


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_test_database():
    """Every test starts with an empty throwaway database, so one test's monitors never leak into the next."""
    try:
        from jpss_live import change_detection_store as cds
    except ImportError:
        yield
        return
    db = Path(os.environ["JPSS_NIGHTLIGHT_DB"])
    for f in (db, db.with_name(db.name + ".wal")):
        f.unlink(missing_ok=True)
    cds._INITIALIZED = False
    yield
