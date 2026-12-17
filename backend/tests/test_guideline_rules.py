"""Guidelines-as-code: pure rule checks and in-code enforcement of model output."""
import asyncio
import io
import json

from openpyxl import Workbook, load_workbook
from PIL import Image
from starlette.datastructures import UploadFile

from app import projects
from app.batches import BatchService
from app.config import Settings
from app.rules import (build_rule_table, check_allowed, check_evidence, check_example_mask,
                       check_format, check_range, check_regex, check_type, check_zero_pad,
                       continuation_matches, duplicate_action, enforce_record, validate_value)


def test_type_rule_pass_and_fail():
    assert check_type("integer", 7) is None
    assert check_type("integer", "7") == "type_mismatch"
    assert check_type("string", "Ada") is None
    assert check_type("string", 7) == "type_mismatch"
    assert check_type("number", 1.5) is None
    assert check_type("number", True) == "type_mismatch"


def test_format_rule_pass_and_fail():
    assert check_format("yyyy-mm-dd", "1842-03-05") is None
    assert check_format("yyyy-mm-dd", "05/03/1842") == "format_mismatch"
    assert check_format("uppercase", "LYON") is None
    assert check_format("uppercase", "Lyon") == "format_mismatch"
    assert check_format("", "anything") is None  # descriptive, not a strict rule


def test_zero_pad_rule_pass_and_fail():
    assert check_zero_pad(3, "007") is None
    assert check_zero_pad(3, "7") == "zero_pad_mismatch"
    assert check_zero_pad(3, "0007") == "zero_pad_mismatch"
    assert check_zero_pad(None, "7") is None


def test_allowed_values_rule_pass_and_fail():
    assert check_allowed(["Lyon", "Paris"], "Lyon") is None
    assert check_allowed(["Lyon", "Paris"], "Nice") == "not_allowed"
    assert check_allowed(None, "anything") is None


def test_min_max_rule_pass_and_fail():
    assert check_range(15, 1, 31, "integer") is None
    assert check_range(0, 1, 31, "integer") == "out_of_range"
    assert check_range(40, 1, 31, "integer") == "out_of_range"
    assert check_range("Ada", 2, 10, "string") is None
    assert check_range("A", 2, 10, "string") == "out_of_range"


def test_regex_rule_pass_and_fail():
    assert check_regex(r"[A-Z]{2}-\d{3}", "AB-123") is None
    assert check_regex(r"[A-Z]{2}-\d{3}", "ab-123") == "regex_mismatch"
    assert check_regex("", "anything") is None


def test_evidence_rule_pass_and_fail():
    assert check_evidence("007", ["Record N° 007, Ada"]) is None
    assert check_evidence("008", ["Record N° 007, Ada"]) == "not_in_evidence"
    assert check_evidence("anything", []) is None  # not enforced without evidence


def test_example_mask_rule_pass_and_fail():
    assert check_example_mask("XXX", ["XXX"], ["text XXX visible"]) is None
    assert check_example_mask("XXX", ["XXX"], ["no mask here"]) == "example_mask_value"
    assert check_example_mask("999", ["XXX"], ["visible 999"]) is None


def test_continuation_key_rule_pass_and_fail():
    key = "id"
    assert continuation_matches({"id": "007"}, {"id": "007"}, key) is True
    assert continuation_matches({"id": "007"}, {"id": "008"}, key) is False
    assert continuation_matches({"id": "007"}, {"id": ""}, key) is False
    assert continuation_matches(None, {"id": "007"}, key) is False
    assert continuation_matches({"id": "007"}, {"id": None}, key) is True  # complementary fragment


def test_duplicate_policy_rule_pass_and_fail():
    assert duplicate_action("skip", False) == "keep"
    assert duplicate_action("skip", True) == "skip"
    assert duplicate_action("classify", True) == "classify"
    assert duplicate_action("classify", False) == "keep"


def test_validate_value_runs_rules_in_order_and_returns_reason():
    rule = {"type": "string", "format": "digits", "zero_pad_width": 3, "allowed_values": ["007"],
            "regex": r"\d{3}"}
    assert validate_value(rule, "007") == ("007", None)
    assert validate_value(rule, "7") == (None, "zero_pad_mismatch")
    assert validate_value(rule, None) == (None, None)


