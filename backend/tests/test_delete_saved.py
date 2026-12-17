import pytest

pytest.skip("Legacy cloud guideline workflow removed in the guidelines-first redesign.", allow_module_level=True)

"""Destructive endpoint checks run only against disposable SQLite databases."""
import asyncio
import io
import json
from unittest.mock import AsyncMock

from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook

from app import main, projects
from app.batches import BatchService
from test_projects import Fake, image, reply, service_at, start, draft


async def test_delete_versions_keeps_batch_and_never_reuses_version(tmp_path, monkeypatch):
    provider = Fake(reply({"id":"007","name":"Ada","location":"Lyon"}))
    service = service_at(tmp_path,provider)
    monkeypatch.setattr(main,"batch_service",service)
    await service.initialize()
    try:
        bid,project,approval = await start(service)
        pid = project["project_id"]
        url = "/api/projects/"+pid
        await service.pause(bid)
        await service.add_upload(bid,image(1))
        async with AsyncClient(transport=ASGITransport(app=main.app),base_url="http://test") as client:
            original = (await client.get("/api/projects")).json()[0]
            assert (await projects.approve(service,pid,approval))["version"]==2
            assert (await client.delete(url,headers={"If-Match":original["revision"]})).status_code==409
            current = (await client.get("/api/projects")).json()
            assert len(current)==2
            result = await client.delete(url+"/2",headers={"If-Match":current[0]["revision"]})
            assert result.json()["deleted_versions"]==1
            assert (await client.get(url+"/1")).is_success
            assert (await client.delete(url+"/2")).status_code==404
            assert (await projects.approve(service,pid,approval))["version"]==3
            assert (await client.delete(url)).json()["deleted_versions"]==2
            assert (await client.get("/api/projects")).json()==[]
            assert (await client.get(url+"/1")).status_code==404
            assert (await client.delete(url)).status_code==404
        # The deleted project cannot reappear from the fingerprint lookup.
        recreated = await draft(service)
        assert recreated["project_id"]!=pid
    finally:
        await service.close()

    service = BatchService(service.settings,provider)
    await service.initialize()
    try:
        await service.resume_batch(bid)
        await asyncio.wait_for(service.queue.join(),5)
        assert (await service.batch_status(bid))["status"]=="complete"
        rows = list(load_workbook(io.BytesIO(await service.export_workbook(bid))).active.values)
        assert rows[1]==("scan1.png","007","Ada","Lyon")
    finally:
        await service.close()


async def test_delete_saved_guideline_is_scoped_and_discards_its_cached_rules(tmp_path, monkeypatch):
    provider = Fake(reply({"id":"007"}))
    provider.interpret_guidelines=AsyncMock(return_value={"text":json.dumps({"fields":[{"name":"id"}]})})
    service=service_at(tmp_path,provider)
    monkeypatch.setattr(main,"settings",service.settings)
    monkeypatch.setattr(main,"batch_service",service)
    monkeypatch.setattr(main,"guideline_jobs",{})
    monkeypatch.setattr(main,"guideline_retry_functions",{})
    await service.initialize()
    try:
        path=tmp_path/"rules.txt"
        path.write_text("Transcribe identifier as id.")
        spec_id,_,_=await service.interpret_guidelines_path(path,path.name)
        main.guideline_jobs["old"]={"status":"ready","result":{"spec_id":spec_id}}
        main.guideline_retry_functions["old"]=object()
        bid=(await service.initialize_batch(spec_id,external_authorized=True))["batch_id"]
        await service.add_upload(bid,image(1))
        await asyncio.wait_for(service.queue.join(),5)
        async with service._db() as db:
            await db.execute("INSERT INTO guideline_cache SELECT 'other','other',spec_json,source_name,created_at "
                             "FROM guideline_cache WHERE id=?",(spec_id,))
            await db.execute("INSERT INTO guideline_splits SELECT checksum,'part' FROM guideline_cache")
            await db.commit()
        async with AsyncClient(transport=ASGITransport(app=main.app),base_url="http://test") as client:
            url="/api/guidelines/"+spec_id
            revision=(await client.get(url)).json()["revision"]
            assert (await client.delete(url,headers={"If-Match":"stale"})).status_code==409
            assert (await client.delete(url,headers={"If-Match":revision})).is_success
            assert (await client.get(url)).status_code==404
            assert (await client.delete(url)).status_code==404
            assert (await client.get("/api/guidelines/jobs/old")).status_code==404
            assert "old" not in main.guideline_retry_functions
            library=(await client.get("/api/guidelines")).json()["guidelines"]
            assert [item["spec_id"] for item in library]==["other"]
            result=await client.get("/api/batches/"+bid+"/workbook?partial=false")
            assert result.is_success
            assert "007" in list(load_workbook(io.BytesIO(result.content)).active.values)[1]
        async with service._db() as db:
            assert [r[0] for r in await db.execute_fetchall("SELECT checksum FROM guideline_splits")]==["other"]
        next_id,_,cached=await service.interpret_guidelines_path(path,path.name)
        assert next_id!=spec_id and not cached and provider.interpret_guidelines.await_count==2
    finally:
        await service.close()
