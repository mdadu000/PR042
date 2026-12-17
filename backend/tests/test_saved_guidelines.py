import pytest

pytest.skip("Legacy cloud guideline workflow removed in the guidelines-first redesign.", allow_module_level=True)

"""Isolated library integration checks. Never use a running server's database or keys."""
import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from openpyxl import Workbook, load_workbook
from PIL import Image
from pydantic import ValidationError

from app import main
from app.batches import BatchService
from app.config import Settings
from app.saved_guidelines import GuidelineChanged, snapshot
from app.schemas import ExtractionSpec


def book(sheet, headers):
    wb = Workbook()
    wb.active.title = sheet
    wb.active.append(headers)
    wb.active.append(["EXAMPLE"] * len(headers))
    stream = io.BytesIO()
    wb.save(stream)
    return stream.getvalue()


def scan(index):
    stream = io.BytesIO()
    Image.new("RGB", (32, 24), (index, 5, 20)).save(stream, format="PNG")
    return stream.getvalue()


RULES = {"fields": [{"name":"DocType","required":True}, {"name":"Doctype","required":True},
                     {"name":"Note"}], "rules":["Preserve both kinds of document type."],
         "dictionaries":{"Note":{"Age":"Âge"}}, "language_policy":"Preserve accents."}
ROW = {"DocType":"Birth","Doctype":"BIRTH","Note":"Age","_evidence":["Birth"]}


async def test_saved_context_survives_restart_and_two_workbooks(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, storage_dir=tmp_path, database_path=tmp_path/"library.db",
                        min_free_disk_gb=1, worker_concurrency=1)
    provider = SimpleNamespace(
        interpret_guidelines=AsyncMock(return_value={"text":json.dumps(RULES)}),
        extract_spec=AsyncMock(return_value={"text":json.dumps({"records":[ROW]}),"provider":"offline","model":"example"}))
    service = BatchService(settings,provider)
    await service.initialize()
    try:
        source = tmp_path/"instructions.txt"
        source.write_text("Two kinds of document type.")
        spec_id, _, _ = await service.interpret_guidelines_path(source,source.name)
        async with service._db() as db:
            await db.execute("INSERT INTO guideline_sections VALUES ('partial','part1','text','section 1','{}',CURRENT_TIMESTAMP)")
            await db.execute("INSERT INTO guideline_cache VALUES ('bad','invalid','{}','invalid.xlsx',CURRENT_TIMESTAMP)")
            await db.commit()
    finally:
        await service.close()

    service = BatchService(settings,provider)
    monkeypatch.setattr(main,"settings",settings)
    monkeypatch.setattr(main,"batch_service",service)
    await service.initialize()
    try:
        async with AsyncClient(transport=ASGITransport(app=main.app),base_url="http://test") as client:
            library=(await client.get("/api/guidelines")).json()["guidelines"]
            assert [item["spec_id"] for item in library]==[spec_id]
            assert library[0]["source_name"]=="instructions.txt" and library[0]["field_count"]==3
            assert "rules" not in library[0] and "spec" not in library[0]
            assert (await client.get("/api/guidelines/bad")).status_code==422
            assert (await client.get("/api/guidelines/missing")).status_code==404
            saved_url="/api/guidelines/"+spec_id
            first=(await client.get(saved_url)).json()
            assert first["spec"]["rules"]==RULES["rules"]
            # Saved manual corrections are part of future extractions.
            edits=dict(first["spec"],dictionaries=RULES["dictionaries"])
            updated=await client.put(saved_url,json=edits,headers={"If-Match":first["revision"]})
            assert updated.status_code==200
            assert (await client.put(saved_url,json=edits,headers={"If-Match":first["revision"]})).status_code==409
            saved=(await client.get(saved_url)).json()
            assert saved["revision"]==updated.json()["revision"]
            batches=[]
            for index,(sheet,headers) in enumerate([("A",["DocType","Doctype","Note"]),("B",["Doctype","DocType"])]):
                template=book(sheet,headers)
                inspected=(await client.post("/api/templates/inspect",data={"spec_id":spec_id},
                    files={"file":("example.xlsx",template)})).json()
                form={"spec_id":spec_id, "mappings":json.dumps(inspected["suggested_mappings"]),
                      "guideline_revision":saved["revision"], "template_sha256":inspected["template_sha256"]}
                files={"template":("format.xlsx",template)}
                assert (await client.post("/api/batches/init",data=form,files=files)).status_code==422
                form["external_processing_authorized"]="true"
                assert (await client.post("/api/batches/init",data={**form,"guideline_revision":"stale"},files=files)).status_code==409
                changed=book(sheet,headers[::-1])
                assert (await client.post("/api/batches/init",data=form,files={"template":("format.xlsx",changed)})).status_code==422
                response=await client.post("/api/batches/init",data=form,files=files)
                assert response.status_code==201, response.text
                batch="/api/batches/"+response.json()["batch_id"]
                batches.append(batch)
                for page in range(6):
                    result=await client.post(batch+"/uploads",files={"file":(f"{page:05}.png",scan(page))})
                    assert result.status_code==202
                await asyncio.wait_for(service.queue.join(),timeout=10)
                assert (await client.get(batch)).json()["counts"]["complete"]==6
                assert (await client.get(saved_url)).json()==saved
                call=provider.extract_spec.await_args.args[3]
                assert call["rules"]==RULES["rules"] and call["dictionaries"]==RULES["dictionaries"]
            # Check both after the second template has been applied.
            for batch,expected in zip(batches,[("Birth","BIRTH","Âge"),("BIRTH","Birth")]):
                result=await client.get(batch+"/workbook?partial=false")
                output=load_workbook(io.BytesIO(result.content))
                assert list(output.active.values)[1:]==[expected]*6
                assert (await client.get(batch+"/results")).json()["verified"] is False
            assert provider.interpret_guidelines.await_count==1
            assert provider.extract_spec.await_count==12
    finally:
        await service.close()


