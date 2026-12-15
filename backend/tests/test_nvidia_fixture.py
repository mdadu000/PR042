"""Opt-in real, low-volume integration check using only the synthetic fixture."""
import json
import os
from pathlib import Path

import pytest
from pydantic import BaseModel

from app.config import get_settings
from app.provider import NVIDIAProvider


class SyntheticFields(BaseModel):
    records: list[dict[str,str]]


def assert_fixture_result(result):
    expected=json.loads((Path(__file__).parent/"fixtures"/"synthetic_multilingual_expected.json").read_text(encoding="utf-8"))["records"]
    actual=json.loads(result["text"])["records"]
    assert len(actual)==3
    assert [{k:r.get(k) for k in ("name","date","registration_number","location")} for r in actual]==expected


@pytest.mark.asyncio
async def test_primary_model_reads_synthetic_fixture():
    settings = get_settings()
    if os.getenv("RUN_LIVE_PROVIDER_TESTS") != "1":
        pytest.skip("Set RUN_LIVE_PROVIDER_TESTS=1 to spend a live NVIDIA request on synthetic data.")
    if not settings.nvidia_api_key:
        pytest.skip("NVIDIA_API_KEY is not configured; no model response is fabricated.")
    provider = NVIDIAProvider(settings)
    try:
        result = await provider.test_image(settings.nvidia_primary_model,
            (Path(__file__).parent / "fixtures" / "synthetic_multilingual.png").read_bytes(), "image/png")
        SyntheticFields.model_validate_json(result["text"])
        assert_fixture_result(result)
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_fallback_model_reads_synthetic_fixture():
    settings = get_settings()
    if os.getenv("RUN_LIVE_PROVIDER_TESTS") != "1":
        pytest.skip("Set RUN_LIVE_PROVIDER_TESTS=1 to spend a live NVIDIA fallback request on synthetic data.")
    if not settings.nvidia_api_key:
        pytest.skip("NVIDIA_API_KEY is not configured; no model response is fabricated.")
    provider = NVIDIAProvider(settings)
    try:
        result = await provider.test_image(settings.nvidia_fallback_model,
            (Path(__file__).parent / "fixtures" / "synthetic_multilingual.png").read_bytes(), "image/png")
        SyntheticFields.model_validate_json(result["text"])
        assert_fixture_result(result)
    finally:
        await provider.close()
