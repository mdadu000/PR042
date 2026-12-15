"""Explicit low-volume live tests; only enabled providers with keys are called."""
import json
import os
from pathlib import Path

import pytest

from app.ai_engine import AIEngine
from app.config import get_settings
from app.provider import NVIDIAProvider


def assert_records(result):
    expected=json.loads((Path(__file__).parent/"fixtures"/"synthetic_multilingual_expected.json").read_text(encoding="utf-8"))["records"]
    actual=json.loads(result["text"])["records"]
    assert len(actual)==len(expected)
    fields=("name","date","registration_number","location")
    assert [{k:r.get(k) for k in fields} for r in actual]==expected


@pytest.mark.asyncio
async def test_gemini_synthetic_image_smoke_when_explicitly_enabled():
    settings=get_settings()
    if os.getenv("RUN_LIVE_PROVIDER_TESTS")!="1":
        pytest.skip("Set RUN_LIVE_PROVIDER_TESTS=1 to spend a live Gemini request on synthetic data.")
    if not settings.gemini_enabled or not settings.gemini_api_key:
        pytest.skip("Gemini is not both enabled and credentialed; no request sent.")
    engine=AIEngine(settings,NVIDIAProvider(settings))
    try:
        result=await engine.test_image(f"gemini:{settings.gemini_model}",
            (Path(__file__).parent/"fixtures"/"synthetic_multilingual.png").read_bytes(),"image/png")
        assert_records(result)
    finally:
        await engine.close()


@pytest.mark.asyncio
async def test_groq_synthetic_image_smoke_when_explicitly_enabled():
    settings=get_settings()
    if os.getenv("RUN_LIVE_PROVIDER_TESTS")!="1":
        pytest.skip("Set RUN_LIVE_PROVIDER_TESTS=1 to spend a live Groq request on synthetic data.")
    if not settings.groq_enabled or not settings.groq_api_key:
        pytest.skip("Groq is not both enabled and credentialed; no request sent.")
    engine=AIEngine(settings,NVIDIAProvider(settings))
    try:
        result=await engine.test_image(f"groq:{settings.groq_vision_model}",
            (Path(__file__).parent/"fixtures"/"synthetic_multilingual.png").read_bytes(),"image/png")
        assert_records(result)
    finally:
        await engine.close()
