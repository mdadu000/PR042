import asyncio
import io
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from openpyxl import Workbook, load_workbook
from PIL import Image
from starlette.datastructures import UploadFile

from app import projects
from app.batches import BatchService
from app.config import Settings
from app.documents import read_document
from app.provider import ProviderError, retry_delay


def file(name,raw):
    return UploadFile(io.BytesIO(raw),filename=name)


def workbook(wb):
    data=io.BytesIO()
    wb.save(data)
    return data.getvalue()


def image(n,name=None):
    data=io.BytesIO()
    Image.new("RGB",(32,32),(n,1,3)).save(data,"PNG")
    return file(name or f"scan{n}.png",data.getvalue())


def reply(*rows):
    return {"text":json.dumps({"records":list(rows)}),"usage":{"prompt_tokens":3,"completion_tokens":2}}


class Fake:
    def __init__(self,*responses):
        self.extract_spec=AsyncMock(side_effect=responses)
    def verified_models(self):
        return ["first:vision","second:vision"]


def service_at(path,provider):
    return BatchService(Settings(_env_file=None,storage_dir=path,database_path=path/"test.db",
                                 min_free_disk_gb=1,worker_concurrency=1,max_retries=0),provider)


async def draft(s):
    w=Workbook()
    w.active.append(["ImageName","id","name","location"])
    w.active.append(["example.png","007","Private Example","Test City"])
    w.active["B2"].number_format="000"
    rules={"fields":[{"name":"id"},{"name":"name"},{"name":"location"}]}
    return await projects.prepare(s,"History",file("g.json",json.dumps(rules).encode()),file("ref.xlsx",workbook(w)))


async def start(s,models=None,budget=10):
    p=await draft(s)
    opts=projects.Approval(version=1,reviewed=True,mappings=p["mappings"],adjacent_record_key="id")
    await projects.approve(s,p["project_id"],opts)
    launch=projects.Launch(version=1,external_authorized=True,models=models or ["first:vision"],budget=budget)
    with pytest.raises(ValueError,match="free usage"):
        await projects.launch(s,p["project_id"],launch)
    launch.free_usage_confirmed=True
    bid=(await projects.launch(s,p["project_id"],launch))["batch_id"]
    return bid,p,opts


async def test_project_order_restart_checksums_dedup_and_snapshot(tmp_path):
    first={"id":"003","name":"Édith","location":None}
    more={"id":"003","name":None,"location":"Lyon"}
    other={"id":"001","name":"Anne","location":"Dijon"}
    last={"id":"010","name":"Pietro","location":"Parma"}
    provider=Fake(reply(last),reply(more),reply(other,first))
    s=service_at(tmp_path,provider)
    await s.initialize()
    try:
        bid,p,opts=await start(s)
        await s.pause(bid)
        with pytest.raises(ValueError,match="checksum"):
            await s.add_upload(bid,image(1),"invalid")
        for n in [10,3,2]:
            await s.add_upload(bid,image(n))
        assert (await s.add_upload(bid,image(10,"scan11.png")))["status"]=="duplicate_skipped"
        assert (await s.batch_status(bid))["counts"]["queued"]==3
        opts.mappings["name"]="@blank"
        assert (await projects.approve(s,p["project_id"],opts))["version"]==2
    finally:
        await s.close()
    s=service_at(tmp_path,provider)
    await s.initialize()
    try:
        assert (await projects.profile(s,p["project_id"],1))["mappings"]["name"]=="name"
        assert (await s.batch_status(bid))["status"]=="paused"
        await s.resume_batch(bid)
        await asyncio.wait_for(s.queue.join(),10)
        assert provider.extract_spec.await_count==3
        assert "Private Example" not in str(provider.extract_spec.await_args)
        wb=load_workbook(io.BytesIO(await s.export_workbook(bid)))
        assert wb.sheetnames==["Sheet"] and wb.active["B4"].number_format=="000"
        assert list(wb.active.values)[1:]==[("scan2.png","001","Anne","Dijon"),("scan2.png","003","Édith","Lyon"),
                                           ("scan10.png","010","Pietro","Parma")]
        rows=await s.results(bid)
        assert rows[1]["_continuations"][0]["source"]=="scan3.png"
    finally:
        await s.close()


