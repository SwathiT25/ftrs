import secrets
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import settings  # noqa: E402


@pytest.fixture(scope="session")
def dsn():
    try:
        return settings.resolve_dsn()
    except RuntimeError:
        pytest.skip("TMC_PG_DSN not set")


@pytest.fixture
def probe_schema():
    """Unique throwaway schema name; tests create it inside a transaction they always roll back."""
    return f"tmc_test_{secrets.token_hex(4)}"


def pytest_collection_modifyitems(config, items):
    """staging_db tests commit to throwaway tmc_stage_* schemas; they run only when explicitly enabled"""
    import os
    if os.environ.get("TMC_STAGING_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="staging_db test: set TMC_STAGING_TESTS=1 (commits to a throwaway tmc_stage_* schema)")
    for item in items:
        if "staging_db" in item.keywords:
            item.add_marker(skip)
