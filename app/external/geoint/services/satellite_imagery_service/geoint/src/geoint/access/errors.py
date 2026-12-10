"""Typed errors of the Access Engine (mapped to HTTP responses by the routes/guard)."""
from __future__ import annotations


class AccessError(Exception):
    status = 400
    code = "access_error"

    #: When True the surrounding ``Store.tx()`` COMMITS before the error propagates. Used where the failure itself
    #: must be recorded (failed-login counters, denied audit rows) -- otherwise the rollback would erase the evidence.
    commit_tx = False

    def __init__(self, message: str = "", *, code: str | None = None, status: int | None = None, commit: bool = False, **extra):
        super().__init__(message or self.code)
        self.commit_tx = commit or self.commit_tx
        if code:
            self.code = code
        if status:
            self.status = status
        self.extra = extra


class AuthenticationRequired(AccessError):
    status, code = 401, "authentication_required"


class InvalidCredentials(AccessError):
    status, code = 401, "invalid_credentials"


class TooManyAttempts(AccessError):
    status, code = 429, "too_many_attempts"


class PermissionDenied(AccessError):
    status, code = 403, "permission_denied"


class NotFound(AccessError):
    status, code = 404, "not_found"


class StepUpRequired(AccessError):
    status, code = 401, "step_up_required"


class PolicyViolation(AccessError):
    """A request violated a password/role/invariant rule (message is safe to show)."""
    status, code = 422, "policy_violation"


class Conflict(AccessError):
    status, code = 409, "conflict"


class ConfigurationError(RuntimeError):
    """The engine is mis-configured (missing secrets, bad settings). Startup must fail closed."""
