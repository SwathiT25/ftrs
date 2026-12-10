"""Standard platform exception definitions."""

from __future__ import annotations


class PlatformError(Exception):
    """Base exception for the satellite service."""


class NotConfiguredError(PlatformError):
    """Raised when an optional adapter or URL is accessed but not configured."""


class DependencyError(PlatformError):
    """Raised when an external dependency (DuckDB, GPU CD service, LLM) fails."""


class ValidationError(PlatformError):
    """Raised when request arguments or database targets fail validation."""


class ProtectedTableWriteError(PermissionError, PlatformError):
    """Raised when an unsafe mutation statement targets core warehouse tables."""


class LocationNotFoundError(ValueError, PlatformError):
    """Raised when a location lookup fails to match any known location."""

    def __init__(self, query_name: str, candidates: list[str] | None = None):
        self.query_name = query_name
        self.candidates = candidates or []
        msg = f"No location found matching {query_name!r}"
        if self.candidates:
            msg += f". Did you mean one of: {', '.join(self.candidates)}?"
        super().__init__(msg)


class ChangeDetectionError(DependencyError):
    """Raised when change detection inference fails."""


class PipelineError(PlatformError):
    """Raised when pipeline orchestration encounters an unrecoverable failure."""

