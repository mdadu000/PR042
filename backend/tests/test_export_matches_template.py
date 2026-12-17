"""Excel is the source of truth: layout, styles, formats and prompt column order."""
import asyncio
import io
import json

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from PIL import Image
from starlette.datastructures import UploadFile

from app import projects
from app.batches import BatchService
from app.config import Settings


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



async def test_export_matches_template_layout_styles_formats_and_prompt_order(tmp_path):
    provider = FakeProvider({
        "text": json.dumps({"records": [
            {"ID": "007", "Full name": "Ada", "Date": "1842-03-05", "Place ": "Lyon"},
            {"ID": "008", "Full name": "Grace", "Date": "1850-11-20", "Place ": "Paris"},
        ]}),
        "usage": {"prompt_tokens": 3, "completion_tokens": 2},
    })
    settings = Settings(_env_file=None, storage_dir=tmp_path, database_path=tmp_path / "test.db",
                        min_free_disk_gb=1, worker_concurrency=1, max_retries=0)
    service = BatchService(settings, provider)
    await service.initialize()
    try:
        wb = Workbook()
        ws = wb.active
        ws.title = "Records"
        ws.merge_cells("A1:D1")
        ws["A1"] = "Archive register"
        ws["A1"].font = Font(bold=True, size=14)
        headers = ["ID", "Full name", "Date", "Place "]
        for col, header in enumerate(headers, 1):
            cell = ws.cell(2, col, value=header)
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor="FFDD99")
        ws["A3"] = "007"
        ws["B3"] = "Example"
        ws["C3"] = "1842-01-01"
        ws["D3"] = "Example City"
        ws["A3"].number_format = "000"
        ws["C3"].number_format = "yyyy-mm-dd"
        ws["D3"].fill = PatternFill("solid", fgColor="DDEEFF")
        ws.column_dimensions["A"].width = 14
        ws.column_dimensions["B"].width = 25
        ws.column_dimensions["C"].width = 14
        ws.column_dimensions["D"].width = 20
        ws.freeze_panes = "A3"
        ws["F10"] = "Fixed footer note"  # fixed cell outside the output table columns
        buf = io.BytesIO(); wb.save(buf)

        guide = {"fields": [
            {"name": "id", "type": "string", "zero_pad_width": 3, "required": True},
            {"name": "name", "type": "string", "required": True},
            {"name": "date", "type": "string", "format": "yyyy-mm-dd"},
            {"name": "place", "type": "string"},
        ], "rules": ["Write one record per row."]}
        project = await projects.prepare(
            service, "Layout",
            UploadFile(io.BytesIO(json.dumps(guide).encode()), filename="g.json"),
            UploadFile(io.BytesIO(buf.getvalue()), filename="ref.xlsx"))
        template = project["template"]
        sheet = template["sheets"][0]
        assert sheet["header_row"] == 2 and [h for h in sheet["headers"] if h] == ["ID", "Full name", "Date", "Place "]
        assert sheet["freeze"] == "A3"
        assert sheet["column_widths"]["B"] == 25
        assert "A1:D1" in sheet["merged"]
        mapping = {"ID": "id", "Full name": "name", "Date": "date", "Place ": "place"}
        mappings = {c["key"]: mapping[c["header"]] for c in template["columns"]}
        await projects.approve(service, project["project_id"],
                               projects.Approval(version=project["version"], reviewed=True, mappings=mappings))
        profile = await projects.profile(service, project["project_id"], project["version"])
        spec = projects.extraction_spec(profile)
        # Explicit field_id -> column map in workbook column order.
        assert [(c["field_id"], c["column_letter"], c["header"]) for c in spec["column_map"]] == [
            ("ID", "A", "ID"), ("Full name", "B", "Full name"), ("Date", "C", "Date"), ("Place ", "D", "Place ")]
        # The per-page prompt uses the workbook header text in column order.
        prompt = projects.inference_spec(spec, "scan1.png")
        text = "\n".join(prompt["rules"])
        assert 'column A "ID"' in text and 'column B "Full name"' in text
        assert 'column C "Date"' in text and 'column D "Place "' in text
        assert text.index('column A "ID"') < text.index('column B "Full name"') < \
            text.index('column C "Date"') < text.index('column D "Place "')

        batch_id = (await projects.launch(service, project["project_id"], projects.Launch(
            version=project["version"], external_authorized=True, free_usage_confirmed=True,
            models=["first:vision"], budget=10)))["batch_id"]
        image = io.BytesIO(); Image.new("RGB", (32, 32), (1, 2, 3)).save(image, "PNG")
        await service.add_upload(batch_id, UploadFile(io.BytesIO(image.getvalue()), filename="scan1.png"))
        await asyncio.wait_for(service.queue.join(), 10)
        assert (await service.batch_status(batch_id))["counts"]["complete"] == 1
        out = load_workbook(io.BytesIO(await service.export_workbook(batch_id)))
        exported = out["Records"]
        # Sheet layout preserved.
        assert exported["A1"].value == "Archive register"
        assert "A1:D1" in {str(r) for r in exported.merged_cells.ranges}
        assert exported.freeze_panes == "A3"
        assert exported.column_dimensions["A"].width == 14
        assert exported.column_dimensions["B"].width == 25
        assert exported.column_dimensions["C"].width == 14
        assert exported.column_dimensions["D"].width == 20
        # Headers (including trailing space and case) unchanged; styles preserved.
        assert [exported.cell(2, c).value for c in range(1, 5)] == headers
        assert exported["A2"].font.bold is True
        assert exported["A2"].fill.fgColor.rgb.endswith("FFDD99")
        # Values in the correct template cells with template number formats.
        assert exported["A3"].value == "007" and exported["A3"].number_format == "000"
        assert exported["B3"].value == "Ada"
        assert str(exported["C3"].value)[:10] == "1842-03-05" and exported["C3"].number_format == "yyyy-mm-dd"
        assert exported["D3"].value == "Lyon" and exported["D3"].fill.fgColor.rgb.endswith("DDEEFF")
        assert exported["A4"].value == "008" and exported["A4"].number_format == "000"
        assert exported["B4"].value == "Grace"
        assert str(exported["C4"].value)[:10] == "1850-11-20" and exported["C4"].number_format == "yyyy-mm-dd"
        assert exported["D4"].value == "Paris"
        # Fixed cells outside the output table columns survive export.
        assert exported["F10"].value == "Fixed footer note"
    finally:
        await service.close()
