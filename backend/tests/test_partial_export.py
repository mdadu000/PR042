"""Draft export keeps the template, includes every image, preserves extracted values and highlights unresolved image names."""
import asyncio
import csv
import io
import json

from openpyxl import Workbook, load_workbook
from PIL import Image
from starlette.datastructures import UploadFile

from app import projects
from app.batches import BatchService
from app.config import Settings


def reply(row):
    return {"text": json.dumps({"records": [row]}),
            "usage": {"prompt_tokens": 3, "completion_tokens": 2}}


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



async def test_draft_export_is_marked_includes_unresolved_rows_and_highlights_image_number(tmp_path):
    provider = FakeProvider(
        reply({"ID": "001", "Name": "Ada"}),
        reply({"ID": "7", "Name": "Grace"}),  # violates zero-pad width 3
    )
    settings = Settings(_env_file=None, storage_dir=tmp_path, database_path=tmp_path / "test.db",
                        min_free_disk_gb=1, worker_concurrency=1, max_retries=0)
    service = BatchService(settings, provider)
    await service.initialize()
    try:
        wb = Workbook()
        wb.active.title = "Data"
        wb.active.append(["ID", "Name", "ImageName"])
        wb.active.append(["007", "Example", "example.png"])
        wb.active["A2"].number_format = "000"
        buf = io.BytesIO(); wb.save(buf)
        guide = {"fields": [{"name": "id", "type": "string", "zero_pad_width": 3, "required": True},
                            {"name": "name", "type": "string", "required": True}]}
        project = await projects.prepare(
            service, "Partial",
            UploadFile(io.BytesIO(json.dumps(guide).encode()), filename="g.json"),
            UploadFile(io.BytesIO(buf.getvalue()), filename="ref.xlsx"))
        mappings = {c["key"]: {"ID": "id", "Name": "name", "ImageName": "@filename"}[c["header"]]
                    for c in project["template"]["columns"]}
        await projects.approve(service, project["project_id"],
                               projects.Approval(version=project["version"], reviewed=True, mappings=mappings))
        batch_id = (await projects.launch(service, project["project_id"], projects.Launch(
            version=project["version"], external_authorized=True, free_usage_confirmed=True,
            models=["first:vision"], budget=10)))["batch_id"]
        for n in (1, 2):
            image = io.BytesIO(); Image.new("RGB", (32, 32), (n, 2, 3)).save(image, "PNG")
            await service.add_upload(batch_id, UploadFile(io.BytesIO(image.getvalue()), filename=f"scan{n}.png"))
        await asyncio.wait_for(service.queue.join(), 10)
        status = await service.batch_status(batch_id)
        assert status["counts"]["complete"] == 1 and status["counts"]["unresolved"] == 1
        failed_doc = next(d for d in status["documents"] if d["source_name"] == "scan2.png")

        partial = await service.export_workbook(batch_id, partial=True)
        exported = load_workbook(io.BytesIO(partial))
        assert "Data" in exported.sheetnames and "__meta" in exported.sheetnames
        meta = {row[0]: row[1] for row in exported["__meta"].values}
        assert meta["partial"] is True and meta["rows"] == 2
        rows = list(exported["Data"].values)
        assert rows[0] == ("ID", "Name", "ImageName")
        assert rows[1] == ("001", "Ada", "scan1.png")
        assert len(rows) == 3  # every uploaded image is present, including unresolved pages
        assert rows[2][0] is None and rows[2][1] == "Grace" and rows[2][2] == "scan2.png"
        assert exported["Data"]["A2"].number_format == "000"
        assert exported["Data"]["C3"].fill.fill_type == "solid"
        assert exported["Data"]["C3"].fill.fgColor.rgb[-6:] == "FF0000"
        assert exported["Data"]["C2"].fill.fill_type != "solid"
        # Full export still keeps both records without raw debug values in columns.
        full = load_workbook(io.BytesIO(await service.export_workbook(batch_id)))
        assert len(list(full["Data"].values)) == 3
        assert full["Data"]["A3"].value is None
        assert full["Data"]["B3"].value == "Grace"
        assert full["Data"]["A3"].number_format == "000"
        assert "_raw_values" not in str(list(full["Data"].values))

        issue = (await service.issue_csv(batch_id)).decode("utf-8-sig")
        parsed = list(csv.DictReader(io.StringIO(issue)))
        assert list(parsed[0].keys()) == ["Batch ID", "Document ID", "Source filename", "Page", "Field ID",
                                          "Workbook column", "Reason code", "Issue", "Raw model value",
                                          "Unverified record"]
        cell = next(row for row in parsed if row["Field ID"] == "ID")
        assert cell["Batch ID"] == batch_id
        assert cell["Document ID"] == failed_doc["id"]
        assert cell["Source filename"] == "scan2.png"
        assert cell["Workbook column"] == "A ID"
        assert cell["Reason code"] == "zero_pad_mismatch"
        assert cell["Raw model value"] == "7"
        assert "zero" in cell["Issue"].lower() or "leading zeros" in cell["Issue"].lower()
    finally:
        await service.close()


async def test_unresolved_highlight_does_not_spread_to_resolved_rows(tmp_path):
    provider = FakeProvider(
        reply({"ID": "7", "Name": "Grace"}),  # unresolved first row
        reply({"ID": "002", "Name": "Ada"}),
    )
    settings = Settings(_env_file=None, storage_dir=tmp_path, database_path=tmp_path / "test.db",
                        min_free_disk_gb=1, worker_concurrency=1, max_retries=0)
    service = BatchService(settings, provider)
    await service.initialize()
    try:
        wb = Workbook()
        wb.active.title = "Data"
        wb.active.append(["ID", "Name", "ImageName"])
        buf = io.BytesIO(); wb.save(buf)
        guide = {"fields": [{"name": "id", "type": "string", "zero_pad_width": 3, "required": True},
                            {"name": "name", "type": "string", "required": True}]}
        project = await projects.prepare(
            service, "Spread",
            UploadFile(io.BytesIO(json.dumps(guide).encode()), filename="g.json"),
            UploadFile(io.BytesIO(buf.getvalue()), filename="ref.xlsx"))
        mappings = {c["key"]: {"ID": "id", "Name": "name", "ImageName": "@filename"}[c["header"]]
                    for c in project["template"]["columns"]}
        await projects.approve(service, project["project_id"],
                               projects.Approval(version=project["version"], reviewed=True, mappings=mappings))
        batch_id = (await projects.launch(service, project["project_id"], projects.Launch(
            version=project["version"], external_authorized=True, free_usage_confirmed=True,
            models=["first:vision"], budget=10)))["batch_id"]
        for n in (1, 2):
            image = io.BytesIO(); Image.new("RGB", (32, 32), (n, 5, 7)).save(image, "PNG")
            await service.add_upload(batch_id, UploadFile(io.BytesIO(image.getvalue()), filename=f"scan{n}.png"))
        await asyncio.wait_for(service.queue.join(), 10)
        exported = load_workbook(io.BytesIO(await service.export_workbook(batch_id, partial=True)))
        sheet = exported["Data"]
        assert sheet["C2"].value == "scan1.png" and sheet["C2"].fill.fgColor.rgb[-6:] == "FF0000"
        assert sheet["C3"].value == "scan2.png" and sheet["C3"].fill.fill_type != "solid"
    finally:
        await service.close()
