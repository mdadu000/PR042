"""Isolated replay of a recovered draft against its actual reference. No live provider."""
import argparse
import hashlib
import io
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"backend"))
from app import main, projects
from app.batches import BatchService
from app.config import Settings


class Simulation:
    def __init__(self):
        self.responses={}
        self.calls=0
    def verified_models(self):
        return ["fixture:simulation"]
    async def extract_spec(self,model,image,mime,spec):
        self.calls+=1
        assert "P14_036" not in str(spec) and "Savoie" not in str(spec)
        fields={f["name"]:None for f in spec["fields"]}
        rows=[{**fields,**r} for r in self.responses[hashlib.sha256(image).digest()]]
        assert all(row.keys()==fields.keys() for row in rows)
        return {"provider":"simulated","text":json.dumps({"records":rows})}
    async def close(self):
        pass


def check(res):
    assert res.is_success,res.text[:500]
    return res.json()


def verify(name):
    started=time.perf_counter()
    old=main.settings
    with sqlite3.connect(old.database_path) as db:
        p=json.loads(db.execute("SELECT profile_json FROM project_versions WHERE name=? ORDER BY version DESC LIMIT 1",(name,)).fetchone()[0])
    assert p["status"]=="review"
    with tempfile.TemporaryDirectory(dir=old.storage_dir/"tmp_uploads") as tmp:
        folder=Path(tmp)
        cfg=Settings(_env_file=None,storage_dir=folder,database_path=folder/"test.db",min_free_disk_gb=1)
        ref=p["reference"]
        source=old.storage_dir/"references"/"originals"/(ref["sha256"]+"-"+ref["name"])
        dest=folder/"references"/"originals"/source.name
        dest.parent.mkdir(parents=True)
        shutil.copyfile(source,dest)
        mock=Simulation()
        main.settings=cfg
        main.provider=mock
        main.batch_service=BatchService(cfg,mock)
        with TestClient(main.app) as client:
            with sqlite3.connect(cfg.database_path) as db:
                db.execute("INSERT INTO project_versions VALUES(?,?,?,?,?,?,CURRENT_TIMESTAMP)",
                           (p["project_id"],p["version"],p["name"],"review",p["fingerprint"],json.dumps(p)))
            db.close()
            url="/api/projects/"+p["project_id"]
            mapping=p["mappings"]
            assert [k for k,v in mapping.items() if not v]==["DocType"]
            mapping["DocType"]="@class"
            check(client.post(url+"/approve",json={"version":p["version"],"mappings":mapping,"reviewed":True,
                         "continuation_type":"Page 2","duplicate_policy":"classify"}))
            launch={"version":p["version"],"external_authorized":True,"free_usage_confirmed":True,"budget":6,
                    "models":mock.verified_models(),"series":p["guide"]["prefixes"][0]}
            base="/api/batches/"+check(client.post(url+"/start",json=launch))["batch_id"]
            fixtures=ROOT/"benchmarks/fixtures"
            cases=[
                ("page10.png","fr_print",[{"DocType":"Birth","Given Name":"Élodie","Entry Number":"0007"}]),
                ("page3.png","es_print",[{"DocType":"Page 2","Surname":"García"}]),
                ("page2.png","fr_multiple_records",[{"DocType":"Birth","Given Name":"Émile"},{"DocType":"Birth","Given Name":"María"}]),
                ("page4.png","it_print",[{"DocType":"Content","Doctype":"D"}]),
                ("page5.png","it_print",None),
                ("00"+p["guide"]["exclusion_lists"][0]["values"][0]+"_0001.png","fr_script",None),
            ]
            for filename,img,rows in cases:
                path=fixtures/(img+".png")
                if rows:
                    data,_=main.batch_service._image_bytes(path)
                    mock.responses[hashlib.sha256(data).digest()]=rows
                check(client.post(base+"/uploads",files={"file":(filename,path.read_bytes())}))
            for _ in range(150):
                status=check(client.get(base))
                if not status["counts"]["queued"]+status["counts"]["processing"]:
                    break
                time.sleep(.1)
            assert mock.calls==4 and status["counts"]["excluded"]==1,status
            result=client.get(base+"/workbook?partial=false")
            assert result.is_success,result.text[:200]
            template=load_workbook(source)
            output=load_workbook(io.BytesIO(result.content))
            assert projects.sha(source)==ref["sha256"] and output.sheetnames==template.sheetnames
            rows=list(output.active.values)
            assert rows[0]==next(template.active.values) and len(rows[0])==92
            data=[dict(zip(rows[0],r)) for r in rows[1:]]
            assert [d["ImageName"] for d in data]==["page2.png","page2.png","page4.png","page5.png","page10.png"]
            assert data[1]["Given Name"]=="María" and data[1]["Surname"]=="García" and not data[0]["Surname"]
            assert data[2]["DocType"]=="Content" and data[2]["Doctype"]=="D"
            assert data[3]["DocType"]=="Duplicate" and data[4]["Entry Number"]=="0007"
            output_path=ROOT/"outputs/acceptance/Reference-replay-simulated.xlsx"
            output_path.write_bytes(result.content)
            print(json.dumps(dict(headers=len(rows[0]),images=len(cases),rows=len(data),simulated_calls=mock.calls,
                                  external_calls=0,seconds=round(time.perf_counter()-started,3))))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("name")
    verify(parser.parse_args().name)
