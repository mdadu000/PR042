import pytest

pytest.skip("Legacy cloud guideline workflow removed in the guidelines-first redesign.", allow_module_level=True)

import asyncio
import io
import json
import shutil
import time
from pathlib import Path

import aiosqlite
import pytest
from openpyxl import load_workbook
from openpyxl import Workbook
from openpyxl.styles import PatternFill
from starlette.datastructures import UploadFile

from app.batches import BatchService, SCHEMA_SQL
from app.config import Settings
from app.schemas import ExtractionSpec
from app.provider import NVIDIAProvider, ProviderError
from fastapi.testclient import TestClient
from app.main import app


def spec_json():
    spec = ExtractionSpec.model_validate({
        "fields": [
            {"name": "record_id", "type": "identifier", "required": True, "description": "Keep leading zeros", "output_column": "Record ID"},
            {"name": "event_date", "type": "date", "required": False, "description": "Historical date as written"},
            {"name": "person", "type": "object", "required": False, "description": "Nested value", "properties": [
                {"name": "name", "type": "string", "required": False, "description": "Name"},
                {"name": "place", "type": "string", "required": False, "description": "Place"}]},
        ],
        "rules": ["Preserve original spelling and Unicode."],
        "multiple_records_per_image": True,
        "nested_and_repeating": True,
        "missing_value": None,
        "language_policy": "Preserve the original language.",
    }).model_dump(mode="json", exclude_none=True)
    spec["json_schema"] = ExtractionSpec.model_validate({k:v for k,v in spec.items() if k!="json_schema"}).json_schema()
    return spec


def test_local_health_endpoint_starts_persistent_batch_service():
    with TestClient(app) as client:
        response=client.get("/api/health")
        assert response.status_code==200
        payload=response.json()
        assert payload["status"]=="ok"
        assert "api_key_configured" in payload


def test_cloud_data_endpoints_require_explicit_consent():
    fixture=Path(__file__).parent/"fixtures"/"synthetic_multilingual.png"
    with TestClient(app) as client:
        guideline=client.post("/api/guidelines/interpret",files={"file":("rules.txt",b"extract name")})
        image=client.post("/api/provider/test-image",files={"file":("smoke.png",fixture.read_bytes(),"image/png")})
    assert guideline.status_code==403
    assert image.status_code==403


def test_dynamic_schema_nested_unicode_and_alias_validation():
    spec = ExtractionSpec.model_validate({k:v for k,v in spec_json().items() if k!="json_schema"})
    model = spec.validator()
    parsed = model.model_validate({"record_id":"00017", "event_date":"14 mars 1890", "person":{"name":"Élodie García","place":"Łódź"}})
    assert parsed.model_dump(by_alias=True)["record_id"] == "00017"
    assert parsed.model_dump(by_alias=True)["person"]["name"] == "Élodie García"
    assert spec.json_schema()["properties"]["records"]["type"] == "array"


@pytest.mark.asyncio
async def test_request_rate_limiter_waits_then_allows_next_request(tmp_path, monkeypatch):
    settings=Settings(_env_file=None,storage_dir=tmp_path/"storage",database_path=tmp_path/"rate.sqlite3",requests_per_minute=1)
    provider=NVIDIAProvider(settings)
    now=[100.0];sleeps=[]
    monkeypatch.setattr("app.provider.time.monotonic",lambda:now[0])
    async def fake_sleep(delay):
        sleeps.append(delay);now[0]+=delay
    monkeypatch.setattr("app.provider.asyncio.sleep",fake_sleep)
    provider._times=[100.0]
    await provider._rate_limit()
    assert sleeps and sleeps[0] >= 59
    assert provider._times==[now[0]]
    await provider.close()


