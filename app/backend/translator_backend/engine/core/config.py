"""
Central configuration for the translation service.
All tunables (timeouts, cache TTL, model paths) live here or in configs/models.yaml.
"""
from pathlib import Path
from functools import lru_cache
import yaml
from pydantic_settings import BaseSettings

BASE_DIR = Path(__file__).resolve().parent.parent.parent
LANGUAGE_MODELS_CONFIG_PATH = BASE_DIR / "configs" / "language_models.yaml"
NODE_SCRIPT_PATH = BASE_DIR / "node_backend" / "translate_darinrowe.js"


class Settings(BaseSettings):
    # Redis cache
    redis_url: str = "redis://localhost:6379/0"
    cache_ttl_seconds: int = 60 * 60 * 24  # 1 day
    cache_enabled: bool = True

    # Googletrans - unofficial scraper via a Node.js subprocess (node_backend/).
    googletrans_timeout_s: float = 12.0


    # Gemma fallback model - served locally via sglang's OpenAI-compatible API
    gemma_base_url: str = "http://localhost:30004/v1"
    gemma_model_name: str = "gemma-4-26b-a4b-it"
    gemma_api_key: str = "not-needed"
    gemma_max_retries: int = 0
    gemma_timeout_s: float = 30.0
    gemma_verify_timeout_s: float = 6.0
    gemma_repair_timeout_s: float = 6.0
    gemma_enable_entity_verification: bool = False
    gemma_chunk_max_chars: int = 1800
    gemma_client_timeout_s: float = 3.0
    gemma_max_concurrent_requests: int = 5


    # Qwen3-VL-8B - planned local vLLM service; host it on port 8029.
    # Port 8001 is already used by another service on the current host.
    qwen_base_url: str = "http://localhost:8029/v1"
    qwen_model_name: str = "qwen3-vl-8b"
    qwen_api_key: str = "not-needed"
    qwen_timeout_s: float = 15.0

    # IndicTrans2 microservice (see indictrans_server/) - HTTP call, not in-process.
    # One /translate call now covers the WHOLE input text - indictrans_server
    # does its own chunking and batches up to 16 chunks per generate() call,
    # so a long document may take several batches; sized accordingly rather
    # than for a single small chunk.
    indictrans_service_url: str = "http://localhost:8200"
    indictrans_timeout_s: float = 90.0
    
    # Circuit breaker
    circuit_breaker_failure_threshold: int = 3
    circuit_breaker_cooldown_s: float = 30.0

    # API
    api_host: str = "0.0.0.0"
    api_port: int = 8048
    log_level: str = "INFO"
    cors_allowed_origins: list[str] = ["*"]

    class Config:
        # No env_file here, deliberately: unified_api.py already calls
        # load_dotenv(backend/.env) once at process start, populating
        # os.environ for every child -- pydantic-settings reads real env vars
        # fine with prefix filtering applied. Re-pointing this at
        # backend/.env would make it re-parse that file directly, and its
        # dotenv source validates every key in the file as a candidate field
        # regardless of prefix match, crashing on backend/.env's ~300
        # unrelated keys (confirmed: this is exactly what broke the
        # standalone server when TD_DB_* lived in the same file).
        env_prefix = "TRANSLATE_"


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_language_routing_config() -> dict:
    """Loads configs/language_models.yaml - the per-source-language fallback
    chains (e.g. hi -> [gemma, indictrans2])."""
    with open(LANGUAGE_MODELS_CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)
