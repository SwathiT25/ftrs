"""Environment-driven config for the analytics (Flow 2) pipeline.

Intentionally the same shape as Flow 1's config so the two pipelines can share a
.env. Flow 2 needs no change-detection service (it reads already-inferenced data),
so there's no ChangeDetectionConfig here.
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
    """Same physical DuckDB file as Flow 1 (schema doc: satellite.duckdb).
    Default matches backend's GEOINT_MOSAIC_DB_PATH -- one configured DB path
    for the whole stack (alerts, RAG, mosaics, change-detection all read the
    same file)."""
    db_path: str = field(default_factory=lambda: _env(
        "GEOINT_MASTER_DB_PATH",
        _env("SATELLITE_DUCKDB_PATH", "/app/db/geoint_master.duckdb")
    ))

    @property
    def sqlalchemy_url(self) -> str:
        return f"duckdb:///{self.db_path}"


@dataclass
class LLMConfig:
    backend: str = field(default_factory=lambda: _env("LLM_BACKEND", "vllm"))
    model_name: str = field(default_factory=lambda: _env("LLM_MODEL_NAME", "gemma-3-27b-it"))
    base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", "http://localhost:8000"))
    api_key: Optional[str] = field(default_factory=lambda: _env("LLM_API_KEY") or None)
    temperature: float = field(default_factory=lambda: _env_float("LLM_TEMPERATURE", 0.1))
    summary_temperature: float = field(default_factory=lambda: _env_float("LLM_SUMMARY_TEMPERATURE", 0.3))


@dataclass
class PipelineConfig:
    db: DBConfig = field(default_factory=DBConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    # The Flow 2 LLM summarizer is ON by default: it rephrases the deterministic,
    # code-formatted answer into the best natural-language summary. It is given the
    # already-correct answer and constrained (by prompt AND a code-side value check
    # in pipeline.py) to preserve every value/unit/date/row exactly. Set
    # ANALYTICS_LLM_SUMMARY=false to return the raw deterministic answer instead.
    llm_summary_enabled: bool = field(
        default_factory=lambda: _env_bool("ANALYTICS_LLM_SUMMARY", True))
    # Large deterministic tables should be returned directly. Sending dozens
    # of rows through the prose model was the source of 45--106 second stalls
    # and gave the model an unnecessary opportunity to drop a row.
    llm_summary_max_rows: int = field(
        default_factory=lambda: _env_int("ANALYTICS_LLM_SUMMARY_MAX_ROWS", 10))


def load_config() -> PipelineConfig:
    return PipelineConfig()
