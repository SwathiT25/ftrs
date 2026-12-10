"""Hand-off contract shared by the crawler, preprocessing and backend services (standard library only). See handoff.py."""
from . import handoff  # noqa: F401

__all__ = ["handoff"]
