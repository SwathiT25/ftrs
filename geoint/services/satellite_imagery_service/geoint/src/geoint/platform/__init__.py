"""Satellite service platform layer."""

from .config import Settings, get_settings
from .database import (
    GuardedConnection,
    connect_duckdb,
    get_sqlalchemy_engine,
    guarded_connect,
)
from .errors import (
    ChangeDetectionError,
    DependencyError,
    LocationNotFoundError,
    NotConfiguredError,
    PipelineError,
    PlatformError,
    ProtectedTableWriteError,
    ValidationError,
)
from .auth import SidecarTokenMiddleware
from .observability import configure_logging, setup_tracing

__all__ = [
    "Settings",
    "get_settings",
    "GuardedConnection",
    "connect_duckdb",
    "get_sqlalchemy_engine",
    "guarded_connect",
    "PlatformError",
    "NotConfiguredError",
    "DependencyError",
    "ValidationError",
    "ProtectedTableWriteError",
    "LocationNotFoundError",
    "ChangeDetectionError",
    "PipelineError",
    "SidecarTokenMiddleware",
    "configure_logging",
    "setup_tracing",
]

