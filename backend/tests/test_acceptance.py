import pytest

pytest.skip("Legacy cloud guideline workflow removed in the guidelines-first redesign.", allow_module_level=True)

"""Offline regression coverage for the cases encountered during live acceptance."""
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openpyxl import Workbook, load_workbook
from PIL import Image
from starlette.datastructures import UploadFile

from app.ai_engine import _retry_failure
from app.batches import BatchService, _discover_project_specs, _parse_guideline_response, suggest_mappings
from app.config import Settings
from app.provider import ProviderError


def service_at(path, provider):
    return BatchService(Settings(_env_file=None, storage_dir=path, database_path=path/"test.sqlite3",
                                 min_free_disk_gb=1, worker_concurrency=1, max_retries=1), provider)


def test_bounded_repair_and_ambiguous_column_matching():
    response = _parse_guideline_response({'text':'{"fields":[{"name":"comma,}"},],}'}, '1')
    assert response.fields[0].name == "comma,}"
    template = {"sheets":[{"name":"Data","headers":["DocType","Doctype","age"]}]}
    fields = [{"name":"doctype"},{"name":"DocType"},{"name":"Doctype"},{"name":"age","skip_output":True}]
    assert [m["column"] for m in suggest_mappings(fields, template)] == [None,"Data!DocType","Data!Doctype",None]


async def test_adaptive_split_saves_both_halves_and_reuses_first_half(tmp_path):
    provider = SimpleNamespace(interpret_guidelines=AsyncMock(side_effect=[
        {"finish_reason":"length"}, {"text":"{"},
        {"text":'{"fields":[{"name":"DocType"}]}'},
        ProviderError("Quota exhausted", quota_exhausted=True),
        {"text":'{"fields":[{"name":"Doctype"}]}'},
    ]))
    source=tmp_path/"long.txt"
    source.write_text("First instruction.\n"*55+"Later instruction.\n"*55)
    service=service_at(tmp_path,provider)
    await service.initialize()
    try:
        with pytest.raises(ProviderError) as error:
            await service.interpret_guidelines_path(source,source.name)
        assert error.value.section == "text section 1.2"
        assert error.value.completed_sections == 1
        _,spec,cached=await service.interpret_guidelines_path(source,source.name)
        assert not cached and spec["coverage"]["adaptive_splits"]==1
        assert [f["name"] for f in spec["fields"]]==["DocType","Doctype"]
        calls=provider.interpret_guidelines.await_args_list
        assert len(calls)==5 and calls[3].args==calls[4].args
        assert calls[2].args[1]+calls[3].args[1]==calls[0].args[1]
    finally:
        await service.close()


async def test_project_and_model_must_match_for_reuse(tmp_path):
    lines=["Project DEMO_036", "Project DEMO_042", "Historical image HIST_1234_00003"]
    source=tmp_path/"Sample guideline for DEMO_042.xlsx"
    assert _discover_project_specs(lines,source.name)==["DEMO_036","DEMO_042"]
    wb=Workbook()
    for line in lines:
        wb.active.append([line])
    wb.save(source)
    provider=SimpleNamespace(interpret_guidelines=AsyncMock(return_value={"text":'{"fields":[{"name":"age"}]}'}))
    service=service_at(tmp_path,provider)
    await service.initialize()
    async def interpret(code):
        return await service.interpret_guidelines_path(source,source.name,project_selector=AsyncMock(return_value=code))
    try:
        first=await interpret("DEMO_036")
        second=await interpret("DEMO_042")
        assert not first[2] and not second[2] and first[0]!=second[0]
        assert (await interpret("DEMO_042"))[2]
        service.settings.max_completion_tokens-=100
        assert not (await interpret("DEMO_042"))[2]
        service.settings.nvidia_primary_model="different-model"
        assert not (await interpret("DEMO_042"))[2]
    finally:
        await service.close()


def image_file(number):
    data=io.BytesIO()
    Image.new("RGB",(32,32),(number,0,0)).save(data,format="PNG")
    data.seek(0)
    return UploadFile(file=data,filename=f"{number:05}.png")


def response(*rows):
    return {"text":json.dumps({"records":list(rows)}),"provider":"offline","model":"test"}


