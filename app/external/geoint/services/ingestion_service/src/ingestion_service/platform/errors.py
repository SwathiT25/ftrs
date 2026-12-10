class IngestionError(Exception):
    """Base class for errors raised by this service."""


class NotConfigured(IngestionError):
    """A feed's real source/sink is not configured yet (an honest stop, never a silent fake success)."""


class DeliveryError(IngestionError):
    """The owner's ingest endpoint refused or could not be reached."""
