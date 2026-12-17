import io
import json
import asyncio
import shutil
import uuid
import hashlib
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import aiosqlite
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from openpyxl import Workbook, load_workbook
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field, ValidationError

from .config import get_settings
from . import projects
from .performance import performance
from .verification import probe
from .provider import NVIDIAProvider, ProviderError
from .ai_engine import AIEngine
from .batches import BatchService, GuidelineResponseError, suggest_mappings, _parse_guideline_response
from .schemas import ExtractionSpec
from .saved_guidelines import (GuidelineChanged, check_revision, delete_guideline, detail, fields_for_template,
                               read_spec, saved_guidelines)

settings = get_settings()
settings.storage_dir.mkdir(parents=True, exist_ok=True)
upload_tmp = settings.storage_dir / "tmp_uploads"
upload_tmp.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(upload_tmp)
provider = AIEngine(settings, NVIDIAProvider(settings))
batch_service = BatchService(settings, provider)
guideline_jobs: dict[str, dict] = {}
guideline_tasks: dict[str, asyncio.Task] = {}
multipart_semaphore=asyncio.Semaphore(settings.concurrent_uploads)
guideline_selection_futures: dict[str,asyncio.Future] = {}
guideline_retry_functions: dict[str,object] = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    tmp=settings.storage_dir/"tmp_uploads";tmp.mkdir(parents=True,exist_ok=True)
    async with aiosqlite.connect(settings.database_path) as db:
        await db.execute("CREATE TABLE IF NOT EXISTS usage (id INTEGER PRIMARY KEY, model TEXT, prompt_tokens INTEGER, completion_tokens INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        await db.commit()
    await batch_service.initialize()
    yield
    await batch_service.close()
    await provider.close()


app = FastAPI(title="Historical Document AI Lite", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:5174",
        "http://localhost:5174",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def protect_multipart_spool(request: Request, call_next):
    """Reject oversized multipart bodies before Starlette spools them to disk."""
    is_upload=request.method in ("POST","PUT") and request.headers.get("content-type","").startswith("multipart/form-data")
    if is_upload:
        raw=request.headers.get("content-length")
        if raw and raw.isdigit():
            size=int(raw); path=request.url.path
            if path=="/api/projects": limit=(settings.max_guideline_mb+settings.max_template_mb+2)*1024**2
            elif path=="/api/guidelines/interpret": limit=settings.max_guideline_mb*1024**2+2*1024**2
            elif path=="/api/templates/inspect" or path=="/api/batches/init": limit=settings.max_template_mb*1024**2+2*1024**2
            elif path=="/api/batches": limit=settings.max_batch_mb*1024**2+8*1024**2
            elif path.endswith("/uploads"): limit=settings.max_pdf_mb*1024**2+2*1024**2
            else: limit=settings.max_image_mb*1024**2+2*1024**2
            if size>limit:
                return Response(content=json.dumps({"detail":"Multipart upload exceeds the configured request limit."}),status_code=413,media_type="application/json")
            if shutil.disk_usage(settings.storage_dir).free < settings.min_free_disk_gb*1024**3+size:
                return Response(content=json.dumps({"detail":"Upload rejected to preserve the configured free-disk reserve."}),status_code=507,media_type="application/json")
    if is_upload:
        async with multipart_semaphore: return await call_next(request)
    return await call_next(request)


class SettingsUpdate(BaseModel):
    primary_model: str = Field(min_length=2, max_length=200)
    fallback_model: str = Field(default="", max_length=200)
    primary_provider: Literal["auto", "nvidia", "gemini", "groq"] = "auto"
    max_concurrency: int = Field(ge=1, le=64)
    requests_per_minute: int = Field(ge=1, le=300)
    processing_mode: Literal["automatic"] = "automatic"
    enable_fallback_model: bool = False


async def _settings_payload():
    saved=await batch_service.runtime_settings()
    async with aiosqlite.connect(settings.database_path) as db:
        async with db.execute("SELECT COUNT(*),COALESCE(SUM(prompt_tokens),0),COALESCE(SUM(completion_tokens),0) FROM usage") as cur:
            usage=await cur.fetchone()
    catalogs=provider.model_catalog()
    async with batch_service._db() as db:
        cooldowns = dict(await db.execute_fetchall("SELECT provider,CAST(until-strftime('%s','now') AS INTEGER) FROM cooldowns WHERE until>CAST(strftime('%s','now') AS INTEGER)"))
    any_ready=any(entry["enabled"] and entry["credential_configured"] for entry in catalogs if entry["provider"] != "nvidia-parse")
    return {"api_key_configured":any_ready,"primary_provider":settings.ai_provider,"primary_model":provider.primary_model(),
            "fallback_model":provider.fallback_model(),"max_concurrency":settings.max_concurrency,
            "requests_per_minute":settings.requests_per_minute,"processing_mode":saved.get("processing_mode","automatic"),
            "enable_fallback_model":settings.enable_fallback_model,"provider_paused":not batch_service.provider_ready.is_set(),
            "max_batch_files":settings.max_batch_files,"max_batch_mb":settings.max_batch_mb,
            "max_guideline_mb":settings.max_guideline_mb,"max_template_mb":settings.max_template_mb,
            "max_image_mb":settings.max_image_mb,"max_pdf_mb":settings.max_pdf_mb,
            "concurrent_uploads":settings.concurrent_uploads,"min_free_disk_gb":settings.min_free_disk_gb,
            "usage":{"requests_with_usage":usage[0],"prompt_tokens":usage[1],"completion_tokens":usage[2],"total_tokens":usage[1]+usage[2]},
            "enable_all_verified_models":settings.enable_all_verified_models,
            "automatic":settings.ai_routing_mode=="adaptive_parallel","max_approved_models":settings.max_approved_models,
            "free_tier_only":settings.free_tier_only,"providers":catalogs,"verified_models":provider.verified_models(),"cooldowns":cooldowns}


@app.get("/api/performance")
async def get_performance(batch_id: str | None = None):
    return await performance(batch_service,batch_id)


@app.get("/api/settings")
async def get_runtime_settings():
    return await _settings_payload()


@app.get("/api/providers")
async def get_providers():
    return {"providers":provider.model_catalog(),"selection":settings.ai_provider,
            "verification":"Credential configured is not the same as endpoint access; test only with permitted synthetic data."}


@app.put("/api/settings")
async def update_runtime_settings(payload: SettingsUpdate):
    try:
        selected=payload.primary_model.strip()
        if selected=="auto" and payload.primary_provider=="auto":
            selected=""
        else:
            if ":" not in selected and payload.primary_provider!="auto":
                selected=f"{payload.primary_provider}:{selected}"
            selected=provider.validate_vision(selected)
            if payload.primary_provider!="auto" and not selected.startswith(payload.primary_provider+":"):
                raise ProviderError("Select a model belonging to the selected provider.")
        fallback=payload.fallback_model.strip()
        if fallback and payload.enable_fallback_model:
            fallback=provider.validate_vision(fallback)
        if payload.enable_fallback_model and (not fallback or fallback==(selected or provider.primary_model())):
            raise ProviderError("Select a distinct, enabled vision model for fallback.")
    except ProviderError as exc:
        raise HTTPException(422,str(exc)) from None
    values={"ai_fallback_model":fallback, "ai_primary_model":selected, "ai_provider":payload.primary_provider,
            "max_concurrency":str(payload.max_concurrency),"requests_per_minute":str(payload.requests_per_minute),
            "processing_mode":payload.processing_mode,"enable_fallback_model":str(payload.enable_fallback_model).lower()}
    settings.ai_fallback_model=fallback
    settings.ai_provider=payload.primary_provider
    settings.ai_primary_model=selected
    settings.max_concurrency=payload.max_concurrency
    settings.requests_per_minute=payload.requests_per_minute
    settings.enable_fallback_model=payload.enable_fallback_model
    provider.update_concurrency(payload.max_concurrency)
    await batch_service.save_runtime_settings(values)
    return await _settings_payload()


@app.get("/api/projects")
async def list_projects():
    return await projects.profiles(batch_service)


@app.get("/api/projects/{pid}/{version}")
async def get_project(pid:str,version:int):
    try:
        return await projects.profile(batch_service,pid,version)
    except ValueError as exc:
        raise HTTPException(404,str(exc)) from None


@app.delete("/api/projects/{pid}")
@app.delete("/api/projects/{pid}/{version}")
async def remove_project(pid: str, version: int | None = None, if_match: str | None = Header(None)):
    try:
        return await projects.delete_project(batch_service,pid,version,if_match)
    except KeyError:
        raise HTTPException(404,"Project or version not found. Refresh the project list.") from None
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None


@app.get("/api/projects/{pid}/{version}/original/{kind}")
async def project_original(pid:str,version:int,kind:Literal["guideline","reference"]):
    p = await get_project(pid,version)
    info = p[kind]
    return FileResponse(projects.original(batch_service,kind+"s",info), filename=info["name"])


@app.get("/api/projects/{pid}/{version}/original/guidelines/{index}")
async def project_guideline_original(pid:str,version:int,index:int):
    p = await get_project(pid,version)
    guides = p.get("guidelines") or [p["guideline"]]
    if not 0 <= index < len(guides):
        raise HTTPException(404,"Guideline document not found.")
    info = guides[index]
    return FileResponse(projects.original(batch_service,"guidelines",info), filename=info["name"])


@app.get("/api/projects/{pid}/{version}/visuals/{index}")
async def visual_example(pid:str, version:int, index:int):
    p=await get_project(pid,version)
    try:
        data,mime=await asyncio.to_thread(projects.visual_bytes,batch_service,p,index)
    except (KeyError,ValueError,IndexError):
        raise HTTPException(404,"Example unavailable. Check the original workbook.") from None
    return Response(content=data,media_type=mime)


class VisualReview(BaseModel):
    model: str
    authorized_free_request: bool


visual_lock=asyncio.Lock()


@app.post("/api/projects/{pid}/{version}/visuals/{index}/review")
async def review_visual(pid:str,version:int,index:int,payload:VisualReview):
    if not payload.authorized_free_request or payload.model not in provider.verified_models():
        raise HTTPException(403,"Confirm one free, authorized vision request for this example.")
    p=await get_project(pid,version)
    async with visual_lock:
        try:
            image=await asyncio.to_thread(projects.visual_bytes,batch_service,p,index)
            key,context=await asyncio.to_thread(projects.visual_context,batch_service,p,index)
        except (KeyError,IndexError,ValueError,OSError):
            raise HTTPException(404,"Missing or changed example. Restore the original guideline.") from None
        async with batch_service._db() as db:
            source_sha = p["guide"]["placements"][index].get("guideline_sha256",p["guideline"]["sha256"])
            ids = [p["fingerprint"],source_sha,*p.get("legacy_ids",[])]
            marks = ",".join("?" for _ in ids)
            saved=await db.execute_fetchall(f"SELECT result_json FROM guideline_sections WHERE kind='visual' AND section_key=? AND checksum IN ({marks})",
                                           (key,*ids))
            if saved:
                return {"cached":True,"interpretation":json.loads(saved[0][0])}
            if await db.execute_fetchall("SELECT until FROM cooldowns WHERE provider=? AND until>CAST(strftime('%s','now') AS INTEGER)",(payload.model.split(":")[0],)):
                raise HTTPException(429,"The provider is cooling down.")
            try:
                result=await _call(lambda:provider.interpret_guidelines(payload.model,context,[image]))
                part=_parse_guideline_response(result,"visual example")
            except (GuidelineResponseError,ProviderError):
                raise HTTPException(422,"The example could not be interpreted. Review it manually.") from None
            raw=part.model_dump_json(exclude_none=True)
            await db.execute("INSERT OR IGNORE INTO guideline_sections(checksum,section_key,kind,source_ref,result_json) VALUES(?,?,'visual',?,?)",
                             (source_sha,key,str(index),raw))
            await db.commit()
            return {"cached":False,"interpretation":json.loads(raw)}


@app.post("/api/projects")
async def prepare_project(name:str=Form(...),guidelines:list[UploadFile]=File(default=[]),
                          guideline:UploadFile|None=File(None),reference:UploadFile|None=File(None),
                          selected:str=Form(""),project_id:str=Form(""),version:int=Form(0)):
    try:
        if len(guidelines)>3:
            raise HTTPException(422,"Upload no more than three guideline documents.")
        files=[item for item in guidelines if item.filename] or ([guideline] if guideline and guideline.filename else [])
        return await projects.prepare(batch_service,name,ref_file=reference,selected=selected, pid=project_id,
                                      base=version,guideline_files=files)
    except (ValidationError, UnicodeError):
        raise HTTPException(422,"Check guideline encoding and extraction schema.") from None
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None


@app.post("/api/projects/{pid}/approve")
async def approve_project(pid:str, payload:projects.Approval):
    try:
        return await projects.approve(batch_service,pid,payload)
    except ValidationError:
        raise HTTPException(422,"Check the selected key, types and output field count.") from None
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None


@app.post("/api/projects/{pid}/start",status_code=201)
async def start_project(pid:str, payload:projects.Launch):
    try:
        return await projects.launch(batch_service,pid,payload)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None


@app.post("/api/batches/{batch_id}/pause")
async def pause_batch(batch_id:str):
    await batch_service.pause(batch_id)
    return {"status":"paused"}


@app.post("/api/guidelines/interpret")
async def interpret_guidelines(file: UploadFile = File(...), external_processing_authorized: bool = Form(False)):
    if not external_processing_authorized:
        raise HTTPException(403, "Confirm that guideline content may be sent to the selected cloud provider before interpretation.")
    name=Path(file.filename or "guideline.txt").name
    suffix=Path(name).suffix.lower()
    if suffix not in (".pdf", ".docx", ".txt", ".md", ".json", ".xlsx"):
        raise HTTPException(415, "Guideline must be PDF, DOCX, TXT, MD, JSON, or XLSX.")
    limit=settings.max_guideline_mb*1024*1024
    stored=settings.storage_dir/"guidelines"/"originals"
    stored.mkdir(parents=True,exist_ok=True)
    source=settings.storage_dir/"tmp_uploads"/f"incoming-{uuid.uuid4().hex}{suffix}"
    size=0;upload_digest=hashlib.sha256()
    try:
        with source.open("wb") as output:
            while chunk:=await file.read(1024*1024):
                size+=len(chunk)
                if size>limit:
                    raise HTTPException(413,f"Guideline file exceeds the configured {settings.max_guideline_mb} MB limit.")
                if shutil.disk_usage(settings.storage_dir).free < settings.min_free_disk_gb*1024**3+len(chunk):
                    raise HTTPException(507,"Upload stopped to preserve the configured free-disk reserve.")
                output.write(chunk);upload_digest.update(chunk)
        durable=stored/f"{upload_digest.hexdigest()}-{name}"
        if durable.exists(): source.unlink(missing_ok=True)
        else: source.replace(durable)
        source=durable
        job_id=uuid.uuid4().hex
        guideline_jobs[job_id]={"status":"queued","stage":"uploaded","percent":5,"detail":"Guideline uploaded locally.","result":None,"error":None,"source_path":str(source),"filename":name}
        async def progress(stage,percent,detail):
            if job_id in guideline_jobs:
                guideline_jobs[job_id].update(status="processing",stage=stage,percent=percent,detail=detail)
        async def process():
            try:
                async def choose_project(project_ids):
                    selected = guideline_jobs[job_id].get("selected_project")
                    if selected in project_ids:
                        return selected
                    future=asyncio.get_running_loop().create_future()
                    guideline_selection_futures[job_id]=future
                    guideline_jobs[job_id].update(status="awaiting_selection",stage="awaiting_selection",percent=50,
                        detail="Multiple project specifications found. Select the applicable specification.",project_ids=project_ids)
                    try: return await future
                    finally: guideline_selection_futures.pop(job_id,None)
                spec_id,spec,cached=await batch_service.interpret_guidelines_path(source,name,progress,choose_project)
                coverage=spec.get("coverage",{})
                complete=coverage.get("complete",True)
                status="ready" if complete else "ready_with_warnings"
                guideline_jobs[job_id].update(status=status,stage=status,percent=100,
                    detail="Guideline interpreted." if complete else "Guideline interpretation has unresolved coverage or conflicting instructions.",
                    result={**detail(spec_id,spec),"cached":cached})
            except asyncio.CancelledError:
                guideline_jobs[job_id].update(status="cancelled",stage="cancelled",detail="Guideline interpretation cancelled.")
                raise
            except (GuidelineResponseError, ProviderError) as exc:
                job=guideline_jobs[job_id]
                code=getattr(exc,"status_code",None)
                quota=getattr(exc,"quota_exhausted",False)
                stage=job["stage"]
                section=getattr(exc,"section",None)
                job.update(status="paused",stage="paused",failed_stage=stage,section=section,
                    error=str(exc),quota_exhausted=quota,http_status=code,can_resume=True,
                    model=getattr(exc,"model",None),attempts=getattr(exc,"attempts",1),
                    completed_sections=getattr(exc,"completed_sections",0),
                    detail="Provider quota or rate limit reached." if quota else
                           "Interpretation paused. The upload and completed sections are saved.")
            except Exception as exc:
                job=guideline_jobs[job_id]
                stage=job["stage"]
                safe=str(exc) if type(exc) is ValueError else f"Processing stopped during {stage} ({type(exc).__name__})."
                job.update(status="failed",stage="failed",failed_stage=stage,error=safe,can_resume=False)
            finally:
                guideline_tasks.pop(job_id,None)
        guideline_retry_functions[job_id]=process
        guideline_tasks[job_id]=asyncio.create_task(process())
        return {"job_id":job_id,"status":"queued"}
    except HTTPException:
        source.unlink(missing_ok=True)
        raise
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    except Exception:
        source.unlink(missing_ok=True)
        raise


@app.get("/api/guidelines/jobs/{job_id}")
async def guideline_job(job_id: str):
    job=guideline_jobs.get(job_id)
    if not job: raise HTTPException(404,"Guideline processing job not found.")
    return {"job_id":job_id} | {key:value for key,value in job.items() if key not in ("result","source_path","filename")} | (job.get("result") or {})


@app.post("/api/guidelines/jobs/{job_id}/cancel")
async def cancel_guideline_job(job_id: str):
    task=guideline_tasks.get(job_id)
    if not task: raise HTTPException(409,"Guideline job is no longer cancellable.")
    task.cancel()
    return {"status":"cancelling"}


@app.post("/api/guidelines/jobs/{job_id}/select-project")
async def select_guideline_project(job_id: str, payload: dict):
    future=guideline_selection_futures.get(job_id)
    job=guideline_jobs.get(job_id)
    project_id=payload.get("project_id")
    if not future or not job or project_id not in job.get("project_ids",[]):
        raise HTTPException(422,"Select one of the discovered project specifications.")
    if not future.done(): future.set_result(project_id)
    guideline_jobs[job_id].update(status="processing",stage="extracting",selected_project=project_id,
                                  detail=f"Interpreting the {project_id} specification.")
    return {"status":"processing","project_id":project_id}


@app.post("/api/guidelines/jobs/{job_id}/retry")
async def retry_guideline_job(job_id: str):
    job=guideline_jobs.get(job_id);runner=guideline_retry_functions.get(job_id)
    if not job or not runner or job.get("status")!="paused":
        raise HTTPException(409,"Only a paused guideline job can be resumed from saved section results.")
    if not Path(job.get("source_path","")).is_file(): raise HTTPException(410,"The preserved guideline source is no longer available; upload it again.")
    if job_id in guideline_tasks: raise HTTPException(409,"Guideline job is already running.")
    for key in ("failed_stage","section","model","http_status","attempts","completed_sections","can_resume"):
        job.pop(key,None)
    job.update(status="queued",stage="queued",percent=5,detail="Resuming from cached successful sections.",error=None,quota_exhausted=False)
    guideline_tasks[job_id]=asyncio.create_task(runner())
    return {"status":"queued"}


@app.get("/api/guidelines")
async def list_saved_guidelines():
    async with aiosqlite.connect(settings.database_path) as db:
        return {"guidelines": await saved_guidelines(db)}


@app.get("/api/guidelines/{spec_id}")
async def load_saved_guideline(spec_id: str):
    async with aiosqlite.connect(settings.database_path) as db:
        async with db.execute("SELECT source_name,created_at,spec_json FROM guideline_cache WHERE id=?", (spec_id,)) as cur:
            row = await cur.fetchone()
    if not row:
        raise HTTPException(404, "Saved guideline not found. Refresh the list and choose another guideline.")
    try:
        spec = read_spec(row[2])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {**detail(spec_id,spec), "source_name": row[0], "created_at": row[1]}


@app.delete("/api/guidelines/{spec_id}")
async def remove_saved_guideline(spec_id: str, if_match: str | None = Header(None)):
    try:
        async with batch_service._db() as db:
            await delete_guideline(db,spec_id,if_match)
    except KeyError:
        raise HTTPException(404,"Saved guideline not found. Refresh the list.") from None
    except GuidelineChanged as exc:
        raise HTTPException(409,str(exc)) from None
    for job_id,job in list(guideline_jobs.items()):
        if (job.get("result") or {}).get("spec_id")==spec_id:
            guideline_jobs.pop(job_id,None)
            guideline_retry_functions.pop(job_id,None)
    return {"deleted":spec_id}


@app.put("/api/guidelines/{spec_id}")
async def correct_guideline_spec(spec_id: str, payload: dict, if_match: str | None = Header(None)):
    try:
        spec = ExtractionSpec.model_validate(payload)
    except Exception:
        raise HTTPException(422, "The corrected extraction specification is invalid.") from None
    if not spec.fields:
        raise HTTPException(422, "At least one extraction field is required.")
    stored = spec.model_dump(mode="json", exclude_none=True)
    stored["json_schema"] = spec.json_schema()
    async with aiosqlite.connect(settings.database_path) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute("SELECT spec_json FROM guideline_cache WHERE id=?", (spec_id,)) as cur:
            row = await cur.fetchone()
        if not row:
            raise HTTPException(404, "Guideline specification not found.")
        current = read_spec(row[0])
        try:
            check_revision(current, if_match)
        except GuidelineChanged as exc:
            raise HTTPException(409, str(exc)) from None
        # User corrections can edit rules and fields, never provenance or project identity.
        for key in ("source_sha256", "project_specifications", "selected_project_specification",
                    "coverage", "inspection_warnings", "ambiguities", "text_model", "vision_model",
                    "interpretation_version", "field_variants", "worksheets"):
            stored.pop(key, None)
            if key in current:
                stored[key] = current[key]
        await db.execute("UPDATE guideline_cache SET spec_json=? WHERE id=?", (json.dumps(stored, ensure_ascii=False), spec_id))
        await db.commit()
    return detail(spec_id, stored)


@app.post("/api/templates/inspect")
async def inspect_template(spec_id: str = Form(...), file: UploadFile = File(...)):
    raw = await file.read(settings.max_template_mb * 1024 * 1024 + 1)
    if len(raw) > settings.max_template_mb * 1024 * 1024:
        raise HTTPException(413, f"Template exceeds {settings.max_template_mb} MB.")
    try:
        template = await batch_service.template_info(raw, file.filename or "template.xlsx")
    except ValueError as e:
        raise HTTPException(415, str(e)) from None
    async with aiosqlite.connect(settings.database_path) as db:
        async with db.execute("SELECT spec_json FROM guideline_cache WHERE id=?", (spec_id,)) as cur:
            row = await cur.fetchone()
    if not row:
        raise HTTPException(404, "Guideline specification not found.")
    try:
        spec = read_spec(row[0])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    suggestions = suggest_mappings(fields_for_template(spec), template)
    return {"template":template, "suggested_mappings":suggestions, "template_sha256":hashlib.sha256(raw).hexdigest()}


@app.post("/api/batches", status_code=202)
async def create_batch(spec_id: str = Form(...), files: list[UploadFile] = File(...), template: UploadFile | None = File(None), external_processing_authorized: bool = Form(False),
                         guideline_revision: str | None = Form(None), mappings: str | None = Form(None),
                         reviewed_warnings: bool = Form(False), template_sha256: str | None = Form(None)):
    try:
        return await batch_service.create_batch(spec_id, files, template, external_processing_authorized,
            mappings=mappings, expected_revision=guideline_revision, reviewed=reviewed_warnings, template_sha256=template_sha256)
    except GuidelineChanged as e:
        raise HTTPException(409, str(e)) from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@app.post("/api/batches/init", status_code=201)
async def initialize_batch(spec_id: str = Form(...), template: UploadFile | None = File(None), external_processing_authorized: bool = Form(False),
                         guideline_revision: str | None = Form(None), mappings: str | None = Form(None),
                         reviewed_warnings: bool = Form(False), template_sha256: str | None = Form(None)):
    try:
        return await batch_service.initialize_batch(spec_id, template, external_processing_authorized,
            mappings=mappings, expected_revision=guideline_revision, reviewed=reviewed_warnings, template_sha256=template_sha256)
    except GuidelineChanged as e:
        raise HTTPException(409, str(e)) from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@app.get("/api/batches/{batch_id}/uploaded-checksums")
async def uploaded_checksums(batch_id: str):
    try:
        return {"checksums": await batch_service.uploaded_checksums(batch_id)}
    except Exception:
        raise HTTPException(404, "Batch not found.") from None


@app.post("/api/batches/{batch_id}/uploads", status_code=202)
async def add_batch_upload(batch_id: str, file: UploadFile = File(...), sha256:str|None=Form(None)):
    try:
        return await batch_service.add_upload(batch_id, file, sha256)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@app.post("/api/batches/{batch_id}/resume")
async def resume_batch(batch_id: str, budget:int|None=None, free_usage_confirmed:bool=False):
    if budget is not None and not free_usage_confirmed:
        raise HTTPException(403,"Reconfirm free usage before raising the request cap.")
    if budget is not None and not 1<=budget<=10000:
        raise HTTPException(422,"Enter a request budget from 1 to 10000.")
    try:
        return await batch_service.resume_batch(batch_id,budget)
    except KeyError as e:
        raise HTTPException(404, str(e)) from None


@app.get("/api/batches/{batch_id}")
async def batch_status(batch_id: str):
    try:
        return await batch_service.batch_status(batch_id)
    except KeyError as e:
        raise HTTPException(404, str(e)) from None


@app.get("/api/batches")
async def batch_history():
    return {"batches":await batch_service.history()}


@app.get("/api/batches/{batch_id}/results")
async def batch_results(batch_id: str):
    try:
        rows = await batch_service.results(batch_id)
    except Exception:
        raise HTTPException(404, "Batch not found.") from None
    return {"rows": rows, "verified": False}


@app.get("/api/batches/{batch_id}/documents/{document_id}/image")
async def document_image(batch_id: str, document_id: str):
    try:
        path,source,page=await batch_service.source_image(batch_id,document_id)
    except KeyError as e:
        raise HTTPException(404,str(e)) from None
    media={".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".webp":"image/webp"}.get(path.suffix.lower(),"application/octet-stream")
    from urllib.parse import quote
    return FileResponse(path,media_type=media,headers={"X-Source-Filename":quote(source),"X-Source-Page":str(page or "")})


@app.get("/api/batches/{batch_id}/issues.csv")
async def download_issues(batch_id: str):
    try:
        data=await batch_service.issue_csv(batch_id)
    except KeyError as e:
        raise HTTPException(404,str(e)) from None
    return Response(data,media_type="text/csv; charset=utf-8",headers={"Content-Disposition":'attachment; filename="historical-document-issues.csv"'})


@app.post("/api/batches/{batch_id}/cancel")
async def cancel_batch(batch_id: str):
    try:
        await batch_service.cancel(batch_id)
    except KeyError as e:
        raise HTTPException(404, str(e)) from None
    return {"status":"cancelled"}


@app.post("/api/batches/{batch_id}/retry")
async def retry_batch(batch_id: str, document_id: str | None = None):
    try:
        return await batch_service.retry(batch_id, document_id)
    except Exception:
        raise HTTPException(404, "Batch or failed document not found.") from None


@app.get("/api/batches/{batch_id}/workbook")
async def download_batch_workbook(batch_id: str, include_issues: bool = True, partial: bool | None = None):
    try:
        status = await batch_service.batch_status(batch_id)
        incomplete = status["status"] != "complete" or not status["total"]
        if partial is False and incomplete:
            raise HTTPException(409, "The batch is incomplete. Download partial Excel or resolve the remaining pages.")
        filename = "historical-document-" + ("partial-" if partial or incomplete else "") + "results-unverified.xlsx"
        data = await batch_service.export_workbook(batch_id, include_issues)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None
    except KeyError as e:
        raise HTTPException(404, str(e)) from None
    from fastapi.responses import StreamingResponse
    return StreamingResponse(io.BytesIO(data), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'})


class ExtractRequest(BaseModel):
    guidelines: str = Field(min_length=1, max_length=12000)
    fields: list[str] = Field(min_length=1, max_length=40)
    model: str | None = None


def _model(candidate: str | None) -> str:
    allowed={settings.nvidia_primary_model,settings.nvidia_fallback_model,settings.nvidia_alternative_model,
        settings.nvidia_small_model,settings.nvidia_omni_model,settings.nvidia_glm_model,settings.gemini_model,settings.gemini_flash_model,
        settings.groq_vision_model,settings.groq_text_model,settings.groq_fast_text_model}
    if candidate and candidate not in allowed and not any(candidate.startswith(f"{p}:") for p in ("nvidia","gemini","groq")):
        raise HTTPException(400,"Model must match a configured provider candidate.")
    return candidate or provider.primary_model()


def _mime_and_validate(data: bytes, declared: str) -> str:
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"Image exceeds {settings.max_upload_mb} MB.")
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
            fmt = (im.format or "").upper()
    except (UnidentifiedImageError, OSError):
        raise HTTPException(415, "Upload a valid PNG, JPEG, or WEBP image.") from None
    mime = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}.get(fmt)
    if not mime:
        raise HTTPException(415, "Upload a valid PNG, JPEG, or WEBP image.")
    return mime


async def _call(fn):
    try:
        result = await fn()
        usage = result.get("usage")
        if usage:
            async with aiosqlite.connect(settings.database_path) as db:
                await db.execute("INSERT INTO usage(model,prompt_tokens,completion_tokens,provider,latency_ms) VALUES (?,?,?,?,?)",
                                 (result["model"],usage.get("prompt_tokens"),usage.get("completion_tokens"),result.get("provider"),result.get("latency_ms")))
                await db.commit()
        return result
    except ProviderError as e:
        code=e.status_code if e.status_code in (400,401,402,403,404,422,429) else (429 if e.quota_exhausted else 503)
        raise HTTPException(code, str(e)) from None


@app.get("/api/health")
async def health():
    status=await _settings_payload()
    return {"status":"ok","api_key_configured":status["api_key_configured"],"primary_provider":settings.ai_provider,
            "primary_model":provider.primary_model(),"fallback_model":provider.fallback_model(),
            "providers":provider.model_catalog(),"provider_paused":await batch_service.provider_paused()}


@app.post("/api/provider/resume")
async def resume_provider():
    if not any(p["enabled"] and p["credential_configured"] for p in provider.model_catalog() if p["provider"]!="nvidia-parse"):
        raise HTTPException(503,"Enable and configure an approved provider before resuming processing.")
    return await batch_service.resume_provider()


class VisionCheck(BaseModel):
    model: str
    free_synthetic_request_authorized: bool


@app.post("/api/provider/verify-vision")
async def verify_vision(payload:VisionCheck):
    return await _verify(payload,True)


@app.post("/api/provider/verify")
async def verify_candidate(payload: VisionCheck):
    return await _verify(payload,False)


async def _verify(payload,vision_only):
    if not payload.free_synthetic_request_authorized:
        raise HTTPException(403,"Confirm authorization for one free synthetic request.")
    try:
        return await probe(batch_service,payload.model,vision_only)
    except ProviderError as exc:
        raise HTTPException(exc.status_code or 503,str(exc)) from None


@app.post("/api/provider/test")
async def test_provider(model: str | None = None):
    return await _call(lambda: provider.test_connection(_model(model)))


@app.post("/api/provider/test-image")
async def test_image(file: UploadFile = File(...), model: str | None = Form(None), synthetic_test_confirmed: bool = Form(False)):
    if not synthetic_test_confirmed:
        raise HTTPException(403, "The image test accepts synthetic or public test material only; confirm before sending it.")
    data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    mime = _mime_and_validate(data, file.content_type or "")
    return await _call(lambda: provider.test_image(_model(model), data, mime))


@app.post("/api/provider/nemotron-parse/test-image")
async def test_nemotron_parse(file: UploadFile = File(...), synthetic_test_confirmed: bool = Form(False)):
    if not synthetic_test_confirmed:
        raise HTTPException(403, "The image test accepts synthetic or public test material only; confirm before sending it.")
    data=await file.read(settings.max_upload_mb*1024*1024+1)
    mime=_mime_and_validate(data,file.content_type or "")
    if mime not in ("image/png","image/jpeg"):
        raise HTTPException(415,"Nemotron Parse accepts PNG or JPEG page images.")
    return await _call(lambda:provider.parse_image(data,mime))


@app.post("/api/extract")
async def extract(guidelines: str = Form(""), fields: str = Form('["name", "date", "location"]'),
                  files: list[UploadFile] = File(...), template: UploadFile | None = File(None),
                  guidelines_file: UploadFile | None = File(None), external_processing_authorized: bool = Form(False)):
    if not external_processing_authorized:
        raise HTTPException(403, "Confirm that guideline and document data may be sent to the selected cloud provider before extraction.")
    if not files:
        raise HTTPException(400, "Upload at least one image.")
    if guidelines_file is not None:
        raw = await guidelines_file.read(2 * 1024 * 1024 + 1)
        suffix = Path(guidelines_file.filename or "").suffix.lower()
        try:
            if suffix in (".txt", ".md"):
                guidelines = raw.decode("utf-8-sig")
            elif suffix == ".docx":
                from docx import Document
                guidelines = "\n".join(p.text for p in Document(io.BytesIO(raw)).paragraphs)
            elif suffix == ".pdf":
                import fitz
                with fitz.open(stream=raw, filetype="pdf") as pdf:
                    guidelines = "\n".join(page.get_text() for page in pdf)
            else:
                raise HTTPException(415, "Guidelines must be TXT, MD, DOCX, or PDF.")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(422, "Could not read the guidelines file.") from None
    try:
        field_names = json.loads(fields)
        request = ExtractRequest(guidelines=guidelines, fields=field_names)
    except (json.JSONDecodeError, ValidationError, TypeError):
        raise HTTPException(422, "Provide extraction guidelines and a JSON list of field names.") from None
    if template is not None:
        if not (template.filename or "").lower().endswith(".xlsx"):
            raise HTTPException(415, "Template must be an XLSX workbook.")
        try:
            twb = load_workbook(io.BytesIO(await template.read()), read_only=True, data_only=True)
            headers = [str(c.value).strip() for c in next(twb.active.iter_rows(min_row=1, max_row=1)) if c.value]
            if headers:
                request.fields = headers
        except Exception:
            raise HTTPException(415, "Could not read the first row of the XLSX template.") from None
    model = _model(None)
    rows = []
    for file in files:
        data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
        mime = _mime_and_validate(data, file.content_type or "")
        result = await _call(lambda d=data, m=mime: provider.extract(model, d, m, request.guidelines, request.fields))
        try:
            rows.append({"source": Path(file.filename or "document").name, **json.loads(result["text"])})
        except (json.JSONDecodeError, TypeError):
            raise HTTPException(502, "Model returned invalid structured JSON.") from None
    return {"rows": rows, "model": model}


@app.post("/api/workbook")
async def workbook(rows: str = Form(...), template: UploadFile | None = File(None)):
    try:
        rows = json.loads(rows)
    except json.JSONDecodeError:
        raise HTTPException(400, "Rows must contain valid JSON.") from None
    if not isinstance(rows, list) or not rows:
        raise HTTPException(400, "Provide extracted rows to create a workbook.")
    if template is not None:
        if not (template.filename or "").lower().endswith(".xlsx"):
            raise HTTPException(415, "Template must be an XLSX workbook.")
        try:
            wb = load_workbook(io.BytesIO(await template.read()))
            ws = wb.active
            headers = [str(c.value).strip() for c in next(ws.iter_rows(min_row=1, max_row=1)) if c.value]
            if not headers:
                raise ValueError("Missing header row")
        except Exception:
            raise HTTPException(415, "Could not read the first row of the XLSX template.") from None
    else:
        wb = Workbook()
        ws = wb.active
        ws.title = "Extracted Data"
        headers = list(dict.fromkeys(k for row in rows if isinstance(row, dict) for k in row))
        ws.append(headers)
    for row in rows:
        values = [row.get(h) for h in headers]
        if template is not None:
            ws.append(values)
        else:
            ws.append(values)
    out = io.BytesIO()
    wb.save(out)
    from fastapi.responses import StreamingResponse
    from io import BytesIO
    return StreamingResponse(BytesIO(out.getvalue()), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="historical-document-extraction.xlsx"'})
