"""Bootstrap the single production DuckDB database.

The application has one persistent metadata store: ``geoint_master.duckdb``.
Imagery, annotations, and generated review files remain on their configured
NAS mounts. The canonical schema and its idempotent creation logic live in
``platform.master_db``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from geoint.platform.master_db import ensure_master_runtime


def master_path(db_dir: Path | None = None) -> Path:
    configured = os.environ.get("GEOINT_MASTER_DB_PATH", "").strip()
    if configured:
        path = Path(configured).expanduser()
        return path if path.is_absolute() else (db_dir or Path("/app/db")) / path
    return (db_dir or Path("/app/db")) / "geoint_master.duckdb"


def ensure_schema(db_dir: Path) -> Path:
    """Ensure the canonical master schema exists and return its path."""
    target = master_path(Path(db_dir))
    return ensure_master_runtime(target)


def apply_forward_migrations(db_dir: Path) -> Path:
    """Compatibility entrypoint; master schema upgrades are idempotent."""
    return ensure_schema(db_dir)


if __name__ == "__main__":
    target_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/app/db")
    target = ensure_schema(target_dir)
    print(f"[ensure_schema] Master database ready: {target}", file=sys.stderr)
