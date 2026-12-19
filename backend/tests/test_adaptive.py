"""Offline integration checks. No installed account is contacted."""
import asyncio
from collections import Counter
import io
import json
import math
import time
from unittest.mock import AsyncMock

import pytest
from openpyxl import load_workbook
from PIL import Image

from app import projects
from app.ai_engine import AIEngine, _quota_error
from app.batches import BatchService
from app.capacity import Controller
from app.config import Settings, Quota
from app.provider import NVIDIAProvider, ProviderError
from app.routing import Standby
from app.performance import performance
from test_projects import Fake, image, reply, service_at, start


ROW = {"id":"001","name":"Ada","location":"Lyon"}


async def test_large_verified_pool_and_dynamic_queue(tmp_path):
    class Pool:
        def __init__(self):
            self.active = set()
            self.calls = Counter()
            self.overlap = self.refill = False

        def verified_models(self):
            return [f"provider{i}:vision" for i in range(20)]

        async def extract_spec(self,model,data,*args):
            with Image.open(io.BytesIO(data)) as im:
                n = im.getpixel((0,0))[0]
            assert n not in self.active
            self.active.add(n)
            self.calls[model]+=1
            self.overlap |= len(self.active)>1
            self.refill |= self.calls[model]>1 and bool(self.active-{n})
            await asyncio.sleep(.3 if model=="provider0:vision" else .04)
            self.active.remove(n)
            return reply(dict(ROW,id=f"{n:03}"))

    provider = Pool()
    s = BatchService(Settings(_env_file=None,storage_dir=tmp_path,database_path=tmp_path/"db",min_free_disk_gb=1,
                              worker_concurrency=6,initial_concurrency=4),provider)
    await s.initialize()
    try:
        bid,p,_ = await start(s,provider.verified_models(),50)
        s.settings.max_approved_models=19
        with pytest.raises(ValueError,match="19"):
            await projects.launch(s,p["project_id"],projects.Launch(
                version=1,external_authorized=True,free_usage_confirmed=True,models=provider.verified_models(),budget=40))
        await s.pause(bid)
        for n in range(34,0,-1):
            await s.add_upload(bid,image(n))
        await s.resume_batch(bid)
        await asyncio.wait_for(s.queue.join(),15)
        assert len(provider.calls)>=4 and provider.overlap and provider.refill
        assert sum(provider.calls.values())==34
        assert provider.calls["provider0:vision"]<max(provider.calls.values())
        rows = list(load_workbook(io.BytesIO(await s.export_workbook(bid))).active.values)
        assert [row[1] for row in rows[1:]]==[f"{n:03}" for n in range(1,35)]
    finally:
        await s.close()


@pytest.mark.parametrize("dimension",["rpm","rpd","tpm","tpd"])
async def test_group_reservations_survive_restart(tmp_path,dimension):
    s = service_at(tmp_path,Fake())
    # Two requests or 20 tokens at 90 percent can only accommodate one ten-token call.
    s.settings.quota_limits={"org":Quota(**{dimension:2 if dimension.startswith("r") else 20})}
    s.settings.quota_groups={"first":["org"],"second:vision":["org"]}
    await s.initialize()
    try:
        await s.router.call(["first:vision"],10,{},AsyncMock(return_value={"usage":{"total_tokens":10}}),
                            lambda _:("ok",None),kind="probe")
    finally:
        await s.close()
    s = BatchService(s.settings,Fake())
    await s.initialize()
    try:
        with pytest.raises(Standby,match=dimension.upper()) as pause:
            await s.router.reserve(["second:vision"],10,{})
        assert pause.value.until>time.time()+(86000 if dimension.endswith("d") else 45)
        assert (await s.router.reserve(["third:vision"],10,{}))[1]=="third:vision"
    finally:
        await s.close()


def test_adaptation_and_daily_classification():
    cfg = Settings(_env_file=None,initial_concurrency=2,worker_concurrency=4,max_concurrency=4)
    controller = Controller(cfg)
    controller.feedback(True)
    controller.feedback(True)
    assert controller.slots()==3
    controller.feedback(True,10,1)
    assert controller.slots()==1
    controller.feedback(True)
    assert controller.slots()==2
    controller.feedback(False)
    assert controller.slots()==1
    assert _quota_error(Exception("requestsPerDay exceeded"))
    assert not _quota_error(Exception("quota exceeded per minute"))


