"""HTTP API for the guidelines-first workflow.

Only three kinds of external calls remain:
1. Project extraction: page image -> fields (through the request ledger and router).
2. Explicit synthetic provider checks (/api/provider/verify*), consent-gated.
3. Nemotron Parse synthetic image test, consent-gated.

Guideline interpretation and column suggestion are local only. The old
"Advanced guideline tools" endpoints were removed in the redesign and return
HTTP 410 with a short pointer to /api/projects.
"""
import io
import json
import asyncio
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import aiosqlite
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field, ValidationError

from .config import get_settings, provider_priority
from . import projects
from .performance import performance
from .verification import probe
from .provider import NVIDIAProvider, ProviderError
from .ai_engine import AIEngine
from .batches import BatchService

settings = get_settings()
settings.storage_dir.mkdir(parents=True, exist_ok=True)
upload_tmp = settings.storage_dir / "tmp_uploads"
upload_tmp.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(upload_tmp)
provider = AIEngine(settings, NVIDIAProvider(settings))
batch_service = BatchService(settings, provider)
multipart_semaphore = asyncio.Semaphore(settings.concurrent_uploads)


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    tmp = settings.storage_dir / "tmp_uploads"
    tmp.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(settings.database_path) as db:
        await db.execute("CREATE TABLE IF NOT EXISTS usage (id INTEGER PRIMARY KEY, model TEXT, prompt_tokens INTEGER, completion_tokens INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        await db.commit()
    await batch_service.initialize()
    await projects.ensure_default(batch_service)
    yield
    await batch_service.close()
    await provider.close()


app = FastAPI(title="Historical Document AI Lite", version="0.2.0", lifespan=lifespan)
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
    is_upload = request.method in ("POST", "PUT") and request.headers.get("content-type", "").startswith("multipart/form-data")
    if is_upload:
        raw = request.headers.get("content-length")
        if raw and raw.isdigit():
            size = int(raw); path = request.url.path
            if path == "/api/projects": limit = (settings.max_guideline_mb + settings.max_template_mb + 2) * 1024**2
            elif path.endswith("/uploads"): limit = settings.max_pdf_mb * 1024**2 + 2 * 1024**2
            else: limit = settings.max_image_mb * 1024**2 + 2 * 1024**2
            if size > limit:
                return Response(content=json.dumps({"detail": "Multipart upload exceeds the configured request limit."}), status_code=413, media_type="application/json")
            if shutil.disk_usage(settings.storage_dir).free < settings.min_free_disk_gb * 1024**3 + size:
                return Response(content=json.dumps({"detail": "Upload rejected to preserve the configured free-disk reserve."}), status_code=507, media_type="application/json")
    if is_upload:
        async with multipart_semaphore:
            return await call_next(request)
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
    saved = await batch_service.runtime_settings()
    async with aiosqlite.connect(settings.database_path) as db:
        async with db.execute("SELECT COUNT(*),COALESCE(SUM(prompt_tokens),0),COALESCE(SUM(completion_tokens),0) FROM usage") as cur:
            usage = await cur.fetchone()
    catalogs = provider.model_catalog()
    async with batch_service._db() as db:
        cooldowns = dict(await db.execute_fetchall("SELECT provider,CAST(until-strftime('%s','now') AS INTEGER) FROM cooldowns WHERE until>CAST(strftime('%s','now') AS INTEGER)"))
    any_ready = any(entry["enabled"] and entry["credential_configured"] for entry in catalogs if entry["provider"] != "nvidia-parse")
    return {"api_key_configured": any_ready, "primary_provider": settings.ai_provider, "primary_model": provider.primary_model(),
            "fallback_model": provider.fallback_model(), "max_concurrency": settings.max_concurrency,
            "requests_per_minute": settings.requests_per_minute, "processing_mode": saved.get("processing_mode", "automatic"),
            "enable_fallback_model": settings.enable_fallback_model, "provider_paused": not batch_service.provider_ready.is_set(),
            "max_batch_files": settings.max_batch_files, "max_batch_mb": settings.max_batch_mb,
            "max_guideline_mb": settings.max_guideline_mb, "max_template_mb": settings.max_template_mb,
            "max_image_mb": settings.max_image_mb, "max_pdf_mb": settings.max_pdf_mb,
            "concurrent_uploads": settings.concurrent_uploads, "min_free_disk_gb": settings.min_free_disk_gb,
            "usage": {"requests_with_usage": usage[0], "prompt_tokens": usage[1], "completion_tokens": usage[2], "total_tokens": usage[1] + usage[2]},
            "enable_all_verified_models": settings.enable_all_verified_models,
            "automatic": settings.ai_routing_mode == "adaptive_parallel", "max_approved_models": settings.max_approved_models,
            "free_tier_only": settings.free_tier_only, "quota_exhaustion_policy": settings.quota_exhaustion_policy,
            "max_quota_wait_seconds": settings.max_quota_wait_seconds,
            "session_id": batch_service.session_id,
            "configured_providers": provider.configured_providers(),
            "providers": catalogs, "verified_models": provider.verified_models(), "cooldowns": cooldowns}


@app.get("/api/performance")
async def get_performance(batch_id: str | None = None):
    return await performance(batch_service, batch_id)


@app.get("/api/settings")
async def get_runtime_settings():
    return await _settings_payload()


@app.get("/api/providers")
async def get_providers():
    return {"providers": provider.model_catalog(), "selection": settings.ai_provider,
            "verification": "Credential configured is not the same as endpoint access; test only with permitted synthetic data."}


@app.get("/api/providers/configured")
async def get_configured_providers():
    """Usable providers and models given the current .env. No key values are returned."""
    names = list(provider.configured_providers())  # startup order, PROVIDER_PRIORITY
    configured = set(names)
    by_name = {entry["provider"]: entry for entry in provider.model_catalog()}
    result = []
    for name in names:
        entry = by_name.get(name)
        if not entry:
            continue
        result.append({"provider": name, "configured": True,
                       "models": [{"id": model["id"], "capability": model["capability"]}
                                  for model in entry["models"] if model["capability"] != "text"]})
    return {"providers": result, "names": names, "priority": provider_priority(settings)}


@app.put("/api/settings")
async def update_runtime_settings(payload: SettingsUpdate):
    try:
        selected = payload.primary_model.strip()
        if selected == "auto" and payload.primary_provider == "auto":
            selected = ""
        else:
            if ":" not in selected and payload.primary_provider != "auto":
                selected = f"{payload.primary_provider}:{selected}"
            selected = provider.validate_vision(selected)
            if payload.primary_provider != "auto" and not selected.startswith(payload.primary_provider + ":"):
                raise ProviderError("Select a model belonging to the selected provider.")
        fallback = payload.fallback_model.strip()
        if fallback and payload.enable_fallback_model:
            fallback = provider.validate_vision(fallback)
        if payload.enable_fallback_model and (not fallback or fallback == (selected or provider.primary_model())):
            raise ProviderError("Select a distinct, enabled vision model for fallback.")
    except ProviderError as exc:
        raise HTTPException(422, str(exc)) from None
    values = {"ai_fallback_model": fallback, "ai_primary_model": selected, "ai_provider": payload.primary_provider,
              "max_concurrency": str(payload.max_concurrency), "requests_per_minute": str(payload.requests_per_minute),
              "processing_mode": payload.processing_mode, "enable_fallback_model": str(payload.enable_fallback_model).lower()}
    settings.ai_fallback_model = fallback
    settings.ai_provider = payload.primary_provider
    settings.ai_primary_model = selected
    settings.max_concurrency = payload.max_concurrency
    settings.requests_per_minute = payload.requests_per_minute
    settings.enable_fallback_model = payload.enable_fallback_model
    provider.update_concurrency(payload.max_concurrency)
    await batch_service.save_runtime_settings(values)
    return await _settings_payload()


@app.get("/api/projects")
async def list_projects():
    return await projects.profiles(batch_service)


@app.get("/api/projects/{pid}/{version}")
async def get_project(pid: str, version: int):
    try:
        p = await projects.profile(batch_service, pid, version)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None
    return {**p, "built_in": projects.is_default_profile(p)}


@app.delete("/api/projects/{pid}")
@app.delete("/api/projects/{pid}/{version}")
async def remove_project(pid: str, version: int | None = None, if_match: str | None = Header(None)):
    try:
        return await projects.delete_project(batch_service, pid, version, if_match)
    except KeyError:
        raise HTTPException(404, "Project or version not found. Refresh the project list.") from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@app.get("/api/projects/{pid}/{version}/original/{kind}")
async def project_original(pid: str, version: int, kind: Literal["guideline", "reference"]):
    p = await get_project(pid, version)
    info = p[kind]
    return FileResponse(projects.original(batch_service, kind + "s", info), filename=info["name"])


@app.get("/api/projects/{pid}/{version}/original/guidelines/{index}")
async def project_guideline_original(pid: str, version: int, index: int):
    p = await get_project(pid, version)
    guides = p.get("guidelines") or [p["guideline"]]
    if not 0 <= index < len(guides):
        raise HTTPException(404, "Guideline document not found.")
    info = guides[index]
    return FileResponse(projects.original(batch_service, "guidelines", info), filename=info["name"])


@app.get("/api/projects/{pid}/{version}/visuals/{index}")
async def visual_example(pid: str, version: int, index: int):
    """Serve an embedded guideline example image locally. No cloud call is made."""
    p = await get_project(pid, version)
    try:
        data, mime = await asyncio.to_thread(projects.visual_bytes, batch_service, p, index)
    except (KeyError, ValueError, IndexError):
        raise HTTPException(404, "Example unavailable. Check the original workbook.") from None
    return Response(content=data, media_type=mime)


@app.post("/api/projects")
async def prepare_project(name: str = Form(...), guidelines: list[UploadFile] = File(default=[]),
                          guideline: UploadFile | None = File(None), reference: UploadFile | None = File(None),
                          selected: str = Form(""), project_id: str = Form(""), version: int = Form(0)):
    try:
        if len(guidelines) > 3:
            raise HTTPException(422, "Upload no more than three guideline documents.")
        files = [item for item in guidelines if item.filename] or ([guideline] if guideline and guideline.filename else [])
        return await projects.prepare(batch_service, name, ref_file=reference, selected=selected, pid=project_id,
                                      base=version, guideline_files=files)
    except (ValidationError, UnicodeError):
        raise HTTPException(422, "Check guideline encoding and extraction schema.") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.post("/api/projects/{pid}/approve")
async def approve_project(pid: str, payload: projects.Approval):
    try:
        return await projects.approve(batch_service, pid, payload)
    except ValidationError:
        raise HTTPException(422, "Check the selected key, types and output field count.") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.post("/api/projects/{pid}/start", status_code=201)
async def start_project(pid: str, payload: projects.Launch):
    try:
        return await projects.launch(batch_service, pid, payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@app.get("/api/batches/{batch_id}/uploaded-checksums")
async def uploaded_checksums(batch_id: str):
    try:
        return {"checksums": await batch_service.uploaded_checksums(batch_id)}
    except Exception:
        raise HTTPException(404, "Batch not found.") from None


@app.post("/api/batches/{batch_id}/uploads", status_code=202)
async def add_batch_upload(batch_id: str, file: UploadFile = File(...), sha256: str | None = Form(None)):
    try:
        return await batch_service.add_upload(batch_id, file, sha256)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@app.post("/api/batches/{batch_id}/pause")
@app.post("/api/batches/{batch_id}/stop")
async def pause_batch(batch_id: str):
    await batch_service.pause(batch_id)
    return {"status": "paused"}


@app.post("/api/batches/{batch_id}/resume")
async def resume_batch(batch_id: str, budget: int | None = None, free_usage_confirmed: bool = False,
                       acknowledge_quota: bool = False):
    if budget is not None and not free_usage_confirmed:
        raise HTTPException(403, "Reconfirm free usage before raising the request cap.")
    if budget is not None and not 1 <= budget <= 10000:
        raise HTTPException(422, "Enter a request budget from 1 to 10000.")
    try:
        return await batch_service.resume_batch(batch_id, budget, acknowledge_quota=acknowledge_quota)
    except KeyError as e:
        raise HTTPException(404, str(e)) from None
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@app.get("/api/batches/{batch_id}/quota")
async def batch_quota(batch_id: str):
    try:
        status = await batch_service.batch_status(batch_id)
    except KeyError as e:
        raise HTTPException(404, str(e)) from None
    return status["quota"]


@app.get("/api/batches/{batch_id}")
async def batch_status(batch_id: str):
    try:
        return await batch_service.batch_status(batch_id)
    except KeyError as e:
        raise HTTPException(404, str(e)) from None


@app.get("/api/batches")
async def batch_history():
    return {"batches": await batch_service.history()}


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
        path, source, page = await batch_service.source_image(batch_id, document_id)
    except KeyError as e:
        raise HTTPException(404, str(e)) from None
    media = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(path.suffix.lower(), "application/octet-stream")
    from urllib.parse import quote
    return FileResponse(path, media_type=media, headers={"X-Source-Filename": quote(source), "X-Source-Page": str(page or "")})


@app.get("/api/batches/{batch_id}/issues.csv")
async def download_issues(batch_id: str):
    try:
        data = await batch_service.issue_csv(batch_id)
    except KeyError as e:
        raise HTTPException(404, str(e)) from None
    return Response(data, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="historical-document-issues.csv"'})


@app.post("/api/batches/{batch_id}/cancel")
async def cancel_batch(batch_id: str):
    try:
        await batch_service.cancel(batch_id)
    except KeyError as e:
        raise HTTPException(404, str(e)) from None
    return {"status": "cancelled"}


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
            raise HTTPException(409, "The batch is incomplete. Download the Draft Excel or resolve the remaining pages.")
        mark_partial = bool(partial) or incomplete
        filename = "historical-document-" + ("draft-" if mark_partial else "") + "results-unverified.xlsx"
        data = await batch_service.export_workbook(batch_id, include_issues, partial=mark_partial)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except KeyError as e:
        raise HTTPException(404, str(e)) from None
    return StreamingResponse(io.BytesIO(data), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


class ExtractRequest(BaseModel):
    guidelines: str = Field(min_length=1, max_length=12000)
    fields: list[str] = Field(min_length=1, max_length=40)
    model: str | None = None


def _model(candidate: str | None) -> str:
    allowed = {settings.nvidia_primary_model, settings.nvidia_fallback_model, settings.nvidia_alternative_model,
               settings.nvidia_small_model, settings.nvidia_omni_model, settings.nvidia_glm_model, settings.gemini_model,
               settings.gemini_flash_model, settings.groq_vision_model, settings.groq_text_model, settings.groq_fast_text_model}
    if candidate and candidate not in allowed and not any(candidate.startswith(f"{p}:") for p in ("nvidia", "gemini", "groq")):
        raise HTTPException(400, "Model must match a configured provider candidate.")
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
                                 (result["model"], usage.get("prompt_tokens"), usage.get("completion_tokens"), result.get("provider"), result.get("latency_ms")))
                await db.commit()
        return result
    except ProviderError as e:
        code = e.status_code if e.status_code in (400, 401, 402, 403, 404, 422, 429) else (429 if e.quota_exhausted else 503)
        raise HTTPException(code, str(e)) from None


@app.get("/api/health")
async def health():
    status = await _settings_payload()
    return {"status": "ok", "api_key_configured": status["api_key_configured"], "primary_provider": settings.ai_provider,
            "primary_model": provider.primary_model(), "fallback_model": provider.fallback_model(),
            "providers": provider.model_catalog(), "provider_paused": await batch_service.provider_paused()}


@app.post("/api/provider/resume")
async def resume_provider():
    if not any(p["enabled"] and p["credential_configured"] for p in provider.model_catalog() if p["provider"] != "nvidia-parse"):
        raise HTTPException(503, "Enable and configure an approved provider before resuming processing.")
    return await batch_service.resume_provider()


class VisionCheck(BaseModel):
    model: str
    free_synthetic_request_authorized: bool


@app.post("/api/provider/verify-vision")
async def verify_vision(payload: VisionCheck):
    return await _verify(payload, True)


@app.post("/api/provider/verify")
async def verify_candidate(payload: VisionCheck):
    return await _verify(payload, False)


async def _verify(payload, vision_only):
    if not payload.free_synthetic_request_authorized:
        raise HTTPException(403, "Confirm authorization for one free synthetic request.")
    if payload.model.split(":", 1)[0] not in provider.configured_providers():
        raise HTTPException(422, "Select a model from a provider that has a key in .env.")
    try:
        return await probe(batch_service, payload.model, vision_only)
    except ProviderError as exc:
        raise HTTPException(exc.status_code or 503, str(exc)) from None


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
    data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    mime = _mime_and_validate(data, file.content_type or "")
    if mime not in ("image/png", "image/jpeg"):
        raise HTTPException(415, "Nemotron Parse accepts PNG or JPEG page images.")
    return await _call(lambda: provider.parse_image(data, mime))


# ---------------------------------------------------------------------------
# Removed legacy guideline workflow. Kept as thin HTTP 410 markers so old
# clients get a clear message. See REDESIGN_REPORT.md.
# ---------------------------------------------------------------------------
REMOVED_MESSAGE = ("Removed in the guidelines-first redesign. Create a project with guidelines and a "
                   "reference workbook under /api/projects. Guidelines are compiled locally.")


@app.api_route("/api/guidelines", methods=["GET", "POST"])
@app.api_route("/api/guidelines/{rest:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def removed_guidelines(rest: str = ""):
    raise HTTPException(410, REMOVED_MESSAGE)


@app.post("/api/templates/inspect")
async def removed_template_inspect():
    raise HTTPException(410, REMOVED_MESSAGE)


@app.api_route("/api/batches", methods=["POST"])
@app.post("/api/batches/init")
async def removed_legacy_batches():
    raise HTTPException(410, REMOVED_MESSAGE)


@app.post("/api/extract")
@app.post("/api/workbook")
async def removed_legacy_extract():
    raise HTTPException(410, REMOVED_MESSAGE)