@pytest.mark.asyncio
async def test_guideline_interpretation_is_cached(tmp_path):
    settings=Settings(_env_file=None,storage_dir=tmp_path/"storage",database_path=tmp_path/"cache.sqlite3")
    settings.storage_dir.mkdir()
    class MockProvider:
        calls=0
        async def interpret_guidelines(self,model,text,images):
            self.calls+=1
            return {"text":json.dumps({k:v for k,v in spec_json().items() if k!="json_schema"},ensure_ascii=False)}
    mock=MockProvider();service=BatchService(settings,mock)
    async with aiosqlite.connect(settings.database_path) as db:
        await db.executescript("CREATE TABLE guideline_cache (id TEXT PRIMARY KEY, checksum TEXT UNIQUE, spec_json TEXT NOT NULL, source_name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);")
    raw=b"Extract a record identifier and person details. Preserve Unicode."
    first=await service.interpret_guidelines(raw,"client-rules.txt")
    again=await service.interpret_guidelines(raw,"client-rules.txt")
    assert first[0]==again[0] and again[2] is True
    assert mock.calls==1
    assert "person" in again[1]["json_schema"]["properties"]["records"]["items"]["properties"]


@pytest.mark.asyncio
async def test_multiple_records_are_persisted_in_order_with_evidence(tmp_path):
    settings=Settings(_env_file=None,storage_dir=tmp_path/"storage",database_path=tmp_path/"records.sqlite3")
    settings.storage_dir.mkdir()
    spec=spec_json();spec_id="spec-multi";batch_id="batch-multi"
    class MockProvider:
        async def extract_spec(self,model,image,mime,approved_spec):
            entries=[]
            for rid,name in [("00017","Élodie García"),("00018","Łukasz")]:
                entries.append({"record_id":rid,"event_date":"14 mars 1890","person":{"name":name,"place":"Łódź"},"_evidence":[name]})
            return {"model":model,"usage":None,"text":json.dumps({"records":entries},ensure_ascii=False)}
    service=BatchService(settings,MockProvider())
    from PIL import Image
    image_path=settings.storage_dir/"scan.png";Image.new("RGB",(30,20),"white").save(image_path)
    async with aiosqlite.connect(settings.database_path) as db:
        await db.executescript(SCHEMA_SQL)
        await db.execute("CREATE TABLE usage (id INTEGER PRIMARY KEY, model TEXT, prompt_tokens INTEGER, completion_tokens INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        await db.execute("INSERT INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)",(spec_id,"hh",json.dumps(spec,ensure_ascii=False),"rules.txt"))
        await db.execute("INSERT INTO batches(id,spec_id,status,total,external_authorized) VALUES(?,?,?, ?,1)",(batch_id,spec_id,"processing",1))
        await db.execute("INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,page,position,status) VALUES(?,?,?,?,?,?,?,?)",("doc-m",batch_id,"scan.tif",str(image_path),"pagehash",3,1,"queued"))
        await db.commit()
    await service.process_document("doc-m")
    rows=await service.results(batch_id)
    assert [r["record_id"] for r in rows]==["00017","00018"]
    assert [r["_page"] for r in rows]==[3,3]
    assert rows[0]["_evidence"]==["Élodie García"]


@pytest.mark.asyncio
async def test_invalid_primary_preserves_unresolved_without_automatic_fallback(tmp_path):
    settings=Settings(_env_file=None,storage_dir=tmp_path/"storage",database_path=tmp_path/"unresolved.sqlite3",enable_fallback_model=False)
    settings.storage_dir.mkdir()
    spec=spec_json();spec_id="spec-bad";batch_id="batch-bad"
    class InvalidProvider:
        calls=[]
        async def extract_spec(self,model,image,mime,approved_spec):
            self.calls.append(model);return {"model":model,"usage":None,"text":"not-json"}
    mock=InvalidProvider();service=BatchService(settings,mock)
    from PIL import Image
    image_path=settings.storage_dir/"bad.png";Image.new("RGB",(30,20),"white").save(image_path)
    async with aiosqlite.connect(settings.database_path) as db:
        await db.executescript(SCHEMA_SQL)
        await db.execute("INSERT INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)",(spec_id,"bad",json.dumps(spec),"rules.txt"))
        await db.execute("INSERT INTO batches(id,spec_id,status,total,external_authorized) VALUES(?,?,?, ?,1)",(batch_id,spec_id,"processing",1))
        await db.execute("INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,position,status) VALUES(?,?,?,?,?,?,?)",("doc-b",batch_id,"bad.png",str(image_path),"badpage",1,"queued"));await db.commit()
    await service.process_document("doc-b")
    rows=await service.results(batch_id)
    assert len(rows)==1 and rows[0]["record_id"] is None
    assert "_unresolved_reason" in rows[0]
    assert len(mock.calls)==1


