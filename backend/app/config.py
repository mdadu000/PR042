from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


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
    max_concurrency: int = 3
    requests_per_minute: int = 20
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
    concurrent_uploads: int = Field(default=3, ge=1, le=10)
    min_free_disk_gb: int = Field(default=10, ge=1, le=1000)
    max_guideline_uncompressed_mb: int = Field(default=4096, ge=100, le=16384)
    max_guideline_xml_mb: int = Field(default=512, ge=10, le=4096)
    max_guideline_text_chars: int = Field(default=500000, ge=10000, le=5000000)
    max_guideline_sheets: int = Field(default=100, ge=1, le=500)
    max_guideline_images: int = Field(default=250, ge=1, le=1000)
    max_guideline_visual_placements: int = Field(default=2000, ge=1, le=20000)
    max_guideline_image_mb: int = Field(default=20, ge=1, le=100)
    max_guideline_image_total_mb: int = Field(default=500, ge=1, le=2000)
    max_concurrent_image_decoding: int = Field(default=2, ge=1, le=8)
    guideline_vision_concurrency: int = Field(default=3, ge=1, le=10)
    guideline_interpretation_version: str = "guideline-v2"
    worker_concurrency: int = 3
    image_max_dimension: int = 10000
    image_max_pixels: int = 50000000
    batch_worker_poll_seconds: float = 1.0
    enable_fallback_model: bool = False
    enable_nvidia: bool = True
    max_completion_tokens: int = 8192


@lru_cache
def get_settings() -> Settings:
    return Settings()