async def test_provider_rate_fallback_and_budget_do_not_repeat_success(tmp_path):
    row={"id":"001","name":"Ada","location":"London"}
    provider=Fake(ProviderError("throttled",status_code=429,retry_after=121),reply(row),reply(row))
    s=service_at(tmp_path,provider)
    await s.initialize()
    try:
        bid,_,_=await start(s,provider.verified_models(),2)
        await s.add_upload(bid,image(1))
        await asyncio.wait_for(s.queue.join(),5)
        assert (await s.batch_status(bid))["status"]=="complete"
        await s.add_upload(bid,image(2))
        await asyncio.wait_for(s.queue.join(),5)
        assert (await s.batch_status(bid))["status"]=="paused"
        async with s._db() as db:
            assert (await db.execute_fetchall("SELECT until FROM cooldowns"))[0][0]>time.time()+110
        await s.resume_batch(bid,3)
        await asyncio.wait_for(s.queue.join(),5)
        assert (await s.batch_status(bid))["counts"]["complete"]==2
        assert [x.args[0] for x in provider.extract_spec.await_args_list]==["first:vision","second:vision","second:vision"]
        assert (await s.retry(bid))["queued"]==0
    finally:
        await s.close()


async def test_unrelated_project_and_repeated_headers(tmp_path):
    s=service_at(tmp_path,Fake())
    await s.initialize()
    try:
        g=Workbook()
        g.active.append(["Project AA_100",None,"Project AA_200"])
        g.active.append(["Field","Instructions","Field","Instructions"])
        g.active.append(["Name","WRONG PROJECT","Name","Historical spelling"])
        g.active.append(["Place","Wrong rule","Doctype","Use abbreviation"])
        r=Workbook()
        r.active.append(["DocType","Doctype","Name","Name"])
        r.active.append(["A","B","Example","Demo"])
        r.create_sheet("Other").append(["Place"])
        p=await projects.prepare(s,"Sample",file("book.xlsx",workbook(g)),file("demo.xlsx",workbook(r)))
        assert p["status"]=="select"
        p=await projects.prepare(s,"Sample",selected="AA_200",pid=p["project_id"],base=1)
        assert "Wrong rule" not in str(p) and "WRONG PROJECT" not in str(p)
        assert p["mappings"]=={"DocType":"","Doctype":"Doctype","Sheet!C Name":"","Sheet!D Name":"","Place":""}
        with pytest.raises(ValueError,match="Resolve"):
            await projects.approve(s,p["project_id"],projects.Approval(version=2,reviewed=True,mappings=p["mappings"]))
    finally:
        await s.close()


async def test_all_providers_unavailable_retry_only_failed(tmp_path):
    row={"id":"001","name":"Anne","location":"Dijon"}
    provider=Fake(reply(row),ProviderError("offline",status_code=503),ProviderError("down",status_code=503),reply(row))
    s=service_at(tmp_path,provider)
    await s.initialize()
    try:
        bid,_,_=await start(s,provider.verified_models())
        for n in [1,2]:
            await s.add_upload(bid,image(n))
            await asyncio.wait_for(s.queue.join(),5)
        assert await s.provider_paused()
        async with s._db() as db:
            await db.execute("UPDATE cooldowns SET until=0")
            await db.commit()
        assert (await s.resume_provider())["resumed_documents"]==1
        await asyncio.wait_for(s.queue.join(),5)
        assert provider.extract_spec.await_count==4
        assert (await s.batch_status(bid))["counts"]["complete"]==2
    finally:
        await s.close()


def test_retry_after_is_not_capped():
    exc=Exception()
    exc.response=type("Response",(),{"headers":{"Retry-After":"180"}})
    assert retry_delay(exc)==180