@pytest.mark.asyncio
async def test_quota_exhaustion_pauses_queue_until_explicit_resume(tmp_path):
    settings=Settings(_env_file=None,storage_dir=tmp_path/"storage",database_path=tmp_path/"quota.sqlite3")
    settings.storage_dir.mkdir()
    spec=spec_json();spec_id="spec-quota";batch_id="batch-quota"
    class QuotaProvider:
        async def extract_spec(self,*args,**kwargs):
            raise ProviderError("NVIDIA API quota or credits are exhausted (HTTP 402).",quota_exhausted=True)
    service=BatchService(settings,QuotaProvider());service.provider_ready.set()
    from PIL import Image
    image_path=settings.storage_dir/"quota.png";Image.new("RGB",(30,20),"white").save(image_path)
    async with aiosqlite.connect(settings.database_path) as db:
        await db.executescript(SCHEMA_SQL)
        await db.execute("INSERT INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)",(spec_id,"quota",json.dumps(spec),"rules.txt"))
        await db.execute("INSERT INTO batches(id,spec_id,status,total,external_authorized) VALUES(?,?,?, ?,1)",(batch_id,spec_id,"processing",1))
        await db.execute("INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,position,status) VALUES(?,?,?,?,?,?,?)",("quota-doc",batch_id,"quota.png",str(image_path),"qhash",1,"queued"));await db.commit()
    await service.process_document("quota-doc")
    assert await service.provider_paused()
    resumed=await service.resume_provider()
    assert resumed["resumed_documents"]==1
    assert not await service.provider_paused()


@pytest.mark.asyncio
async def test_generated_workbook_reopens_with_unicode_and_leading_zero(tmp_path):
    settings = Settings(_env_file=None, storage_dir=tmp_path/"storage", database_path=tmp_path/"db.sqlite3")
    settings.storage_dir.mkdir()
    service = BatchService(settings, provider=object())
    spec = spec_json(); batch_id="batch-test"; spec_id="spec-test"
    async with aiosqlite.connect(settings.database_path) as db:
        await db.executescript(SCHEMA_SQL)
        await db.execute("INSERT INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)",(spec_id,"hash",json.dumps(spec,ensure_ascii=False),"guidelines.json"))
        await db.execute("INSERT INTO batches(id,spec_id,status,total) VALUES(?,?,?,?)",(batch_id,spec_id,"complete",1))
        await db.execute("INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,position,status) VALUES(?,?,?,?,?,?,?)",("doc",batch_id,"scan.pdf","local.png","hash",1,"complete"))
        record={"record_id":"00017","event_date":"14 mars 1890","person":{"name":"Élodie García","place":"Łódź"},"_source_filename":"scan.pdf","_page":2,"_evidence":["Élodie García"]}
        await db.execute("INSERT INTO records(batch_id,document_id,record_index,data_json,unresolved) VALUES(?,?,?,?,?)",(batch_id,"doc",0,json.dumps(record,ensure_ascii=False),0))
        await db.commit()
    data=await service.export_workbook(batch_id)
    target=tmp_path/"output.xlsx";target.write_bytes(data)
    wb=load_workbook(target,data_only=True)
    ws=wb["Extracted Data"]
    assert ws["A2"].value == "00017"
    assert "Élodie" in ws["C2"].value
    assert ws["F2"].value == "Unverified"
    assert "Issues" in wb.sheetnames


