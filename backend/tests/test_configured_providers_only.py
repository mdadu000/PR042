"""Only providers with a key in .env are ever eligible. No hidden fallback provider."""
import pytest

from app.ai_engine import AIEngine
from app.batches import BatchService
from app.config import Settings, configured_providers, provider_priority
from app.provider import NVIDIAProvider

FAKE_KEY = "test-key-not-real"


def settings_at(tmp_path, **overrides):
    base = dict(_env_file=None, storage_dir=tmp_path, database_path=tmp_path / "test.db", min_free_disk_gb=1,
                nvidia_api_key=None, enable_nvidia=True, gemini_api_key=None, gemini_enabled=False,
                groq_api_key=None, groq_enabled=False)
    base.update(overrides)
    return Settings(**base)


async def test_three_configured_keys_give_exactly_three_providers_and_models(tmp_path):
    cfg = settings_at(tmp_path, nvidia_api_key=FAKE_KEY, gemini_api_key=FAKE_KEY, gemini_enabled=True,
                      groq_api_key=FAKE_KEY, groq_enabled=True)
    engine = AIEngine(cfg, NVIDIAProvider(cfg))
    service = BatchService(cfg, engine)
    try:
        assert engine.configured_providers() == ["nvidia", "gemini", "groq"]
        assert "nvidia-parse" not in engine.configured_providers()
        expected = {f"nvidia:{cfg.nvidia_primary_model}", f"gemini:{cfg.gemini_model}", f"groq:{cfg.groq_vision_model}"}
        for key in expected:
            engine.checks[(key, "vision")] = {"valid": True}
        # A check record for a provider that has no key or adapter must never become eligible.
        engine.checks[("mistral:vision", "vision")] = {"valid": True}
        eligible = service.router.eligible_models()
        assert set(eligible) == expected
        assert all(key.split(":", 1)[0] in {"nvidia", "gemini", "groq"} for key in eligible)
        assert engine.fallback_model().split(":", 1)[0] in {"nvidia", "gemini", "groq"}
        # config.configured_providers() is the single source: only the three keys present in .env.
        assert configured_providers(cfg) == ["nvidia", "gemini", "groq"]
        assert provider_priority(cfg) == ["nvidia", "gemini", "groq"]
        # PROVIDER_PRIORITY changes the order used for tie-breaks and startup configuration.
        prioritized = settings_at(tmp_path, nvidia_api_key=FAKE_KEY, gemini_api_key=FAKE_KEY, gemini_enabled=True,
                                  groq_api_key=FAKE_KEY, groq_enabled=True, provider_priority="groq,nvidia,gemini")
        assert configured_providers(prioritized) == ["groq", "nvidia", "gemini"]
    finally:
        await engine.close()


async def test_missing_or_disabled_keys_remove_provider_from_eligibility(tmp_path):
    cfg = settings_at(tmp_path, gemini_api_key=FAKE_KEY, gemini_enabled=True)  # NVIDIA and Groq have no key
    engine = AIEngine(cfg, NVIDIAProvider(cfg))
    service = BatchService(cfg, engine)
    try:
        assert engine.configured_providers() == ["gemini"]
        engine.checks[("nvidia:" + cfg.nvidia_primary_model, "vision")] = {"valid": True}
        engine.checks[("gemini:" + cfg.gemini_model, "vision")] = {"valid": True}
        engine.checks[("groq:" + cfg.groq_vision_model, "vision")] = {"valid": True}
        eligible = service.router.eligible_models()
        assert eligible == ["gemini:" + cfg.gemini_model]
        assert engine.fallback_model().split(":", 1)[0] != "nvidia"
        with pytest.raises(Exception, match="API key"):
            await engine.extract_spec("nvidia:" + cfg.nvidia_primary_model, b"x", "image/png", {})
    finally:
        await engine.close()

    cfg = settings_at(tmp_path, groq_api_key=FAKE_KEY, groq_enabled=False)  # key present but disabled
    engine = AIEngine(cfg, NVIDIAProvider(cfg))
    try:
        assert engine.configured_providers() == []
        assert engine.primary_model() == ""
        assert engine.verified_models() == []
    finally:
        await engine.close()
