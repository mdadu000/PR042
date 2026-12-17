"""Guideline interpretation is local only: zero provider calls in prepare/approve."""
import io
import json
from unittest.mock import AsyncMock

from openpyxl import Workbook
from starlette.datastructures import UploadFile

from app import projects
from app.batches import BatchService
from app.config import Settings


def file(name, raw):
    return UploadFile(io.BytesIO(raw), filename=name)


def workbook(wb):
    data = io.BytesIO()
    wb.save(data)
    return data.getvalue()


class NoCloudProvider:
    def __init__(self):
        self.extract_spec = AsyncMock(side_effect=AssertionError("provider must not be called"))
        self.interpret_guidelines = AsyncMock(side_effect=AssertionError("provider must not be called"))
        self.verified_models = lambda: ["nvidia:vision"]


def reference():
    ref = Workbook()
    ref.active.append(["ImageName", "ID", "Name", "Date"])
    ref.active.append(["example.png", "007", "Private Example", "1900-01-01"])
    ref.active["B2"].number_format = "000"
    return ref


GUIDE = (b"# Project DEMO_100\n| Field | Description |\n| ID | Keep leading zeros. |\n"
         b"| Name | Full name as written. |\n| Date | Keep the date as written. |\nPreserve accents.\n")


async def test_prepare_and_approve_make_zero_provider_calls_and_digest_is_stable(tmp_path):
    provider = NoCloudProvider()
    service = BatchService(Settings(_env_file=None, storage_dir=tmp_path, database_path=tmp_path / "test.db",
                                    min_free_disk_gb=1, worker_concurrency=1), provider)
    await service.initialize()
    try:
        first = await projects.prepare(service, "Local only", guideline_files=[file("rules.md", GUIDE)],
                                       ref_file=file("reference.xlsx", workbook(reference())), selected="DEMO_100")
        assert first["status"] == "review"
        assert first["digest"] and first["guide"]["digest"] == first["digest"]
        provider.extract_spec.assert_not_awaited()
        provider.interpret_guidelines.assert_not_awaited()
        async with service._db() as db:
            assert (await db.execute_fetchall("SELECT COUNT(*) FROM requests"))[0][0] == 0

        mappings = {key: value or "@filename" for key, value in first["mappings"].items()}
        await projects.approve(service, first["project_id"],
                               projects.Approval(version=first["version"], reviewed=True, mappings=mappings))
        approved = await projects.profile(service, first["project_id"], first["version"])
        spec = projects.extraction_spec(approved)
        names = {field["name"] for field in spec["fields"]}
        assert {"ID", "Name", "Date"}.issubset(names)
        for field in spec["fields"]:
            assert field["type"] and field.get("description")
        assert spec["multiple_records_per_image"] is True
        assert spec["guideline_digest"] == first["digest"]
        assert any("Preserve accents" in rule for rule in spec["rules"])
        assert "Keep leading zeros" in json.dumps(spec["fields"])
        # No external call or request ledger row was created by interpretation.
        provider.extract_spec.assert_not_awaited()
        async with service._db() as db:
            assert (await db.execute_fetchall("SELECT COUNT(*) FROM requests"))[0][0] == 0

        # Same inputs under a new name reuse the cached local spec and keep the same digest.
        second = await projects.prepare(service, "Local only copy", guideline_files=[file("rules.md", GUIDE)],
                                        ref_file=file("reference.xlsx", workbook(reference())), selected="DEMO_100")
        assert second["digest"] == first["digest"]
        assert second["project_id"] != first["project_id"]
        provider.extract_spec.assert_not_awaited()
    finally:
        await service.close()