async def test_cooldown_auto_recovery_and_duplicate_completion(tmp_path):
    fake = Fake(ProviderError("outage",status_code=503),reply(ROW))
    s = service_at(tmp_path,fake)
    s.settings.batch_worker_poll_seconds=.1
    await s.initialize()
    try:
        bid,_,_ = await start(s)
        await s.add_upload(bid,image(1))
        await s.queue.join()
        status = await s.batch_status(bid)
        assert status["status"]=="waiting" and status["waiting"]["until"]>time.time()
        did = status["documents"][0]["id"]
    finally:
        await s.close()
    s = BatchService(s.settings,fake)
    await s.initialize()
    try:
        restarted = await s.batch_status(bid)
        assert restarted["status"]=="paused"
        assert "Application restarted" in restarted["paused_reason"]
        assert restarted["counts"]["queued"]==1 and restarted["counts"]["complete"]==0
        await s.resume_batch(bid)
        async with asyncio.timeout(7):
            while (await s.batch_status(bid))["status"]!="complete":
                await asyncio.sleep(.1)
        await asyncio.gather(s.process_document(did),s.process_document(did))
        assert len(await s.results(bid))==1 and fake.extract_spec.await_count==2
    finally:
        await s.close()


@pytest.mark.parametrize("status",[401,403,429])
async def test_access_and_daily_breakers(tmp_path,status):
    s = service_at(tmp_path,Fake())
    await s.initialize()
    try:
        model = "first:vision"
        async with s._db() as db:
            error=ProviderError("safe",quota_exhausted=status==429,status_code=status)
            await s.router.trip(db,model,error)
            await s.router.trip(db,model,error)
            await db.commit()
        with pytest.raises(Standby) as pause:
            await s.router.reserve([model],10,{})
        if status==429:
            assert "daily" in str(pause.value) and pause.value.until>time.time()+86300
        else:
            assert "Disabled" in str(pause.value) and math.isinf(pause.value.until)
        assert (await s.router.reserve(["other:vision"],10,{}))[1]=="other:vision"
    finally:
        await s.close()


@pytest.mark.parametrize("bad",[
    {"text":"{"},dict(reply(ROW),finish_reason="length"),reply(dict(ROW,_uncertain=["name"])),
    ProviderError("rate",status_code=429,retry_after=10),TimeoutError(),ConnectionError(),
    *[ProviderError("outage",status_code=status) for status in (500,502,503,504)]
])
async def test_selective_repair(tmp_path,bad):
    fake = Fake(bad,reply(ROW))
    s = service_at(tmp_path,fake)
    await s.initialize()
    try:
        bid,_,_ = await start(s,fake.verified_models())
        await s.add_upload(bid,image(1))
        await asyncio.wait_for(s.queue.join(),4)
        assert (await s.batch_status(bid))["counts"]["complete"]==1
        assert fake.extract_spec.await_count==2 and len(await s.results(bid))==1
    finally:
        await s.close()


async def test_no_text_model_on_image_paths_and_masked_metrics(tmp_path):
    cfg = Settings(_env_file=None,storage_dir=tmp_path,database_path=tmp_path/"db",groq_enabled=True,
                   groq_api_key="dummy-key-for-test",gemini_enabled=True,gemini_api_key="test-only")
    engine = AIEngine(cfg,NVIDIAProvider(cfg))
    s = BatchService(cfg,engine)
    await s.initialize()
    try:
        text="groq:"+cfg.groq_text_model
        engine.checks[text,"vision"]={"valid":True}
        assert text not in engine.verified_models()
        assert engine.validate_vision("gemini:gemini-3.8-flash")=="gemini:gemini-3.8-flash"
        for call in (engine.test_image(text,b"image","image/png"),engine.extract_spec(text,b"x","image/png",{})):
            with pytest.raises(ProviderError,match="vision"):
                await call
        report = await performance(s)
        assert cfg.groq_api_key not in str(report)
        assert len(report["models"])==12
        assert not engine.verified_models()
    finally:
        await s.close()
        await engine.close()