async def prepare(service, spec, count):
    await service.initialize()
    service.provider_ready.clear()
    async with service._db() as db:
        await db.execute("INSERT INTO guideline_cache(id,checksum,spec_json,source_name) VALUES('guide','test',?,'guide.txt')",
                         (json.dumps(spec),))
        await db.commit()
    batch=(await service.initialize_batch("guide",external_authorized=True))["batch_id"]
    for n in range(count):
        await service.add_upload(batch,image_file(n+1))
    return batch,[doc["id"] for doc in (await service.batch_status(batch))["documents"]]


async def test_local_rules_preserve_partial_values_evidence_and_snapshot(tmp_path):
    spec={"fields":[{"name":"id"},{"name":"name","required":True},{"name":"date"},{"name":"age"}],
          "adjacent_record_key":"id","allow_empty_records":True,"dictionaries":{"name":{"Elodie":"Élodie"}}}
    first={"id":"001","name":"Elodie","date":None,"age":"vingt et un ans"}
    continuation={"id":"001","name":None,"date":"2 floréal an III","age":None}
    provider=SimpleNamespace(extract_spec=AsyncMock(side_effect=[
        response(first),response(continuation),response(),response(first),response(dict(first,name="Other"))]))
    service=service_at(tmp_path,provider)
    try:
        batch,docs=await prepare(service,spec,5)
        await service.cancel(batch)
        assert (await service.batch_status(batch))["counts"]["cancelled"]==5
        assert (await service.resume_batch(batch))["queued"]==5
        async with service._db() as db:
            await db.execute("UPDATE guideline_cache SET spec_json=?",(json.dumps({"fields":[{"name":"edited"}]}),))
            await db.commit()
        for doc in docs:
            await service.process_document(doc)
        assert (await service.batch_status(batch))["counts"]["excluded"]==1
        rows=await service.results(batch)
        assert len(rows)==3
        assert rows[0]["_original_values"]["name"]=="Elodie"
        assert rows[0]["name"]=="Élodie" and rows[0]["date"]=="2 floréal an III"
        assert rows[0]["_continuations"][0]["source"]=="00002.png"
        assert all("Conflicting" in item["_unresolved_reason"] for item in rows[1:])
        wb=load_workbook(io.BytesIO(await service.export_workbook(batch)))
        assert list(wb.active.values)[1][:4]==("001","Élodie","2 floréal an III","vingt et un ans")
        assert wb["Issues"].max_row==4
        assert b"Conflicting values" in await service.issue_csv(batch)
    finally:
        await service.close()


async def test_service_outage_pause_is_persistent_and_recoverable(tmp_path):
    failure=_retry_failure("Gemini",TimeoutError("private contents"),2)
    assert "private" not in str(failure) and "timed out" in str(failure)
    provider=SimpleNamespace(extract_spec=AsyncMock(side_effect=[failure,response({"id":"01"})]))
    service=service_at(tmp_path,provider)
    try:
        batch,docs=await prepare(service,{"fields":[{"name":"id"}]},1)
        await service.process_document(docs[0])
        assert "2 attempt" in (await service.batch_status(batch))["documents"][0]["error"]
    finally:
        await service.close()
    service=service_at(tmp_path,provider)
    await service.initialize()
    try:
        assert await service.provider_paused()
        assert (await service.resume_provider())["resumed_documents"]==1
        import asyncio
        await asyncio.wait_for(service.queue.join(),5)
        assert (await service.results(batch))[0]["id"]=="01"
    finally:
        await service.close()

async def test_only_partial_download_allowed_while_queued(tmp_path,monkeypatch):
    from fastapi import HTTPException
    from app import main
    service=service_at(tmp_path,SimpleNamespace())
    monkeypatch.setattr(main,"batch_service",service)
    try:
        batch,_=await prepare(service,{"fields":[{"name":"id"}]},1)
        with pytest.raises(HTTPException) as error:
            await main.download_batch_workbook(batch,partial=False)
        assert error.value.status_code==409
        result=await main.download_batch_workbook(batch,partial=True)
        assert "draft" in result.headers["content-disposition"]
        data=b"".join([part async for part in result.body_iterator])
        rows=list(load_workbook(io.BytesIO(data)).active.values)
        assert rows[0]==("id","Source filename","Page","AI status") and len(rows)==2
    finally:
        await service.close()
