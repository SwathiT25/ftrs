"""Platform-level configuration shared by the social media service's own
HTTP layer (CORS, database connectivity, tracing) — as opposed to
``modules.social.application.config``, which holds pipeline/retrieval tuning
that belongs to the Social module alone.

Same safety rule as the module it replaces (the old ``app/config.py``):
there are deliberately no defaults for credentials or production endpoints.
A missing value raises ``ConfigError`` at the point of use, never at import
time, so importing this module never requires a live ``.env``.
"""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / ".env")


class ConfigError(RuntimeError):
    """Raised when a required configuration value is missing or malformed."""


def _require(value, key: str):
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ConfigError(
            f"{key} is not set. Copy backend/.env.example to backend/.env and fill it in - "
            f"this is intentionally not defaulted, so a missing .env can never silently "
            f"connect to production."
        )
    return value


def _int_env(key: str, default: str) -> int:
    raw = os.environ.get(key, default)
    try:
        return int(raw)
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{key} must be an integer, got {raw!r}") from e


@dataclass(frozen=True)
class PostgresConfig:
    """Same ``shaktidb_social`` database the legacy ``app/`` pipeline used —
    this module does not introduce a second database.
    """
    host: str = os.environ.get("PG_HOST", "")
    port: int = _int_env("PG_PORT", "5432")
    user: str = os.environ.get("PG_USER", "")
    password: str = os.environ.get("PG_PASSWORD", "")
    dbname: str = os.environ.get("PG_DBNAME", "")

    def as_dsn_kwargs(self) -> dict:
        return {
            "host": _require(self.host, "PG_HOST"),
            "port": self.port,
            "user": _require(self.user, "PG_USER"),
            "password": _require(self.password, "PG_PASSWORD"),
            "dbname": _require(self.dbname, "PG_DBNAME"),
            "connect_timeout": 5,
            "keepalives": 1,
            "keepalives_idle": 30,
            "keepalives_interval": 10,
            "keepalives_count": 3,
        }

    def is_configured(self) -> bool:
        return all([self.host, self.user, self.password, self.dbname])


@dataclass(frozen=True)
class PhoenixConfig:
    enabled: bool = os.environ.get("PHOENIX_ENABLED", "false").lower() == "true"
    endpoint: str = os.environ.get("PHOENIX_ENDPOINT", "")
    project_name: str = os.environ.get("PHOENIX_PROJECT_NAME", "fortress-media-rag")


@dataclass(frozen=True)
class CorsConfig:
    """Browser origins allowed to call this service directly.

    Replaces the old ``app/api.py``'s hardcoded ``allow_origins=["*"]`` (known
    issue: wide-open CORS). Empty means no CORSMiddleware is installed at all.
    A single "*" keeps the previous permissive behavior for local/dev use,
    opted into explicitly rather than hardcoded.
    """
    allowed_origins: tuple[str, ...] = tuple(
        origin.strip()
        for origin in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",")
        if origin.strip()
    )

    def is_wildcard(self) -> bool:
        return self.allowed_origins == ("*",)


PG = PostgresConfig()
PHOENIX = PhoenixConfig()
CORS = CorsConfig()
