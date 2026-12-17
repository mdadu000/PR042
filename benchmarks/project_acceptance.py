"""Offline HTTP acceptance. Installed Windows OCR reads fixed synthetic scans only."""
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"backend"))
from app import main
from app.batches import BatchService
from app.config import Settings


class WindowsFixtureReader:
    """No cloud models. Parse only the fixed labeled synthetic form layout."""
    def __init__(self, ocr):
        self.pages = {}
        self.calls = 0
        for name,lines in ocr.items():
            image,_=main.BatchService._image_bytes(main.batch_service, ROOT/"benchmarks/fixtures"/(name+".png"))
            self.pages[hashlib.sha256(image).digest()]=lines

    def verified_models(self):
        return ["local:Windows-OCR"]

    async def extract_spec(self,model,image,mime,spec):
        self.calls+=1
        assert model=="local:Windows-OCR"
        records=[]
        for line in self.pages[hashlib.sha256(image).digest()]:
            entry=re.search(r"\b([A-Z]{2}-\d+)\s+(.+)",line)
            when=re.match(r"Date\s*:\s*(.+?)\s+Lieu\s*:\s*(.*)",line)
            if entry:
                records.append(dict(record_id=entry[1],name=entry[2],date=None,location=None))
            if when and records:
                records[-1].update(date=when[1],location=when[2] or None)
        return {"text":json.dumps({"records":records}),"provider":"local","model":model}

    async def close(self):
        pass


def checked(response):
    assert response.is_success,response.text[:400]
    return response.json()


def run():
    started=time.perf_counter()
    subprocess.run(["powershell.exe","-NoProfile","-ExecutionPolicy","Bypass","-File",str(ROOT/"benchmarks/offline_ocr.ps1")],check=True)
    ocr=json.loads((ROOT/"storage/tmp_uploads/ocr.json").read_text(encoding="utf-8-sig"))
    provider=WindowsFixtureReader(ocr)
    manifest=json.loads((ROOT/"benchmarks/fixtures/manifest.json").read_text(encoding="utf8"))
    fields=["record_id","name","date","location"]
    wb=Workbook()
    wb.active.append(["ImageName",*fields])
    wb.active.append(["DEMO","TEST-123","Example Only","2 mai 1801","Example City"])
    wb.active["B2"].number_format="@"
    buf=io.BytesIO()
    wb.save(buf)
    with tempfile.TemporaryDirectory(dir=ROOT/"storage/tmp_uploads") as tmp:
        root=Path(tmp)
        cfg=Settings(_env_file=None,storage_dir=root,database_path=root/"test.db",min_free_disk_gb=1,
                     quota_limits={"local":{"tpm":1000000,"tpd":10000000,"rpm":1000,"rpd":10000,"concurrency":16}})
        main.settings=cfg
        main.provider=provider
        main.batch_service=BatchService(cfg,provider)
        with TestClient(main.app) as client:
            files={"guideline":("guide.json",json.dumps({"fields":[{"name":k,"required":True} for k in fields]})),
                   "reference":("reference.xlsx",buf.getvalue())}
            p=checked(client.post("/api/projects",data={"name":"Synthetic"},files=files))
            pid=p["project_id"]
            approved=checked(client.post(f"/api/projects/{pid}/approve",json={"version":1,"reviewed":True,"mappings":p["mappings"]}))
            assert approved["status"]=="approved"
        main.batch_service=BatchService(cfg,provider)
        with TestClient(main.app) as client:
            recovered=checked(client.get("/api/projects"))[0]
            assert recovered["status"]=="approved" and recovered["project_id"]==pid
            reused=checked(client.post("/api/projects",data={"name":"Synthetic"},files=files))
            assert reused==approved
            launch={"version":1,"models":provider.verified_models(),"external_authorized":True,
                    "free_usage_confirmed":True,"budget":6}
            bid=checked(client.post(f"/api/projects/{pid}/start",json=launch))["batch_id"]
            base="/api/batches/"+bid
            expected=[]
            for number,name in zip((10,3,1,5,2,11),ocr):
                filename=f"page{number}.png"
                raw=(ROOT/"benchmarks/fixtures"/(name+".png")).read_bytes()
                checked(client.post(base+"/uploads",files={"file":(filename,raw)},data={"sha256":hashlib.sha256(raw).hexdigest()}))
                case=next(c for c in manifest["cases"] if c["id"]==name)
                expected.extend((number,filename,[r[k] for k in fields]) for r in case["records"])
            for _ in range(150):
                batch=checked(client.get(base))
                if not batch["counts"]["processing"]+batch["counts"]["queued"]:
                    break
                time.sleep(.1)
            assert provider.calls==6,batch
            result=client.get(base+"/workbook?partial=true")
            assert result.is_success,result.text[:200]
            actual=load_workbook(io.BytesIO(result.content))
            assert actual.sheetnames==wb.sheetnames
            values=list(actual.active.values)
            assert values[0]==("ImageName",*fields)
            assert len(values)==len(expected)+1
            errors=[]
            for (_,filename,record),row in zip(sorted(expected,key=lambda x:x[0]),values[1:]):
                assert filename==row[0]
                for field,target,value in zip(fields,record,row[1:]):
                    if target!=value:
                        errors.append({"file":filename,"column":field,"expected":target,"actual":value})
            assert "Example Only" not in str(values)
            output=ROOT/"outputs/acceptance/Offline-OCR-unverified.xlsx"
            output.parent.mkdir(exist_ok=True,parents=True)
            output.write_bytes(result.content)
            total=len(expected)*len(fields)
            report={"source":"Windows OCR and synthetic form parser, no cloud inference","seconds":round(time.perf_counter()-started,3),
                    "images":len(ocr),"rows":len(expected),"local_calls":provider.calls,"external_calls":0,"tokens":0,
                    "fields":total,"correct":total-len(errors),"accuracy":round((total-len(errors))/total,4),"errors":errors,
                    "batch_counts":batch["counts"]}
            print(json.dumps(report,indent=2))
            (ROOT/"benchmarks/results/offline_project.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")


if __name__=="__main__":
    run()
