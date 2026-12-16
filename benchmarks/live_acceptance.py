"""Exercise real local endpoints with a synthetic project. No client content is used for inference."""
import hashlib
import io
import json
import sys
import time
from pathlib import Path

import httpx
from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT/"benchmarks"/"fixtures"
CASES = ["fr_print","fr_script","es_print","it_print","it_multiple_records","fr_multiple_records"]
TARGETS = ["Entry Number","Given Name","Surname","Registration Day","Registration Month","Registration Year","Event Commune"]
OUTPUT = ROOT/"outputs"/"acceptance"
ILLUSTRATED = "--illustrated" in sys.argv[3:]
STATE = ROOT/"storage"/("illustrated-acceptance.json" if ILLUSTRATED else "synthetic-acceptance.json")


def fixture():
    # In-memory test input in the same workbook format as the application's tests.
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Instructions"
    sheet.append(["Project DEMO_101", "Extract only the archive shelf number."])
    sheet.append(["Project DEMO_102", "Take every register entry as a separate record, in printed order."])
    sheet.append(["Exactly seven required string fields. Use these precise field names and no others."])
    sheet.append(["entry_number", "Full code after the number sign, including letters, hyphen and leading zeros."])
    sheet.append(["given_name", "First name exactly as printed."])
    sheet.append(["surname", "Last name exactly as printed."])
    sheet.append(["registration_day", "Day digits exactly as shown without added zeros."])
    sheet.append(["registration_month", "Month word in the original language. Omit surrounding prepositions."])
    sheet.append(["registration_year", "All four year digits."])
    sheet.append(["event_commune", "Place after Lieu."])
    sheet.append(["Keep accents, spelling and case. Use null if missing. Ignore the multilingual heading."])
    if ILLUSTRATED:
        from openpyxl.drawing.image import Image
        sheet.append(["Example only. This sample illustrates spelling and the layout. It defines no additional fields."])
        sheet.add_image(Image(FIXTURES/"it_script.png"),"A14")
    stream = io.BytesIO()
    wb.save(stream)
    return stream.getvalue()


def reference():
    truth = {c["id"]: c for c in json.loads((FIXTURES/"manifest.json").read_text(encoding="utf8"))["cases"]}
    rows = []
    for i, name in enumerate(CASES,1):
        for record in truth[name]["records"]:
            day, month, year = record["date"].replace(" de ", " ").split()
            rows.append([f"{i:05}-{name}.png", record["record_id"], *record["name"].split(), day,month,year,record["location"]])
    return rows


def verify(file, template):
    sheet = load_workbook(file).active
    original = load_workbook(io.BytesIO(template)).active
    headers = [cell.value for cell in sheet[1]]
    assert headers == [cell.value for cell in original[1]] and len(headers)==92
    assert headers[1]=="DocType" and headers[3]=="Doctype"
    assert [c.style_id for c in sheet[1]] == [c.style_id for c in original[1]]
    assert not any(cell.data_type=="f" for row in sheet for cell in row)
    actual = [[row[headers.index(k)] for k in ["ImageName",*TARGETS]] for row in list(sheet.values)[1:]
              if any(v is not None for v in row)]
    expected = reference()
    mismatches = [(i, key, want, got) for i,(ref,found) in enumerate(zip(expected,actual),1)
                  for key,want,got in zip(["ImageName",*TARGETS],ref,found) if want!=got]
    print("Rows",len(actual),"headers",len(headers),"mismatches",mismatches,flush=True)
    print("Extra populated cells",sum(v is not None for row in list(sheet.values)[1:] for v in row)-len(actual)*8)
    assert len(actual)==len(expected)
    assert sum(v is not None for row in list(sheet.values)[1:] for v in row)==len(actual)*8
    return mismatches


