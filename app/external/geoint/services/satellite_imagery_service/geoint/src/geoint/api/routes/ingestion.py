"""Ingestion routes — thin shim delegating to modules.ingestion.api."""
from geoint.modules.imagery.api.duckdb_ingest import router  # noqa: F401