@pytest.mark.parametrize("targets", [
    [None, "Sheet!Doctype", None],
    ["Sheet!DocType", "Sheet!DocType", None],
    ["Sheet!doctype", "Sheet!DocType", None],
    ["Wrong!DocType","Sheet!Doctype",None],
    ["Sheet!DocType","Sheet!Doctype"],
    ["Sheet!DocType","Sheet!Doctype","Sheet!Note"],
])
def test_invalid_bindings_are_rejected_before_inference(targets):
    template={"sheets":[{"name":"Sheet","headers":["DocType","Doctype","Note","Note"]}]}
    mapping=[{"field":f["name"],"column":col} for f,col in zip(RULES["fields"],targets)]
    with pytest.raises(ValueError):
        snapshot(json.dumps(RULES),template,json.dumps(mapping),None,False)


def test_warnings_and_stale_revisions_cannot_be_ignored():
    raw=json.dumps({**RULES,"coverage":{"complete":False},"selected_project_specification":"DEMO_042"})
    with pytest.raises(ValueError,match="warnings"):
        snapshot(raw,None,None,None,False)
    with pytest.raises(GuidelineChanged):
        snapshot(raw,None,None,"outdated",True)
    assert snapshot(raw,None,None,None,True)["selected_project_specification"]=="DEMO_042"


def test_only_approved_record_keys_and_types_are_valid():
    validator=ExtractionSpec.model_validate(RULES).validator()
    validator.model_validate(ROW,strict=True)
    for bad in ({**ROW,"extra":"guess"},{**ROW,"_model":"forged"},{**ROW,"Note":123},
                {**ROW,"_evidence":"wrong shape"},{**ROW,"field_1":"invented"}):
        with pytest.raises(ValidationError):
            validator.model_validate(bad,strict=True)
