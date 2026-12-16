"""Separate HTTP multipart upload runs; no configured cloud provider or live inference."""
import hashlib
import io
import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"backend"))
from app import main
from app.config import Settings
from app.batches import BatchService


class Offline:
    calls=0
    def verified_models(self):
        return ["offline:never"]
    async def extract_spec(self,*args):
        self.calls+=1
        raise AssertionError("Worker must be paused.")
    async def close(self):
        pass


def checked(response):
    assert response.is_success,response.text[:400]
    return response.json()


def run(count):
    with tempfile.TemporaryDirectory(dir=ROOT/"storage/tmp_uploads") as tmp:
        cfg=Settings(_env_file=None,storage_dir=Path(tmp),database_path=Path(tmp)/"test.db",min_free_disk_gb=1)
        main.settings=cfg
        offline=Offline()
        main.provider=offline
        main.batch_service=BatchService(cfg,offline)
        with TestClient(main.app) as client:
            wb=Workbook()
            wb.active.append(["name"])
            out=io.BytesIO()
            wb.save(out)
            p=checked(client.post("/api/projects",data={"name":"Offline"},files={
                "guideline":("guide.txt",b"name: full name"),"reference":("sheet.xlsx",out.getvalue())}))
            url="/api/projects/"+p["project_id"]
            checked(client.post(url+"/approve",json={"version":1,"mappings":p["mappings"],"reviewed":True}))
            bid=checked(client.post(url+"/start",json={"external_authorized":True,"free_usage_confirmed":True,
                "models":offline.verified_models(),"budget":1,"version":1}))["batch_id"]
            base="/api/batches/"+bid
            checked(client.post(base+"/pause"))
            def upload(i):
                buf=io.BytesIO()
                Image.new("RGB",(320,180),(i//256,i%256,30)).save(buf,"PNG")
                data=buf.getvalue()
                h=hashlib.sha256(data).hexdigest()
                result=checked(client.post(base+"/uploads",files={"file":(f"scan{i}.png",data)},data={"sha256":h}))
                assert result["status"]=="queued" and result["checksum"]==h
                return h
            start=time.perf_counter()
            with ThreadPoolExecutor(max_workers=3) as pool:
                digests=set(pool.map(upload,range(count)))
            elapsed=time.perf_counter()-start
            assert len(digests)==count
        main.batch_service=BatchService(cfg,offline)
        with TestClient(main.app) as client:
            batch=checked(client.get(base))
            assert batch["status"]=="paused" and batch["counts"]["queued"]==count
            assert set(checked(client.get(base+"/uploaded-checksums"))["checksums"])==digests
            assert offline.calls==0
            return dict(files=count,bytes=batch["uploaded_bytes"],seconds=round(elapsed,3),
                        files_per_second=round(count/elapsed,2),recovered=batch["counts"]["queued"],api_calls=offline.calls)


if __name__=="__main__":
    runs=[]
    for size in (100,2000):
        runs.append(run(size))
        print(runs[-1],flush=True)
        (ROOT/"benchmarks/results/project_ingestion.json").write_text(json.dumps(runs,indent=2)+"\n")
