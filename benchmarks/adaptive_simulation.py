"""Offline full processing runs. The fake extracts a pixel ID, never calls a cloud API."""
import asyncio
import hashlib
import io
import json
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from openpyxl import Workbook, load_workbook
from PIL import Image, ImageDraw
from starlette.datastructures import UploadFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"backend"))
from app import projects
from app.batches import BatchService
from app.config import Settings, Quota
from app.provider import ProviderError


class Synthetic:
    delays = {"a:fast":.025,"a:medium":.05,"b:slow":.12,"c:fast":.035}
    def __init__(self):
        self.active = self.peak = 0
        self.seen = Counter()

    def verified_models(self):
        return list(self.delays)

    async def extract_spec(self,model,image,mime,spec):
        with Image.open(io.BytesIO(image)) as pixels:
            a,b,_ = pixels.getpixel((0,0))
            i = 256*a+b
        self.seen[i]+=1
        self.active+=1
        self.peak=max(self.active,self.peak)
        try:
            await asyncio.sleep(self.delays[model])
            if self.seen[i]==1 and i%97==0:
                raise ProviderError("Injected temporary failure",status_code=503)
            return {"text":json.dumps({"records":[{"id":f"{i:05}","name":"Ada","_evidence":["Ada"]}]}),
                    "usage":{"prompt_tokens":300,"completion_tokens":24}}
        finally:
            self.active-=1


async def process(n,root):
    limit = Quota(rpm=5000,rpd=5000,tpm=10**8,tpd=10**8,concurrency=8)
    cfg = Settings(_env_file=None,storage_dir=root,database_path=root/"offline.sqlite",min_free_disk_gb=1,
                   requests_per_minute=5000,quota_limits={p:limit for p in "abc"},batch_worker_poll_seconds=.15)
    fake = Synthetic()
    s = BatchService(cfg,fake)
    await s.initialize()
    try:
        wb = Workbook()
        wb.active.append(["ImageName","id","name"])
        out = io.BytesIO()
        wb.save(out)
        out.seek(0)
        guide = UploadFile(io.BytesIO(b'{"fields":[{"name":"id"},{"name":"name"}]}'),filename="guide.json")
        p = await projects.prepare(s,"Simulation",guide,UploadFile(out,filename="ref.xlsx"))
        await projects.approve(s,p["project_id"],projects.Approval(version=1,reviewed=True,mappings=p["mappings"]))
        bid = (await projects.launch(s,p["project_id"],projects.Launch(
            version=1,models=fake.verified_models(),budget=n*2,free_usage_confirmed=True,external_authorized=True)))["batch_id"]
        await s.pause(bid)
        entries = []
        for i in range(n,0,-1):
            page = Image.new("RGB",(320,120),"white")
            page.putpixel((0,0),(i//256,i%256,50))
            ImageDraw.Draw(page).text((10,10),f"{i:05} Ada",fill="black")
            path = root/f"scan{i}.png"
            page.save(path)
            entries.append((str(i),bid,path.name,str(path),hashlib.sha256(path.read_bytes()).hexdigest(),n-i+1))
        async with s._db() as db:
            await db.executemany("INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,position) VALUES(?,?,?,?,?,?)",entries)
            await db.execute("UPDATE batches SET total=? WHERE id=?",(n,bid))
            await db.commit()
        start = time.perf_counter()
        await s.resume_batch(bid)
        while True:
            await asyncio.wait_for(s.queue.join(),300)
            status = await s.batch_status(bid)
            if status["status"]!="waiting":
                break
            await asyncio.sleep(.25)
        seconds = time.perf_counter()-start
        assert status["counts"]["complete"]==n, (status["counts"],status["documents"][:2])
        sheet = load_workbook(io.BytesIO(await s.export_workbook(bid))).active
        assert list(sheet.values)[1:]==[(f"scan{i}.png",f"{i:05}","Ada") for i in range(1,n+1)]
        async with s._db() as db:
            by_model = [dict(r) for r in await db.execute_fetchall(
                "SELECT model,COUNT(*) requests,SUM(state='failed') errors,ROUND(AVG(latency_ms),1) ms FROM requests GROUP BY model")]
        calls = sum(fake.seen.values())
        return dict(pages=n,seconds=round(seconds,3),per_minute=round(n*60/seconds,2),peak=fake.peak,
                    requests=calls,per_success=round(calls/n,4),recovered=calls-n,exact_export_rows=n,models=by_model)
    finally:
        await s.close()


async def main():
    results=[]
    for n in (100,1000,2000):
        with tempfile.TemporaryDirectory() as tmp:
            result = await process(n,Path(tmp))
        print(result,flush=True)
        results.append(result)
    (ROOT/"benchmarks/results/adaptive_simulation.json").write_text(json.dumps(results,indent=2)+"\n")


if __name__=="__main__":
    asyncio.run(main())
