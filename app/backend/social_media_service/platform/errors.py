"""Service error taxonomy — ported verbatim from Revamp's
``media_service.platform.errors``. Every error carries a stable
machine-readable code so adapters can map it to a transport status without
inspecting messages.
"""

from __future__ import annotations


class MediaServiceError(Exception):
    code = "media_service_error"

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message or self.__class__.__doc__ or self.code)
        if code:
            self.code = code


class ConfigurationError(MediaServiceError):
    code = "configuration_error"


class NotConfiguredError(ConfigurationError):
    code = "not_configured"


class ValidationError(MediaServiceError):
    code = "validation_error"


class DependencyError(MediaServiceError):
    """A downstream dependency (OpenSearch, embedding/rerank host) failed,
    timed out, or returned an unusable result."""

    code = "dependency_error"


__all__ = [
    "MediaServiceError",
    "ConfigurationError",
    "NotConfiguredError",
    "ValidationError",
    "DependencyError",
]
