"""Explicitly authorized synthetic-only acceptance. One durable, capped run per directory."""
import argparse
import asyncio
import io
import json
import logging
import sys
import time
from pathlib import Path

from openpyxl import Workbook
from starlette.datastructures import UploadFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"backend"))
from app import projects
from app.ai_engine import AIEngine
from app.batches import BatchService
from app.config import Settings
from app.provider import NVIDIAProvider, ProviderError
from app.verification import configured, probe

OUT = ROOT/"benchmarks/results"
FIX = ROOT/"benchmarks/fixtures"
CASES = ("it_print","fr_script","es_script","degraded_low_contrast","it_multiple_records","fr_multiple_records")


async def run(deferred=False):
    simulation = json.loads((OUT/"adaptive_simulation.json").read_text())
    assert [r["exact_export_rows"] for r in simulation]==[100,1000,2000]
    cfg = Settings()
    if not cfg.free_tier_only or cfg.nvidia_base_url.rstrip("/")!="https://integrate.api.nvidia.com/v1" or (
        cfg.groq_base_url.rstrip("/")!="https://api.groq.com/openai/v1" or
        cfg.nvidia_parse_url!="https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-parse/parse"):
        raise SystemExit("Requires free-only mode and standard endpoints.")
    root = cfg.storage_dir/"adaptive-benchmark"
    root.mkdir(exist_ok=True)
    cfg = cfg.model_copy(update=dict(storage_dir=root,database_path=root/"run.db",max_retries=0,
                          request_timeout_seconds=min(50,cfg.request_timeout_seconds),enable_fallback_model=True,
                          worker_concurrency=6,max_concurrency=6))
    if deferred:
        import sqlite3
        report = json.loads((OUT/"adaptive_live.json").read_text())
        keys = [r["model"] for r in report["checks"] if r.get("attempts")==0]
        with sqlite3.connect(cfg.database_path) as db:
            previous = {row[0] for row in db.execute("SELECT model FROM requests")}
            count = db.execute("SELECT count(*) FROM requests").fetchone()[0]
            pending = db.execute("SELECT count(*) FROM batches WHERE status NOT IN ('paused','complete','partial')").fetchone()[0]
        if pending or count+len(keys)>18 or previous.intersection(keys):
            raise SystemExit("Run is active or allowance exceeded.")
    elif cfg.database_path.exists():
        raise SystemExit("This run was already started. No repeat calls.")
    engine = AIEngine(cfg,NVIDIAProvider(cfg))
    service = BatchService(cfg,engine)
    await service.initialize()
    if not deferred:
        report = {"checks":[]}
    def save():
        (OUT/"adaptive_live.json").write_text(json.dumps(report,indent=2)+"\n")
    try:
        candidates = configured(engine)
        if len(candidates)>12:
            raise SystemExit("This run allows up to 12 capability checks.")
        async def check(key):
            started = time.perf_counter()
            try:
                result = await probe(service,key)
            except ProviderError as exc:
                result = dict(model=key,valid=False,http=exc.status_code,attempts=exc.attempts,
                              latency_ms=round((time.perf_counter()-started)*1000))
            report["checks"].append(result)
            print(result,flush=True)
            save()
        if deferred:
            if not set(keys)<=set(candidates):
                raise SystemExit("Unknown provider.")
            for key in keys:
                await check(key)
            async with service._db() as db:
                report["attempts"] = [dict(r) for r in await db.execute_fetchall(
                    "SELECT kind,model,state,http,latency_ms,total_tokens FROM requests ORDER BY id")]
            save()
            return
        for names in (("gemini","groq","nvidia"),("nvidia-parse",)):
            await asyncio.gather(*(check(k) for k in candidates if k.partition(":")[0] in names))
        models = engine.verified_models()
        if not models:
            return
        # Allow the short quota window to expire after capability tests.
        await asyncio.sleep(61)
        manifest = json.loads((FIX/"manifest.json").read_text(encoding="utf8"))["cases"]
        cases = {c["id"]:c for c in manifest}
        headers = ["record_id","name","date","location"]
        wb = Workbook()
        wb.active.append(["ImageName",*headers])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        rules = {"fields":[{"name":h,"required":True} for h in headers],
                 "rules":["Preserve accents, date text and record identifiers exactly. Omit labels."]}
        p = await projects.prepare(service,"Synthetic",UploadFile(io.BytesIO(json.dumps(rules).encode()),filename="rules.json"),
                                   UploadFile(buf,filename="synthetic.xlsx"))
        await projects.approve(service,p["project_id"],projects.Approval(version=1,reviewed=True,mappings=p["mappings"]))
        launch = projects.Launch(version=1,external_authorized=True,free_usage_confirmed=True,
                                 models=models,budget=6,fallback=True)
        bid = (await projects.launch(service,p["project_id"],launch))["batch_id"]
        await service.pause(bid)
        for name in CASES:
            path = FIX/(name+".png")
            await service.add_upload(bid,UploadFile(io.BytesIO(path.read_bytes()),filename=path.name))
        start = time.perf_counter()
        await service.resume_batch(bid)
        while True:
            await asyncio.wait_for(service.queue.join(),360)
            batch = await service.batch_status(bid)
            if batch["status"]!="waiting" or time.perf_counter()-start>180:
                break
            await asyncio.sleep(.5)
        seconds = time.perf_counter()-start
        rows = await service.results(bid)
        scores = []
        for name in CASES:
            actual = [r for r in rows if r["_source_filename"]==name+".png"]
            expected = cases[name]["records"]
            scores.append(dict(image=name,expected=len(expected),returned=len(actual),
                         exact=sum(a.get(k)==b[k] for a,b in zip(actual,expected) for k in headers),
                         fields=max(len(actual),len(expected))*len(headers)))
        async with service._db() as db:
            attempts = [dict(r) for r in await db.execute_fetchall(
                "SELECT kind,model,state,http,latency_ms,total_tokens FROM requests ORDER BY id")]
        assert len(attempts)<=18
        report.update(seconds=round(seconds,3),counts=batch["counts"],scores=scores,attempts=attempts)
        save()
        print(report["counts"],scores,flush=True)
    finally:
        await service.close()
        await engine.close()


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirmed-free-18",action="store_true",required=True)
    parser.add_argument("--deferred-only",action="store_true")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    asyncio.run(run(args.deferred_only))
