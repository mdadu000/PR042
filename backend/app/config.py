from functools import lru_cache
from pathlib import Path

from typing import Literal

from pydantic import BaseModel, Field, PositiveInt, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Quota(BaseModel, extra="forbid"):
    rpm: PositiveInt = 5
    tpm: PositiveInt = 60000
    rpd: PositiveInt = 100
    tpd: PositiveInt = 500000
    concurrency: PositiveInt = 2


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    nvidia_api_key: str | None = None
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    nvidia_primary_model: str = "qwen/qwen4-35b-a3b"
    nvidia_fallback_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    nvidia_alternative_model: str = "thinkingmachines/inkling-2-mini"
    nvidia_small_model: str = "thinkingmachines/inkling-2-small"
    nvidia_omni_model: str = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
    nvidia_glm_model: str = "z-ai/glm-5.3-flash"
    nvidia_parse_url: str = "https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-parse/parse"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_flash_model: str = "gemini-3.8-flash"
    gemini_enabled: bool = False
    gemini_requests_per_minute: int = 5
    groq_api_key: str | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_vision_model: str = "qwen/qwen3.8-27b"
    groq_text_model: str = "openai/gpt-oss-120b"
    groq_fast_text_model: str = "openai/gpt-oss-20b"
    groq_enabled: bool = False
    groq_requests_per_minute: int = 5
    ai_provider: str = "auto"
    ai_primary_model: str = ""
    ai_fallback_model: str = ""
    gemini_max_concurrency: int = Field(default=2, ge=1, le=10)
    groq_max_concurrency: int = Field(default=2, ge=1, le=10)
    gemini_max_tokens: int = Field(default=8192, ge=256)
    groq_max_tokens: int = Field(default=8192, ge=256)
    ai_provider_order: str = "nvidia,gemini,groq"
    request_timeout_seconds: float = 90
    ai_routing_mode: Literal["adaptive_parallel", "round_robin"] = "adaptive_parallel"
    enable_all_verified_models: bool = True
    max_approved_models: int = Field(default=32, ge=1, le=256)
    target_quota_utilization: float = Field(default=.9, gt=0, le=1)
    initial_concurrency: int = Field(default=12, ge=1, le=64)
    max_concurrency: int = Field(default=16, ge=1, le=64)
    requests_per_minute: PositiveInt = 20
    free_tier_only: bool = True
    adaptive_concurrency: bool = True
    quota_exhaustion_policy: Literal["failover", "pause", "wait"] = "failover"
    max_quota_wait_seconds: int = Field(default=3600, ge=60, le=86400)
    max_failover_attempts: int = Field(default=3, ge=1, le=10)
    provider_priority: str = "nvidia,gemini,groq"
    # 0 means split MAX_CONCURRENCY across the configured providers.
    provider_max_concurrency: int = Field(default=0, ge=0, le=64)
    quota_limits: dict[str, Quota] = {}
    quota_groups: dict[str, list[str]] = {}
    model_specializations: dict[str, list[str]] = {}
    # Optional fractions from an independently scored, representative holdout.
    model_field_accuracy: dict[str, float] = {}
    additional_vision_models: dict[Literal["nvidia","gemini","groq"], list[str]] = {}

    @model_validator(mode="after")
    def check_routing(self):
        if any(not 0 <= v <= 1 for v in self.model_field_accuracy.values()):
            raise ValueError("Field accuracy must be a fraction from zero to one.")
        if any(scope not in self.quota_limits for groups in self.quota_groups.values() for scope in groups):
            raise ValueError("Every shared quota group requires its own quota limits.")
        return self
    max_retries: int = 2
    storage_dir: Path = ROOT / "storage"
    database_path: Path = ROOT / "storage" / "app.sqlite3"
    max_upload_mb: int = 100
    max_guideline_mb: int = Field(default=500, ge=1, le=2048)
    max_template_mb: int = Field(default=100, ge=1, le=512)
    max_image_mb: int = Field(default=100, ge=1, le=1024)
    max_pdf_mb: int = Field(default=250, ge=1, le=2048)
    max_batch_files: int = Field(default=2000, ge=1, le=10000)
    max_batch_mb: int = Field(default=20480, ge=1, le=102400)
    concurrent_uploads: int = Field(default=6, ge=1, le=10)
    min_free_disk_gb: int = Field(default=10, ge=1, le=1000)
    max_guideline_uncompressed_mb: int = Field(default=4096, ge=100, le=16384)
    max_guideline_xml_mb: int = Field(default=512, ge=10, le=4096)
    max_guideline_text_chars: int = Field(default=500000, ge=10000, le=5000000)
    max_guideline_sheets: int = Field(default=100, ge=1, le=500)
    max_guideline_images: int = Field(default=250, ge=1, le=1000)
    max_guideline_visual_placements: int = Field(default=2000, ge=1, le=20000)
    max_guideline_image_mb: int = Field(default=20, ge=1, le=100)
    max_guideline_image_total_mb: int = Field(default=500, ge=1, le=2000)
    max_concurrent_image_decoding: int = Field(default=4, ge=1, le=8)
    guideline_vision_concurrency: int = Field(default=3, ge=1, le=10)
    worker_concurrency: int = Field(default=16, ge=1, le=64)
    image_max_dimension: int = 10000
    image_max_pixels: int = 50000000
    batch_worker_poll_seconds: float = 1.0
    enable_fallback_model: bool = True
    enable_nvidia: bool = True
    max_completion_tokens: int = 8192


PROVIDER_KEYS = ("nvidia", "gemini", "groq")


def configured_providers(settings: Settings) -> list[str]:
    """Providers that have a non-empty key in .env and an enable flag set to true.

    This is the only source of eligible providers. Keys are read once at startup;
    restart the backend after editing .env. A provider without a key is never
    selected, never retried and never counted in quota math.
    """
    available = {
        "nvidia": bool(settings.enable_nvidia and (settings.nvidia_api_key or "").strip()),
        "gemini": bool(settings.gemini_enabled and (settings.gemini_api_key or "").strip()),
        "groq": bool(settings.groq_enabled and (settings.groq_api_key or "").strip()),
    }
    priority = provider_priority(settings)
    return [name for name in priority if available.get(name)]


def provider_priority(settings: Settings) -> list[str]:
    """Tie-breaker order. Default nvidia,gemini,groq; unknown names are ignored."""
    order = [p.strip().lower() for p in (settings.provider_priority or "").split(",") if p.strip()]
    return [name for name in dict.fromkeys([*order, *PROVIDER_KEYS]) if name in PROVIDER_KEYS]


@lru_cache
def get_settings() -> Settings:
    return Settings()