def test_enforce_record_nulls_bad_fields_and_keeps_raw_debug_value():
    spec = {"fields": [
        {"name": "id", "field_id": "id", "binding": "id", "type": "string", "zero_pad_width": 3, "address": "S!A"},
        {"name": "name", "field_id": "name", "binding": "name", "type": "string", "required": True, "address": "S!B"},
    ], "examples": []}
    row = {"id": "7", "name": "Ada", "_evidence": ["N° 7 Ada"]}
    reasons = enforce_record(row, spec)
    assert reasons == ["id:zero_pad_mismatch"]
    assert row["id"] is None
    assert row["_raw_values"] == {"id": "7"}
    assert "zero_pad_mismatch" in row["_unresolved_reasons"][0]
    assert row["name"] == "Ada"


class FakeProvider:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0

    def configured_providers(self):
        return ["first"]

    def verified_models(self):
        return ["first:vision"]

    async def extract_spec(self, model, image, mime, spec):
        self.calls += 1
        return self.responses.pop(0)



async def test_compiled_rules_enforced_in_code_without_calling_provider(tmp_path):
    provider = FakeProvider({
        "text": json.dumps({"records": [
            {"ID": "7", "Name": "Ada", "Location": "lyon", "Day": 40},
            {"ID": "008", "Name": "Grace", "Location": "PARIS", "Day": 12},
        ]}),
        "usage": {"prompt_tokens": 3, "completion_tokens": 2},
    })
    settings = Settings(_env_file=None, storage_dir=tmp_path, database_path=tmp_path / "test.db",
                        min_free_disk_gb=1, worker_concurrency=1, max_retries=0)
    service = BatchService(settings, provider)
    await service.initialize()
    try:
        wb = Workbook()
        wb.active.append(["ID", "Name", "Location", "Day"])
        wb.active.append(["example", "007", "Example", "1"])
        wb.active["A2"].number_format = "000"
        guide = {"fields": [
            {"name": "id", "type": "string", "zero_pad_width": 3, "required": True},
            {"name": "name", "type": "string", "required": True},
            {"name": "location", "type": "string", "format": "uppercase"},
            {"name": "day", "type": "integer", "min": 1, "max": 31},
        ], "rules": ["Columns follow the reference workbook."]}
        data = io.BytesIO(); wb.save(data)
        ref = UploadFile(io.BytesIO(data.getvalue()), filename="ref.xlsx")
        g = UploadFile(io.BytesIO(json.dumps(guide).encode()), filename="g.json")
        project = await projects.prepare(service, "Rules", g, ref)
        mappings = {c["key"]: {"ID": "id", "Name": "name", "Location": "location", "Day": "day"}[c["header"]]
                    for c in project["template"]["columns"]}
        await projects.approve(service, project["project_id"],
                               projects.Approval(version=project["version"], reviewed=True, mappings=mappings))
        # Guideline compilation made zero provider calls.
        assert provider.calls == 0
        # Deterministic compiled rule table is cached under storage/projects/<version>/<digest>/.
        folder = tmp_path / "projects" / project["compiler"] / project["digest"]
        compiled = json.loads((folder / "validators.json").read_text(encoding="utf-8"))
        assert {f["field_id"] for f in compiled["fields"]} == {"ID", "Name", "Location", "Day"}
        assert (folder / "spec.json").is_file()
        batch_id = (await projects.launch(service, project["project_id"], projects.Launch(
            version=project["version"], external_authorized=True, free_usage_confirmed=True,
            models=["first:vision"], budget=10)))["batch_id"]
        image = io.BytesIO(); Image.new("RGB", (32, 32), (1, 2, 3)).save(image, "PNG")
        await service.add_upload(batch_id, UploadFile(io.BytesIO(image.getvalue()), filename="scan1.png"))
        await asyncio.wait_for(service.queue.join(), 10)
        assert provider.calls == 1
        rows = await service.results(batch_id)
        first, second = rows
        assert first["ID"] is None and first["Location"] is None and first["Day"] is None
        assert first["_raw_values"] == {"ID": "7", "Location": "lyon", "Day": 40}
        reasons = set(first["_unresolved_reasons"])
        assert {"ID:zero_pad_mismatch", "Location:format_mismatch", "Day:out_of_range"} <= reasons
        assert second["ID"] == "008" and second["Location"] == "PARIS" and second["Day"] == 12
        status = await service.batch_status(batch_id)
        assert status["counts"]["unresolved"] == 1
        exported = load_workbook(io.BytesIO(await service.export_workbook(batch_id)))
        values = list(exported.active.values)
        assert values[1][0] is None and values[1][2] is None
        assert values[2][0] == "008"
    finally:
        await service.close()
