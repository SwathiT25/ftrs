"""Environment-driven configuration for the satellite change-detection RAG pipeline.

All settings are read from environment variables (see .env.example), loaded via
python-dotenv so a local `.env` file works without extra setup.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: Optional[str] = None) -> Optional[str]:
    return os.environ.get(name, default)


def _env_int(name: str, default: int) -> int:
    val = os.environ.get(name)
    return int(val) if val else default


def _env_float(name: str, default: float) -> float:
    val = os.environ.get(name)
    return float(val) if val else default


def _env_bool(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    return val.strip().lower() in ("1", "true", "yes", "on") if val else default


@dataclass
class DBConfig:
    """Connection settings for the live imagery catalog.

    Live change detection must resolve dates from the unified Fortress catalog,
    where historical and Planet mosaics are indexed together.  Keep the
    analytics Flow 2 database independent; only this live pipeline switches to
    ``FORTRESS_CATALOG_DB_PATH``.
    """
    db_path: str = field(default_factory=lambda: _env(
        "GEOINT_MASTER_DB_PATH",
        _env("FORTRESS_CATALOG_DB_PATH", "/app/db/geoint_master.duckdb"),
    ))
    # Mosaics are unique per (location_id, acquisition_date, zoom_level); this picks
    # which zoom level to use when looking up a single mosaic row for a resolved date.
    zoom_level: int = field(default_factory=lambda: _env_int("MOSAIC_ZOOM_LEVEL", 15))

    @property
    def sqlalchemy_url(self) -> str:
        return f"duckdb:///{self.db_path}"


@dataclass
class ChangeDetectionConfig:
    """Settings for the Siamese-ResNet change-detection microservice."""
    service_url: str = field(default_factory=lambda: _env(
        "CD_SERVICE_URL", "http://127.0.0.1:8000/predict_paths/siamese_resnet"
    ))
    output_dir: str = field(default_factory=lambda: _env(
        "CD_OUTPUT_DIR", "/app/outputs"
    ))
    generate_outputs: bool = field(default_factory=lambda: _env_bool("CD_GENERATE_OUTPUTS", True))
    request_timeout_s: float = field(default_factory=lambda: _env_float("CD_REQUEST_TIMEOUT_S", 900.0))
    # Keep chatbot-triggered CD aligned with the production regular-scan
    # setting. The previous None default silently used the service's 0.5
    # threshold while Fortress used the configured 0.7 confidence.
    threshold: Optional[float] = field(
        default_factory=lambda: _env_float("GEOINT_CD_THRESHOLD", 0.5)
    )


@dataclass
class LLMConfig:
    """Serving settings for the Gemma model used for both the extractor and summarizer."""
    backend: str = field(default_factory=lambda: _env("LLM_BACKEND", "vllm"))
    model_name: str = field(default_factory=lambda: _env("LLM_MODEL_NAME", "gemma-3-27b-it"))
    base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", "http://localhost:8000"))
    api_key: Optional[str] = field(default_factory=lambda: _env("LLM_API_KEY") or None)
    temperature: float = field(default_factory=lambda: _env_float("LLM_TEMPERATURE", 0.1))
    summary_temperature: float = field(default_factory=lambda: _env_float("LLM_SUMMARY_TEMPERATURE", 0.3))


@dataclass
class PipelineConfig:
    db: DBConfig = field(default_factory=DBConfig)
    cd: ChangeDetectionConfig = field(default_factory=ChangeDetectionConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)


@dataclass
class ApiConfig:
    """Host/port for the FastAPI backend (assistant.api)."""
    host: str = field(default_factory=lambda: _env("API_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: _env_int("API_PORT", 11995))
    # Same-origin nginx is the production path. Cross-origin access is an
    # explicit allow-list setting, never a wildcard default.
    cors_origins: str = field(default_factory=lambda: _env("API_CORS_ORIGINS", ""))


def load_config() -> PipelineConfig:
    """Build a PipelineConfig from the current environment / .env file."""
    return PipelineConfig()