@pytest.mark.skip(reason='Cloud visual review was removed in the guidelines-first redesign.')
async def test_visuals_are_local_by_default_and_confirmed_result_is_reused(tmp_path,monkeypatch):
    from app import main
    from openpyxl.drawing.image import Image as XLImage
    from fastapi import HTTPException
    provider=Fake()
    provider.interpret_guidelines=AsyncMock(return_value={"text":json.dumps({"fields":[],"rules":["Keep dates"]})})
    s=service_at(tmp_path,provider)
    monkeypatch.setattr(main,"batch_service",s)
    monkeypatch.setattr(main,"provider",provider)
    monkeypatch.setattr(main,"settings",s.settings)
    await s.initialize()
    try:
        g=Workbook()
        g.active.append(["Field","Instruction"])
        g.active.append(["Id","Transcribe as seen."])
        g.active.add_image(XLImage(image(5).file),"A4")
        r=Workbook()
        r.active.append(["Id"])
        p=await projects.prepare(s,"A",file("g.xlsx",workbook(g)),file("r.xlsx",workbook(r)))
        args=(p["project_id"],1,0)
        assert (await main.visual_example(*args)).media_type=="image/png"
        payload=main.VisualReview(model="first:vision",authorized_free_request=False)
        with pytest.raises(HTTPException):
            await main.review_visual(*args,payload)
        provider.interpret_guidelines.assert_not_awaited()
        payload.authorized_free_request=True
        assert not (await main.review_visual(*args,payload))["cached"]
        assert (await main.review_visual(*args,payload))["cached"]
        provider.interpret_guidelines.assert_awaited_once()
    finally:
        await s.close()


async def test_uncertain_fields_and_masks_do_not_become_evidence(tmp_path):
    provider=Fake(reply({"id":"999","name":"Xxxxxxx Xxxxxxx","location":"London","_uncertain":["location"],"_evidence":["ID 999"]}))
    s=service_at(tmp_path,provider)
    await s.initialize()
    try:
        bid,_,_=await start(s)
        await s.add_upload(bid,image(4))
        await asyncio.wait_for(s.queue.join(),5)
        assert (await s.batch_status(bid))["counts"]["unresolved"]==1
        data=(await s.results(bid))[0]
        assert data["id"]=="999" and data["location"] is None and data["name"] is None
        assert b"Uncertain fields" in await s.issue_csv(bid)
    finally:
        await s.close()


async def test_text_projects_are_separated(tmp_path):
    s=service_at(tmp_path,Fake())
    await s.initialize()
    try:
        w=Workbook()
        w.active.append(["ID"])
        p=await projects.prepare(s,"History",file("guide.txt",b"Project AA_100\nID: First\nProject AA_200\nID: Second"),
                                 file("template.xlsx",workbook(w)),selected="AA_200")
        assert p["guide"]["definitions"]["ID"]["description"]=="Second"
        assert "First" not in str(p)
    finally:
        await s.close()


async def test_multiple_guideline_documents_merge_text_json_and_workbook_rules(tmp_path):
    s=service_at(tmp_path,Fake())
    await s.initialize()
    try:
        ref=Workbook()
        ref.active.append(["ImageName","ID","Name"])
        text=b"# Project DEMO_100\n| Field | Description |\n| ID | Keep leading zeros. |"
        structured=json.dumps({"schema":{"type":"object","properties":{
            "Name":{"type":"string","description":"Transcribe the full name."}},"required":["Name"]},
            "rules":["Preserve accents."]}).encode()
        spreadsheet=Workbook()
        spreadsheet.active.append(["Field","Instruction"])
        spreadsheet.active.append(["ID","Keep leading zeros."])
        p=await projects.prepare(s,"Combined",ref_file=file("reference.xlsx",workbook(ref)),
                                 selected="DEMO_100",
                                 guideline_files=[file("rules.md",text),file("schema.json",structured),
                                                  file("details.xlsx",workbook(spreadsheet))])
        assert [item["name"] for item in p["guidelines"]]==["rules.md","schema.json","details.xlsx"]
        assert p["guide"]["definitions"]["ID"]["description"]=="Keep leading zeros."
        assert p["guide"]["definitions"]["Name"]["description"]=="Transcribe the full name."
        assert p["guide"]["definitions"]["Name"]["required"] is True
        assert "Preserve accents." in p["guide"]["rules"]
        assert p["mappings"]["ID"]=="ID" and p["mappings"]["Name"]=="Name"
        reopened=await projects.prepare(s,"Combined",pid=p["project_id"],base=p["version"],selected="DEMO_100")
        assert reopened["fingerprint"]==p["fingerprint"]
        assert len(reopened["guidelines"])==3
    finally:
        await s.close()


