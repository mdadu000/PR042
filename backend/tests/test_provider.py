import json
from pathlib import Path

from PIL import Image, ImageDraw
from pydantic import ValidationError

from app.config import Settings
from app.main import ExtractRequest, _mime_and_validate
from app.provider import _strict_openai_schema
from app.ai_engine import _google_schema


def test_synthetic_fixture_and_validation():
    fixture = Path(__file__).parent / "fixtures" / "synthetic_record.png"
    assert fixture.exists()
    assert _mime_and_validate(fixture.read_bytes(), "image/png") == "image/png"
    req = ExtractRequest(guidelines="Read exactly", fields=["name", "date", "location"])
    assert req.fields == ["name", "date", "location"]


def test_invalid_request_rejected():
    try:
        ExtractRequest(guidelines="", fields=[])
    except ValidationError:
        return
    assert False, "Empty extraction request should fail validation"


def test_synthetic_content():
    image = Image.open(Path(__file__).parent / "fixtures" / "synthetic_record.png")
    assert image.size[0] >= 300 and image.size[1] >= 150


def test_multilingual_benchmark_manifest_has_checked_expected_values():
    root=Path(__file__).parents[2]/"benchmarks"/"fixtures"
    manifest=json.loads((root/"manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["cases"])==10
    assert {case["language"] for case in manifest["cases"]}>={"French","Spanish","Italian"}
    assert any("handwriting-style" in case["style"] for case in manifest["cases"])
    assert any(case["expected_record_count"]>1 for case in manifest["cases"])
    assert all((root/case["image"]).is_file() for case in manifest["cases"])
    assert manifest["cases"][0]["records"][0]["name"]=="Élodie Martin"


def test_provider_schema_transforms_keep_nullable_fields_valid_and_drop_unsupported_keywords():
    source={"type":"object","properties":{"required":{"type":"string"},"optional":{"type":"string"}},"required":["required"],"additionalProperties":False}
    strict=_strict_openai_schema(source)
    assert strict["required"]==["required","optional"]
    assert strict["properties"]["optional"]["type"]==["string","null"]
    google=_google_schema(strict)
    assert "additionalProperties" not in google
    assert google["type"]=="OBJECT"
    assert google["properties"]["optional"]["type"]=="STRING"
    assert google["properties"]["optional"]["nullable"] is True