@pytest.mark.asyncio
async def test_template_mapping_and_formatting_are_preserved_and_formula_text_is_neutralized(tmp_path):
    settings=Settings(_env_file=None,storage_dir=tmp_path/"storage",database_path=tmp_path/"template.sqlite3")
    settings.storage_dir.mkdir()
    service=BatchService(settings,provider=object())
    template_path=settings.storage_dir/"client.xlsx"
    book=Workbook();cover=book.active;cover.title="Cover";cover["A1"]="Client cover"
    ws=book.create_sheet("Data");ws.append(["ID","event_date"]);ws.append(["sample","old date"]);ws.append(["example","old date"]);ws["A2"].fill=PatternFill("solid",fgColor="D9EAD3")
    book.save(template_path)
    spec=spec_json();spec["fields"][0]["output_column"]="Data!ID";spec_id="spec-template";batch_id="batch-template"
    async with aiosqlite.connect(settings.database_path) as db:
        await db.executescript(SCHEMA_SQL)
        await db.execute("INSERT INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)",(spec_id,"template",json.dumps(spec),"guidelines.txt"))
        await db.execute("INSERT INTO batches(id,spec_id,template_path,status,total) VALUES(?,?,?,?,?)",(batch_id,spec_id,str(template_path),"complete",1))
        rec={"record_id":"=2+2","event_date":"14 mars 1890","person":None,"_source_filename":"scan.png","_page":1,"_evidence":[]}
        await db.execute("INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,position,status) VALUES(?,?,?,?,?,?,?)",("tdoc",batch_id,"scan.png","image.png","templatehash",1,"complete"))
        await db.execute("INSERT INTO records(batch_id,document_id,record_index,data_json,unresolved) VALUES(?,?,?,?,?)",(batch_id,"tdoc",0,json.dumps(rec),0));await db.commit()
    target=tmp_path/"template-output.xlsx";target.write_bytes(await service.export_workbook(batch_id))
    output=load_workbook(target,data_only=False)
    assert output.sheetnames[:2]==["Cover","Data"]
    assert output["Data"]["A2"].value=="'=2+2"
    assert output["Data"]["B2"].value=="14 mars 1890"
    assert output["Data"]["A3"].value is None and output["Data"]["B3"].value is None
    assert load_workbook(template_path)["Data"]["A3"].value=="example"
    assert output["Data"]["A2"].fill.fgColor.rgb.endswith("D9EAD3")


@pytest.mark.asyncio
async def test_template_formula_cells_are_rejected(tmp_path):
    settings=Settings(_env_file=None,storage_dir=tmp_path/"storage",database_path=tmp_path/"unsafe.sqlite3")
    service=BatchService(settings,provider=object())
    wb=Workbook();wb.active["A1"]="=HYPERLINK(\"https://example.invalid\",\"click\")"
    stream=io.BytesIO();wb.save(stream)
    with pytest.raises(ValueError,match="formulas"):
        await service.template_info(stream.getvalue(),"unsafe.xlsx")


@pytest.mark.asyncio
async def test_duplicate_upload_skips_and_queued_upload_starts_paused_after_restart(tmp_path):
    fixture=Path(__file__).parent/"fixtures"/"synthetic_record.png"
    settings=Settings(_env_file=None, storage_dir=tmp_path/"storage", database_path=tmp_path/"db.sqlite3", worker_concurrency=1)
    settings.storage_dir.mkdir()
    spec=spec_json();spec_id="spec-recovery"
    async with aiosqlite.connect(settings.database_path) as db:
        await db.executescript(SCHEMA_SQL)
        await db.execute("INSERT INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)",(spec_id,"h",json.dumps(spec),"guide.txt"));await db.commit()
    service=BatchService(settings,provider=object())
    await service.initialize()
    batch=(await service.initialize_batch(spec_id,external_authorized=True))["batch_id"]
    started=asyncio.Event()
    async def blocked(document_id):
        async with service._db() as db:
            await db.execute("UPDATE documents SET status='processing' WHERE id=?",(document_id,));await db.commit()
        started.set();await asyncio.Event().wait()
    service.process_document=blocked
    upload=UploadFile(filename="synthetic_record.png",file=io.BytesIO(fixture.read_bytes()))
    result=await service.add_upload(batch,upload)
    assert result["status"] == "queued"
    await started.wait()
    duplicate=UploadFile(filename="copy.png",file=io.BytesIO(fixture.read_bytes()))
    assert (await service.add_upload(batch,duplicate))["status"] == "duplicate_skipped"
    another_batch=(await service.initialize_batch(spec_id,external_authorized=True))["batch_id"]
    same_image_other_batch=UploadFile(filename="copy.png",file=io.BytesIO(fixture.read_bytes()))
    assert (await service.add_upload(another_batch,same_image_other_batch))["status"] == "queued"
    await service.close()
    recovered=BatchService(settings,provider=object())
    async def complete(document_id):
        async with recovered._db() as db:
            async with db.execute("SELECT batch_id FROM documents WHERE id=?",(document_id,)) as cur:
                owner=(await cur.fetchone())[0]
            await db.execute("UPDATE documents SET status='complete' WHERE id=?",(document_id,));await db.commit()
        await recovered._update_batch_status(owner)
    recovered.process_document=complete
    await recovered.initialize()
    paused = await recovered.batch_status(batch)
    assert paused["status"] == "paused"
    assert "Application restarted" in paused["paused_reason"]
    assert paused["counts"].get("complete") == 0 and paused["counts"].get("queued") == 1
    assert recovered.queue.empty()
    await recovered.resume_batch(batch)
    await asyncio.wait_for(recovered.queue.join(),timeout=5)
    assert (await recovered.batch_status(batch))["counts"].get("complete")==1
    assert (await recovered.batch_status(another_batch))["status"]=="paused"
    await recovered.close()

