"""P14_042 / Series 63448 compiles locally from the fixture PDFs and workbook (zero cloud calls)."""
import json

import pytest
from openpyxl import Workbook, load_workbook

from app import p14_042, projects
from app.batches import BatchService
from p14_helpers import (HEADERS_FIXTURE, REFERENCE, RecordingProvider, approve_p14, file,
                         headers_from_fixture, make_settings, prepare_p14, workbook_bytes)


async def test_compile_p14_fixture_has_92_columns_scopes_and_zero_provider_calls(tmp_path):
    provider = RecordingProvider()
    service = BatchService(make_settings(tmp_path), provider)
    await service.initialize()
    try:
        project = await prepare_p14(service)
        headers = headers_from_fixture()
        assert [c["header"] for c in project["template"]["columns"]] == headers
        assert len(headers) == 92 and headers[0] == "ImageName" and headers[-1] == "Spouse Mother Death Place"
        assert project["p14"]["project"] == "P14_042" and project["p14"]["series"] == "63448"
        counts = project["p14"]["scope_counts"]
        assert counts == {"B": 40, "M": 81, "D": 53, "XM": 76, "XN": 76, "O": 1}
        assert set(project["p14"]["notes_codes"]) == {"ID", "N", "J", "A", "D", "O"}
        assert project["p14"]["restricted_headers"] == ["Mother Maiden Name", "Header Language", "Doctype"]
        assert project["mappings"]["Mother Maiden Name"] == "Mother Maiden Name"
        assert project["mappings"]["Doctype"] == "Doctype"
        assert all(project["mappings"][c["key"]] for c in project["template"]["columns"])
        assert project["guide"]["warnings"] == []
        # Appendix A DoNotKey exclusions are compiled from the guideline.
        exclusions = project["guide"]["exclusion_lists"]
        assert exclusions and len(exclusions[0]["values"]) == 1869
        assert exclusions[0]["match_mode"] == "do_not_key"
        # Local compilation only: no provider call happened.
        assert provider.calls == 0
        profile = await approve_p14(service, project, series_id="63448.IDX.018")
        assert provider.calls == 0
        spec = projects.extraction_spec(profile)
        assert len(spec["fields"]) == 92
        assert [f["header"] for f in spec["fields"]] == headers
        assert [f["name"] for f in spec["fields"][:5]] == ["ImageName", "DocType", "HeaderLanguage", "Notes", "SelfNamePrefix"]
        assert spec["p14"]["batch_restricted_eligible"] is True
        assert len(spec["column_map"]) == 92
        # Deterministic compiled validators are cached under storage/projects/<version>/<digest>/.
        folder = tmp_path / "projects" / projects.VERSION / project["digest"]
        validators = json.loads((folder / "validators.json").read_text(encoding="utf-8"))
        assert validators["p14_042"]["project"] == "P14_042"
        assert len(validators["fields"]) == 92
        assert (folder / "spec.json").is_file()
        # The prompt is built from the workbook column map in workbook order.
        prompt = projects.inference_spec(spec, "scan_1.jpg")
        text = "\n".join(prompt["rules"])
        assert (text.index('Field id "DocType"') < text.index('Field id "HeaderLanguage"')
                < text.index('Field id "Notes"') < text.index('Field id "SelfNamePrefix"'))
        assert "Baptism is recorded as Event Type Birth" in text
        assert "Burial is recorded as Event Type Death" in text
        assert "leave Mother Maiden Name, Header Language and Doctype blank" not in text
    finally:
        await service.close()


async def test_digest_is_stable_and_bounded_to_guidelines_and_reference(tmp_path):
    service = BatchService(make_settings(tmp_path), RecordingProvider())
    await service.initialize()
    try:
        first = await prepare_p14(service)
        second = await prepare_p14(service)
        assert first["digest"] == second["digest"]
        # A different reference workbook (new bytes) produces a new cache key.
        wb = load_workbook(REFERENCE)
        wb["Sheet1"]["A1"] = "ImageName"
        changed = await prepare_p14(service, reference=file("excelformat.xlsx", workbook_bytes(wb)))
        assert changed["digest"] != first["digest"]
    finally:
        await service.close()


async def test_approval_requires_series_id_and_rejects_workbook_mismatch(tmp_path):
    service = BatchService(make_settings(tmp_path), RecordingProvider())
    await service.initialize()
    try:
        project = await prepare_p14(service)
        with pytest.raises(ValueError, match="batch/series ID"):
            await projects.approve(service, project["project_id"], projects.Approval(
                version=project["version"], reviewed=True, mappings=project["mappings"], series_id=""))
        # Ineligible series IDs are allowed but mark the three restricted fields as not keyable.
        profile = await approve_p14(service, project, series_id="63448.IDX.099")
        assert projects.extraction_spec(profile)["p14"]["batch_restricted_eligible"] is False

        headers = headers_from_fixture()
        wb = Workbook()
        wb.active.title = "Sheet1"
        wb.active.append([("First Name" if h == "Given Name" else h) for h in headers])
        broken = await prepare_p14(service, reference=file("excelformat.xlsx", workbook_bytes(wb)))
        assert any("First Name" in warning or "Given Name" in warning for warning in broken["guide"]["warnings"])
        with pytest.raises(ValueError, match="canonical field map"):
            await projects.approve(service, broken["project_id"], projects.Approval(
                version=broken["version"], reviewed=True, mappings=broken["mappings"],
                series_id="63448.IDX.016"))
    finally:
        await service.close()