def run(template_file, mode):
    template = template_file.read_bytes()
    original_hash = hashlib.sha256(template).hexdigest()
    client = httpx.Client(base_url="http://127.0.0.1:5173",timeout=60)
    def call(method, path, **kwargs):
        response=client.request(method,"/api"+path,**kwargs)
        if response.is_error:
            print("HTTP",response.status_code,path,flush=True)
            response.raise_for_status()
        return response.json()

    def save():
        STATE.write_text(json.dumps(state,indent=2),encoding="utf8")

    assert "root" in client.get("/").text
    settings=call("GET","/settings")
    print("API", settings["primary_model"],flush=True)
    assert settings["primary_model"].startswith(("gemini:","groq:")) and not settings["enable_fallback_model"]
    state = json.loads(STATE.read_text()) if mode!="--live" else {}
    if mode=="--live":
        state.update(start=time.time(),usage_before=settings["usage"])
        data=fixture()
        job=call("POST","/guidelines/interpret",data={"external_processing_authorized":"true"},
                 files={"file":("synthetic-guideline.xlsx",data)})
        url="/guidelines/jobs/"+job["job_id"]
        state["job"]=job["job_id"]
        save()
        for _ in range(360):
            job=call("GET",url)
            if job["status"]=="awaiting_selection":
                assert job["project_ids"]==["DEMO_101","DEMO_102"]
                call("POST",url+"/select-project",json={"project_id":"DEMO_102"})
            if job["status"].startswith("ready"): break
            if job["status"] in ("paused","failed","cancelled"): raise RuntimeError(job.get("error"))
            time.sleep(1)
        assert job["status"].startswith("ready")
        state.update(spec_id=job["spec_id"],guide_seconds=time.time()-state["start"],cached=job["cached"])
        save()
    if mode=="--verify" and "batch" not in state:
        raise RuntimeError("No saved batch to verify.")
    if "batch" not in state:
        saved=call("GET","/guidelines/"+state["spec_id"])
        spec=saved["spec"]
        print("Interpretation",state, [f["name"] for f in spec["fields"]],flush=True)
        assert spec["selected_project_specification"]=="DEMO_102"
        if ILLUSTRATED:
            assert spec["coverage"]["images_analyzed"]==1
            print("Sections",spec["coverage"]["text_sections_completed"],"visuals",spec["coverage"]["images_analyzed"],
                  "warnings",len(spec["inspection_warnings"]),"conflicts",len(spec["ambiguities"]),flush=True)
        inspected=call("POST","/templates/inspect",data={"spec_id":state["spec_id"]},
                     files={"file":("output.xlsx",template)})
        mapping=inspected["suggested_mappings"]
        print("Suggestions",mapping,flush=True)
        assert {m["column"] for m in mapping}=={"Sheet1!"+header for header in TARGETS}
        for field,suggestion in zip(spec["fields"],mapping):
            assert field["name"]==suggestion["field"]
        if saved["review_required"]:
            # The illustrated fixture contains a single PNG with no graphical arrows.
            assert ILLUSTRATED and not spec.get("ambiguities")
            assert spec["inspection_warnings"]==["Check arrows and shape placement in the original workbook. Drawing text is read separately from the underlying images."]
        batch=call("POST","/batches/init",data={"spec_id":state["spec_id"],"external_processing_authorized":"true",
                   "guideline_revision":saved["revision"],"template_sha256":inspected["template_sha256"],
                   "mappings":json.dumps(mapping),"reviewed_warnings":str(saved["review_required"]).lower()},
                   files={"template":("output.xlsx",template)})
        state.update(batch=batch["batch_id"],batch_start=time.time())
        save()
    url="/batches/"+state["batch"]
    if mode!="--verify":
        for i, name in enumerate(CASES,1):
            result=call("POST",url+"/uploads",files={"file":(f"{i:05}-{name}.png",(FIXTURES/(name+".png")).read_bytes(),"image/png")})
            assert result["status"] in ("queued","duplicate_skipped")
    last=None
    for _ in range(360):
        job=call("GET",url)
        if job["counts"]!=last:
            print(job["status"],job["counts"],flush=True)
            last=job["counts"]
        if not last["processing"] and not last["queued"]: break
        if call("GET","/settings")["provider_paused"]: break
        time.sleep(1)
    state.setdefault("batch_seconds",time.time()-state["batch_start"])
    state.setdefault("usage_after",call("GET","/settings")["usage"])
    save()
    print("Job",state,flush=True)
    rows=call("GET",url+"/results")
    assert rows["verified"] is False
    assert all(r.get("_provider") and r.get("_model") for r in rows["rows"])
    print("Provenance",[(r.get("_model"),len(r.get("_evidence") or [])) for r in rows["rows"]])
    if last["complete"]!=len(CASES):
        print([(d["status"],d["error"]) for d in job["documents"]])
        raise RuntimeError("Unfinished documents")
    OUTPUT.mkdir(parents=True,exist_ok=True)
    result=client.get("/api"+url+"/workbook?include_issues=true&partial=false")
    result.raise_for_status()
    assert "attachment" in result.headers["content-disposition"]
    target=OUTPUT/("Illustrated-register-unverified.xlsx" if ILLUSTRATED else "Synthetic-register-unverified.xlsx")
    target.write_bytes(result.content)
    state["mismatches"]=verify(target,template)
    assert hashlib.sha256(template_file.read_bytes()).hexdigest()==original_hash
    save()
    assert not state["mismatches"],"One or more generated cells differ from reference data."


if __name__=="__main__":
    if len(sys.argv)!=(4 if ILLUSTRATED else 3) or sys.argv[1] not in ("--live","--resume","--verify"):
        raise SystemExit("Pass --live to send synthetic guidelines and six synthetic pages to the configured provider, then the local template path. Append --illustrated to include an additional synthetic guideline image.")
    run(Path(sys.argv[2]),sys.argv[1])