from fastapi import HTTPException
from app.main import guideline_jobs, guideline_selection_futures, guideline_job, select_guideline_project

@pytest.mark.asyncio
async def test_guideline_poll_preserves_job_id_and_selection_resumes_existing_future():
    job_id='guideline-regression-abc123'
    future=asyncio.get_running_loop().create_future()
    guideline_jobs[job_id]={'status':'awaiting_selection','stage':'awaiting_selection','percent':50,'project_ids':['DEMO_042','DEMO_036']}
    guideline_selection_futures[job_id]=future
    try:
        polled=await guideline_job(job_id)
        assert polled['job_id']==job_id
        assert polled['percent']==50
        response=await select_guideline_project(job_id,{'project_id':'DEMO_042'})
        assert response=={'status':'processing','project_id':'DEMO_042'}
        assert await future=='DEMO_042'
        assert guideline_jobs[job_id]['status']=='processing'
    finally:
        guideline_selection_futures.pop(job_id,None)
        guideline_jobs.pop(job_id,None)

@pytest.mark.asyncio
async def test_guideline_project_selection_rejects_unknown_job_or_project():
    with pytest.raises(HTTPException) as missing:
        await select_guideline_project('undefined',{'project_id':'DEMO_042'})
    assert missing.value.status_code==422
    job_id='guideline-regression-invalid-project'
    future=asyncio.get_running_loop().create_future()
    guideline_jobs[job_id]={'status':'awaiting_selection','project_ids':['DEMO_042']}
    guideline_selection_futures[job_id]=future
    try:
        with pytest.raises(HTTPException) as invalid:
            await select_guideline_project(job_id,{'project_id':'DEMO_036'})
        assert invalid.value.status_code==422
    finally:
        guideline_selection_futures.pop(job_id,None)
        guideline_jobs.pop(job_id,None)
@pytest.mark.asyncio
async def test_legacy_auto_model_setting_migrates_to_configured_primary(tmp_path):
    settings=Settings(_env_file=None,storage_dir=tmp_path/'storage',database_path=tmp_path/'settings.sqlite3')
    settings.storage_dir.mkdir()
    async with aiosqlite.connect(settings.database_path) as db:
        await db.execute('CREATE TABLE app_settings(name TEXT PRIMARY KEY,value TEXT NOT NULL)')
        await db.executemany('INSERT INTO app_settings(name,value) VALUES(?,?)',[('primary_model','auto'),('ai_primary_model','nvidia:auto')])
        await db.commit()
    service=BatchService(settings,provider=object())
    await service.initialize()
    try:
        assert settings.nvidia_primary_model=='qwen/qwen4-35b-a3b'
        assert settings.ai_primary_model=='nvidia:qwen/qwen4-35b-a3b'
        async with aiosqlite.connect(settings.database_path) as db:
            async with db.execute("SELECT name,value FROM app_settings WHERE name IN ('primary_model','ai_primary_model')") as cur:
                rows=dict(await cur.fetchall())
        assert rows=={'primary_model':'qwen/qwen4-35b-a3b','ai_primary_model':'nvidia:qwen/qwen4-35b-a3b'}
    finally:
        await service.close()
