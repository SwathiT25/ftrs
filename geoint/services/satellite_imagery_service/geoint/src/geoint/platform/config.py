"""Service configuration for Satellite Imagery Service.

Centralized configuration reading environment variables with safe defaults.
Nothing raises at import time; missing endpoints or credentials are validated
by the adapter that uses them.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

SERVICE_NAME = "geoint"
SERVICE_SLUG = "satellite"
API_PREFIX = "/api/v1/satellite"


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name, default)
    return value.strip() if value and value.strip() else default


def _int_env(name: str, default: int) -> int:
    try:
        val = os.environ.get(name, "").strip()
        return int(val) if val else default
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    try:
        val = os.environ.get(name, "").strip()
        return float(val) if val else default
    except ValueError:
        return default


def _bool_env(name: str, default: bool) -> bool:
    val = os.environ.get(name, "").strip().lower()
    if not val:
        return default
    return val in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    service_name: str = SERVICE_NAME
    service_slug: str = SERVICE_SLUG
    api_prefix: str = API_PREFIX

    # Server settings
    host: str = field(default_factory=lambda: _env("HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: _int_env("PORT", 8765))
    log_level: str = field(default_factory=lambda: _env("LOG_LEVEL", "WARNING").upper())
    log_dir: str = field(default_factory=lambda: _env("LOG_DIR", "/app/logs/backend"))

    # Security & Auth
    sidecar_token: str = field(default_factory=lambda: _env("GEOINT_SIDECAR_TOKEN", "") or "")
    trusted_hosts: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            h.strip()
            for h in os.environ.get("GEOINT_TRUSTED_HOSTS", "").split(",")
            if h.strip()
        )
    )
    cors_origins: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            o.strip()
            for o in os.environ.get("API_CORS_ORIGINS", "").split(",")
            if o.strip()
        )
    )

    # DuckDB Database Paths
    mosaic_db_path: str = field(
        default_factory=lambda: _env(
            "GEOINT_MOSAIC_DB_PATH",
            _env("SATELLITE_DUCKDB_PATH", "/app/db/geoint_master.duckdb")
        )
    )
    # NAS Mounts & SMB Fallback
    mosaic_mount: str = field(default_factory=lambda: _env("GEOINT_MOSAIC_MOUNT", "/mnt/geoint-mosaics"))
    mosaic_smb_server: str = field(default_factory=lambda: _env("GEOINT_MOSAIC_SMB_SERVER", "") or "")
    mosaic_smb_share: str = field(default_factory=lambda: _env("GEOINT_MOSAIC_SMB_SHARE", "") or "")
    mosaic_smb_user: str = field(default_factory=lambda: _env("GEOINT_MOSAIC_SMB_USER", "") or "")
    mosaic_smb_password: str = field(default_factory=lambda: _env("GEOINT_MOSAIC_SMB_PASSWORD", "") or "")
    mosaic_smb_domain: str = field(default_factory=lambda: _env("GEOINT_MOSAIC_SMB_DOMAIN", "") or "")
    mosaic_unc_prefix: str = field(default_factory=lambda: _env("GEOINT_MOSAIC_UNC_PREFIX", "") or "")

    annotations_mount: str = field(default_factory=lambda: _env("GEOINT_ANNOTATIONS_MOUNT", "/mnt/geoint-annotations"))
    annotations_unc_prefix: str = field(default_factory=lambda: _env("GEOINT_ANNOTATIONS_UNC_PREFIX", "") or "")
    annotations_ingest_subdir: str = field(default_factory=lambda: _env("GEOINT_ANNOTATIONS_INGEST_SUBDIR", "") or "")

    # COG & Disk Caches
    mosaic_cache: str = field(default_factory=lambda: _env("GEOINT_MOSAIC_CACHE", "/var/cache/geoint-mosaics"))
    conversion_roots: str = field(default_factory=lambda: _env("GEOINT_CONVERSION_ROOTS", "/data"))

    # Service Discovery
    change_detection_url: str = field(
        default_factory=lambda: _env(
            "GEOINT_CHANGE_DETECTION_URL",
            _env("CD_SERVICE_URL", "http://127.0.0.1:8000")
        )
    )
    stitching_url: str = field(default_factory=lambda: _env("GEOINT_STITCHING_URL", ""))
    cd_output_dir: str = field(
        default_factory=lambda: _env(
            "GEOINT_CD_OUTPUT_DIR",
            _env("CD_OUTPUT_DIR", "/app/outputs")
        )
    )
    cd_generate_outputs: bool = field(default_factory=lambda: _bool_env("CD_GENERATE_OUTPUTS", True))
    cd_request_timeout_s: int = field(default_factory=lambda: _int_env("CD_REQUEST_TIMEOUT_S", 900))
    mosaic_zoom_level: int = field(default_factory=lambda: _int_env("MOSAIC_ZOOM_LEVEL", 15))

    # LLM / Agent Settings (vLLM / Yukta)
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", "http://localhost:8000/v1"))
    llm_model_name: str = field(default_factory=lambda: _env("LLM_MODEL_NAME", "gemma-4-26b-a4b-it"))
    llm_backend: str = field(default_factory=lambda: _env("LLM_BACKEND", "vllm"))
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY", "") or "")
    llm_temperature: float = field(default_factory=lambda: _float_env("LLM_TEMPERATURE", 0.1))
    llm_summary_temperature: float = field(default_factory=lambda: _float_env("LLM_SUMMARY_TEMPERATURE", 0.3))

    # Background Workers
    alert_scan_interval_secs: int = field(default_factory=lambda: _int_env("GEOINT_ALERT_SCAN_INTERVAL_SECS", 300))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