async def test_all_excluded_is_partial_and_preserves_approved_snapshot(tmp_path):
    fake = Fake()
    s = service_at(tmp_path,fake)
    await s.initialize()
    try:
        bid,_,_ = await start(s)
        async with s._db() as db:
            raw = (await db.execute_fetchall("SELECT spec_json FROM batch_specs WHERE batch_id=?",(bid,)))[0][0]
            spec = json.loads(raw)
            spec["exclusion_lists"]=[{"values":["0007"],"match_mode":"filename_prefix","leading_zero_policy":"exact"}]
            await db.execute("UPDATE batch_specs SET spec_json=? WHERE batch_id=?",(json.dumps(spec),bid))
            await db.commit()
        await s.add_upload(bid,image(1,"0007-scan.png"))
        await s.queue.join()
        status=await s.batch_status(bid)
        assert status["status"]=="partial" and status["counts"]["excluded"]==1
        fake.extract_spec.assert_not_called()
    finally:
        await s.close()

async def test_http_launch_all_twenty_and_free_only(tmp_path,monkeypatch):
    import httpx
    from app import main
    provider=Fake()
    provider.verified_models=lambda:[f"p:model-{n}" for n in range(20)]
    service=service_at(tmp_path,provider)
    monkeypatch.setattr(main,"batch_service",service)
    await service.initialize()
    try:
        _,profile,_=await start(service,provider.verified_models())
        url="/api/projects/"+profile["project_id"]+"/start"
        body=dict(version=1,models=provider.verified_models(),budget=20,external_authorized=True,
                  free_usage_confirmed=True,mode="accuracy",automatic=False,fallback=False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://test") as client:
            response=await client.post(url,json=body)
            assert response.status_code==201
            async with service._db() as db:
                spec=json.loads((await db.execute_fetchall("SELECT spec_json FROM batch_specs WHERE batch_id=?",
                               (response.json()["batch_id"],)))[0][0])
            assert spec["routing"]==dict(mode="accuracy",automatic=False,fallback=False)
            for changes in ({"models":[]},{"models":["p:model-1","p:model-1"]},{"models":["p:untested"]},
                            {"free_usage_confirmed":False,"paid_usage_approved":True}):
                assert (await client.post(url,json={**body,**changes})).status_code==422
    finally:
        await service.close()


async def test_token_reservations_release_on_early_completion(tmp_path):
    s = service_at(tmp_path,Fake())
    s.settings.worker_concurrency=2
    s.settings.quota_limits={"first":Quota(tpm=100)}
    await s.initialize()
    release=asyncio.Event()
    entered=asyncio.Event()
    async def send(_):
        entered.set()
        await release.wait()
        return {"usage":{"total_tokens":8}}
    async def call():
        return await s.router.call(["first:vision"],80,{},send,lambda r:("ok",True),kind="probe")
    try:
        initial=asyncio.create_task(call())
        await asyncio.wait_for(entered.wait(),2)
        second=asyncio.create_task(call())
        await asyncio.sleep(.08)
        assert not second.done()
        release.set()
        await asyncio.wait_for(asyncio.gather(initial,second),3)
    finally:
        release.set()
        await s.close()


def test_accuracy_and_specialization_affect_difficult_pages(tmp_path):
    s=service_at(tmp_path,Fake())
    a,b="first:vision","second:vision"
    s.settings.model_field_accuracy={a:.8,b:.94}
    s.settings.model_specializations={b:["Marriage"]}
    router=s.router
    router.history[a].latency=1
    router.history[b].latency=5
    assert router.score(a,{},1,False)>router.score(b,{},1,False)
    opt={"mode":"accuracy","type":"Marriage"}
    assert router.score(a,opt,1,True)<router.score(b,opt,1,True)
    assert router.score(a,opt,1,True)>router.score(a,opt,.1,True)


async def test_no_readable_values_and_retry_preserves_original(tmp_path):
    fake=Fake(reply({"id":None,"name":None,"location":None}),reply(dict(ROW,_uncertain=["name"])),
              reply(dict(ROW,location="Different")))
    s=service_at(tmp_path,fake)
    await s.initialize()
    try:
        bid,_,_=await start(s)
        await s.add_upload(bid,image(1))
        await s.queue.join()
        assert (await s.batch_status(bid))["status"]=="partial"
        for _ in range(2):
            await s.retry(bid)
            await s.queue.join()
        result=await s.results(bid)
        assert len(result)==1 and result[0]["location"]=="Lyon"
        assert (await s.batch_status(bid))["counts"]["unresolved"]==1
    finally:
        await s.close()