async def test_project_accepts_three_guidelines_and_rejects_a_fourth(tmp_path):
    s=service_at(tmp_path,Fake())
    await s.initialize()
    try:
        ref=Workbook()
        ref.active.append(["Name"])
        guides=[file(f"part-{index}.txt",f"Instruction {index}.".encode()) for index in range(3)]
        p=await projects.prepare(s,"Three sources",ref_file=file("reference.xlsx",workbook(ref)),
                                 guideline_files=guides)
        assert len(p["guidelines"])==3
        assert all(f"Instruction {index}." in p["guide"]["rules"] for index in range(3))
        with pytest.raises(ValueError,match="no more than three"):
            await projects.prepare(s,"Four sources",ref_file=file("reference.xlsx",workbook(ref)),
                                   guideline_files=guides+[file("part-4.txt",b"Fourth instruction.")])
    finally:
        await s.close()


async def test_project_upload_endpoint_forwards_multiple_guidelines(tmp_path,monkeypatch):
    from app import main
    s=service_at(tmp_path,Fake())
    await s.initialize()
    monkeypatch.setattr(main,"batch_service",s)
    try:
        ref=Workbook()
        ref.active.append(["Name"])
        result=await main.prepare_project(name="Endpoint",guidelines=[
            file("first.md",b"Preserve accents."),file("second.txt",b"Keep all dates.")
        ],guideline=None,reference=file("reference.xlsx",workbook(ref)),selected="",project_id="",version=0)
        assert [item["name"] for item in result["guidelines"]]==["first.md","second.txt"]
        assert "Preserve accents." in result["guide"]["rules"]
        assert "Keep all dates." in result["guide"]["rules"]
    finally:
        await s.close()


def test_common_document_readers_preserve_paragraphs_and_tables(tmp_path):
    from docx import Document
    settings=Settings(_env_file=None,storage_dir=tmp_path,database_path=tmp_path/"test.db",min_free_disk_gb=1)
    doc=Document()
    doc.add_heading("Registration instructions",level=1)
    doc.add_paragraph("Preserve historical spellings.")
    table=doc.add_table(rows=2,cols=2)
    table.cell(0,0).text="Field"
    table.cell(0,1).text="Rule"
    table.cell(1,0).text="Date"
    table.cell(1,1).text="Keep the written date."
    docx=tmp_path/"guidelines.docx"
    doc.save(docx)
    parsed=read_document(docx,docx.name,settings,tmp_path/"media")
    assert "Registration instructions" in parsed["text"]
    assert "Field | Rule" in parsed["text"]
    assert "Date | Keep the written date." in parsed["text"]

    import fitz
    pdf=fitz.open()
    page=pdf.new_page()
    page.insert_text((72,72),"Keep every field exactly as written.")
    pdf_path=tmp_path/"guidelines.pdf"
    pdf.save(pdf_path)
    pdf.close()
    assert "Keep every field exactly as written." in read_document(
        pdf_path,pdf_path.name,settings,tmp_path/"media")["text"]
    csv_path=tmp_path/"rules.csv"
    csv_path.write_text("Field,Instruction\nDate,Keep its original format\n",encoding="utf-8")
    assert "| Date | Keep its original format |" in read_document(
        csv_path,csv_path.name,settings,tmp_path/"media")["text"]
    xml_path=tmp_path/"rules.xml"
    xml_path.write_text("<rules><field name='Date'>Keep its original format</field></rules>",encoding="utf-8")
    assert "field: Keep its original format" in read_document(
        xml_path,xml_path.name,settings,tmp_path/"media")["text"]
    with pytest.raises(ValueError,match="Supported guidelines"):
        read_document(tmp_path/"legacy.doc", "legacy.doc", settings,tmp_path/"media")
