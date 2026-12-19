"""Persistent, disk-backed batch pipeline with restart recovery."""
import asyncio
import time
import math
from collections import OrderedDict
from copy import copy
import csv
import hashlib
import io
import json
import re
import shutil
import sqlite3
import uuid
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite
from PIL import ImageOps, Image, ImageSequence, UnidentifiedImageError
from pydantic import ValidationError

from .config import Settings, configured_providers, provider_priority
from .provider import NVIDIAProvider, ProviderError
from .schemas import ExtractionSpec, UnexpectedField
from .saved_guidelines import snapshot
from .compiler import chunks as section_chunks, split_text
from .projects import PROJECT_SQL, inference_spec, sha, validate_evidence
from .routing import routed, BudgetReached, Router, Standby, AllProvidersUnavailable, migrate
from .guidelines import inspect_xlsx_guideline

def natural_key(name):
    return tuple((1, int(p)) if p.isdigit() else (0, p.casefold()) for p in re.split(r"(\d+)",name)), name


SCHEMA_SQL = PROJECT_SQL + """
CREATE TABLE IF NOT EXISTS guideline_cache (id TEXT PRIMARY KEY, checksum TEXT UNIQUE, spec_json TEXT NOT NULL, source_name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS guideline_sections (checksum TEXT NOT NULL, section_key TEXT NOT NULL, kind TEXT NOT NULL, source_ref TEXT, result_json TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(checksum,section_key));
CREATE TABLE IF NOT EXISTS guideline_splits (checksum TEXT, part TEXT, PRIMARY KEY(checksum,part));
CREATE TABLE IF NOT EXISTS batch_specs (batch_id TEXT PRIMARY KEY, spec_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS routing_wait (batch_id TEXT PRIMARY KEY, until REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS quota_events (id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id TEXT, provider TEXT, model TEXT, kind TEXT, detail_json TEXT, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS quota_events_batch ON quota_events(batch_id, at);
CREATE TABLE IF NOT EXISTS runtime_flags (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS app_settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, spec_id TEXT NOT NULL, template_path TEXT, template_json TEXT, status TEXT NOT NULL, total INTEGER NOT NULL DEFAULT 0, uploaded_bytes INTEGER NOT NULL DEFAULT 0, external_authorized INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, source_name TEXT NOT NULL, storage_path TEXT NOT NULL, checksum TEXT NOT NULL, page INTEGER, position INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0, error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, started_at TEXT, completed_at TEXT, UNIQUE(batch_id, checksum, page));
CREATE TABLE IF NOT EXISTS records (id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id TEXT NOT NULL, document_id TEXT NOT NULL, record_index INTEGER NOT NULL, data_json TEXT NOT NULL, unresolved INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(document_id, record_index));
CREATE INDEX IF NOT EXISTS documents_ready ON documents(status, batch_id, position);
CREATE INDEX IF NOT EXISTS records_ordered ON records(batch_id, document_id, record_index);
CREATE UNIQUE INDEX IF NOT EXISTS documents_checksum_per_batch ON documents(batch_id,checksum);
"""

_PROJECT_CODE = re.compile(r"\b(?=[A-Z0-9_-]{4,40}\b)(?=[A-Z0-9_-]*\d)[A-Z][A-Z0-9]*(?:[_-][A-Z0-9]+){1,4}\b",re.I)
_PROJECT_CUE = re.compile(r"\b(?:project|projet|proyecto|specification|spec|series|série|serie|programme|référentiel|referentiel)\b", re.I)


def _project_codes(text: str, known: set[str] | None=None) -> list[str]:
    if known is not None:
        # Only standalone codes scope instructions. Filenames and compound archive IDs
        # frequently contain project numbers from a different edition as examples.
        return sorted(code for code in known if re.search(r"(?<![\w-])"+re.escape(code)+r"(?![\w-])", text, re.I))
    return sorted({match.upper() for match in _PROJECT_CODE.findall(text)
                   if re.fullmatch(r"[A-Z]{1,6}\d{0,4}[_-][A-Z0-9]{2,8}", match, re.I)})


def _discover_project_specs(sections: list[str], filename: str) -> list[str]:
    discovered = set(_project_codes(Path(filename).stem))
    families = {re.split(r"[_-]", code)[0] for code in discovered}
    for section in sections:
        for line in section.splitlines():
            for code in _project_codes(line):
                prefix = re.split(r"[_-]", code)[0]
                start = line.upper().find(code)
                if prefix in families or _PROJECT_CUE.search(line[max(0,start-38):start+len(code)+24]):
                    discovered.add(code)
    return sorted(discovered)


def suggest_mappings(fields, template):
    """Case-sensitive exact matches win. Only use a normalized match if unique."""
    columns = [(sheet["name"], h) for sheet in template["sheets"] for h in sheet["headers"] if h]
    suggestions = []
    used = set()
    for field in fields:
        name = field["name"]
        target = None
        if field.get("skip_output"):
            suggestions.append({"field":name,"column":None})
            continue
        for key in dict.fromkeys([field.get("output_column"), name]):
            if not key:
                continue
            exact = [(s,h) for s,h in columns if key in (h, f"{s}!{h}")]
            matches = exact or [(s,h) for s,h in columns
                                if key.casefold().replace(" ", "_")==h.casefold().replace(" ", "_")]
            if len(matches)==1:
                sheet, header = matches[0]
                target = f"{sheet}!{header}"
                break
        if target in used:
            target = None
        used.add(target)
        suggestions.append({"field":name,"column":target})
    return suggestions


def _excel_value(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


class GuidelineResponseError(ValueError):
    """A section can be requested again without discarding other valid sections."""


def _parse_guideline_response(result: dict[str, Any], section: str) -> ExtractionSpec:
    reason = str(result.get("finish_reason") or "").lower()
    if reason in ("length", "max_tokens"):
        # Even syntactically complete output may omit rules if generation was cut short.
        raise GuidelineResponseError(f"The model reached its output limit on {section}.")
    if reason and reason != "stop":
        raise ProviderError(f"The provider stopped generation for {section}.")

    content = result.get("text")
    text = content.strip() if isinstance(content, str) else ""
    if text.startswith("<think>"):
        text = text.partition("</think>")[2].strip()
    fenced = re.fullmatch(r"```(?:json)?(.*)```", text, flags=re.IGNORECASE | re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    if not text:
        raise GuidelineResponseError(f"The model returned no answer for {section}.")
    try:
        return ExtractionSpec.model_validate_json(text)
    except ValidationError as exc:
        # Validation errors include input values. Never expose them to the UI or logs.
        error = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        if error["type"] == "json_invalid":
            # Repair only a trailing delimiter outside a quoted string. Never close
            # truncated objects, infer values, or extract fragments from prose.
            repaired = re.sub(r'("(?:[^"\\]|\\.)*")|,(?=\s*[}\]])',
                              lambda m: m.group(1) or "", text)
            if repaired != text:
                try:
                    return ExtractionSpec.model_validate_json(repaired)
                except ValidationError:
                    pass
            raise GuidelineResponseError(f"The model returned invalid JSON for {section}.") from None
        raise GuidelineResponseError(f"The model response for {section} did not match the extraction schema.") from None


class BatchService:
    def __init__(self, settings: Settings, provider: NVIDIAProvider):
        self.settings, self.provider = settings, provider
        self.queue: asyncio.Queue[str | None] = asyncio.Queue()
        self.workers: list[asyncio.Task] = []
        self.closing = False
        self._lock = asyncio.Lock()
        self.provider_ready = asyncio.Event()
        self.router = Router(self)
        self.compiled = OrderedDict()
        self.checkpoints = asyncio.Event()
        self.recovery = None
        self.session_id = uuid.uuid4().hex
        self.upload_semaphore=asyncio.Semaphore(settings.concurrent_uploads)
        self.decode_semaphore=asyncio.Semaphore(settings.max_concurrent_image_decoding)

    def _file_limit(self, ext: str) -> int:
        mb=self.settings.max_pdf_mb if ext==".pdf" else self.settings.max_image_mb
        return mb*1024*1024

    def _disk_reserve_ok(self, path: Path, next_bytes: int=0) -> bool:
        return shutil.disk_usage(path).free >= self.settings.min_free_disk_gb*1024**3+next_bytes

    async def initialize(self):
        self.settings.storage_dir.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.settings.database_path) as db:
            await db.execute("CREATE TABLE IF NOT EXISTS usage (id INTEGER PRIMARY KEY, model TEXT, prompt_tokens INTEGER, completion_tokens INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
            async with db.execute("PRAGMA table_info(usage)") as cur:
                usage_cols={row[1] for row in await cur.fetchall()}
            if "provider" not in usage_cols:
                await db.execute("ALTER TABLE usage ADD COLUMN provider TEXT")
            if "latency_ms" not in usage_cols:
                await db.execute("ALTER TABLE usage ADD COLUMN latency_ms INTEGER")
            await db.executescript(SCHEMA_SQL)
            await migrate(db)
            await db.execute("UPDATE requests SET state='interrupted' WHERE state='started'")
            await db.execute("INSERT OR IGNORE INTO batch_specs SELECT b.id,g.spec_json FROM batches b JOIN guideline_cache g ON g.id=b.spec_id")
            await db.execute("DROP INDEX IF EXISTS documents_checksum_global")
            async with db.execute("PRAGMA table_info(batches)") as cur:
                cols = {r[1] for r in await cur.fetchall()}
            if "uploaded_bytes" not in cols:
                await db.execute("ALTER TABLE batches ADD COLUMN uploaded_bytes INTEGER NOT NULL DEFAULT 0")
            if "external_authorized" not in cols:
                await db.execute("ALTER TABLE batches ADD COLUMN external_authorized INTEGER NOT NULL DEFAULT 0")
            if "quota_policy" not in cols:
                await db.execute("ALTER TABLE batches ADD COLUMN quota_policy TEXT")
            if "paused_reason" not in cols:
                await db.execute("ALTER TABLE batches ADD COLUMN paused_reason TEXT")
            async with db.execute("PRAGMA table_info(documents)") as cur:
                document_cols={r[1] for r in await cur.fetchall()}
            if "started_at" not in document_cols:
                await db.execute("ALTER TABLE documents ADD COLUMN started_at TEXT")
            if "completed_at" not in document_cols:
                await db.execute("ALTER TABLE documents ADD COLUMN completed_at TEXT")
            async with db.execute("SELECT name,value FROM app_settings") as cur:
                saved_settings={row[0]:row[1] for row in await cur.fetchall()}
            # Resolve older selector sentinels before they become provider model IDs.
            if saved_settings.get("primary_model") == "auto":
                saved_settings["primary_model"] = self.settings.nvidia_primary_model
                await db.execute("UPDATE app_settings SET value=? WHERE name='primary_model'",(self.settings.nvidia_primary_model,))
            if "primary_provider" in saved_settings and "ai_provider" not in saved_settings:
                saved_settings["ai_provider"]=saved_settings["primary_provider"]
            selected=saved_settings.get("ai_primary_model","")
            if selected.endswith(":auto"):
                selected_provider=selected.split(":",1)[0]
                defaults={"nvidia":self.settings.nvidia_primary_model,"gemini":self.settings.gemini_model,"groq":self.settings.groq_vision_model}
                if selected_provider in defaults:
                    saved_settings["ai_primary_model"]=f"{selected_provider}:{defaults[selected_provider]}"
                    await db.execute("UPDATE app_settings SET value=? WHERE name='ai_primary_model'",(saved_settings["ai_primary_model"],))
            async with db.execute("SELECT value FROM runtime_flags WHERE name='provider_paused'") as cur:
                paused = await cur.fetchone()
            for name in ("primary_model","fallback_model","ai_fallback_model","ai_primary_model","ai_provider","max_concurrency","requests_per_minute","enable_fallback_model","processing_mode"):
                if name not in saved_settings: continue
                value=saved_settings[name]
                if name in ("max_concurrency","requests_per_minute"): value=int(value)
                elif name=="enable_fallback_model": value=value=="true"
                if name=="primary_model": self.settings.nvidia_primary_model=value
                elif name=="fallback_model": self.settings.nvidia_fallback_model=value
                elif name=="ai_primary_model": self.settings.ai_primary_model=value
                elif name=="ai_fallback_model": self.settings.ai_fallback_model=value
                elif name=="ai_provider": self.settings.ai_provider=value
                elif name=="max_concurrency": self.settings.max_concurrency=value
                elif name=="requests_per_minute": self.settings.requests_per_minute=value
                elif name=="enable_fallback_model": self.settings.enable_fallback_model=value
            await self.router.restore(db)
            if hasattr(self.provider,"router"):
                self.provider.router = self.router
            if await db.execute_fetchall("SELECT 1 FROM routing_wait LIMIT 1"):
                self.checkpoints.set()
            if hasattr(self.provider,"update_concurrency"):
                self.provider.update_concurrency(self.settings.max_concurrency)
            elif hasattr(self.provider,"_semaphore"):
                self.provider._semaphore=asyncio.Semaphore(max(1,self.settings.max_concurrency))

            await db.commit()
            await db.execute("UPDATE documents SET status='cancelled' WHERE status IN ('processing','queued') AND batch_id IN (SELECT id FROM batches WHERE status='cancelled')")
            await db.execute("DELETE FROM routing_wait")
            await db.execute("UPDATE batches SET status='paused',paused_reason=?,updated_at=CURRENT_TIMESTAMP WHERE status IN ('queued','processing','waiting')",
                             ("Application restarted. Open this batch from Batch history and press Resume to continue.",))
            await db.execute("UPDATE documents SET status='queued',error=NULL WHERE status='processing' AND batch_id IN (SELECT id FROM batches WHERE status!='cancelled')")
            await db.commit()
            self.checkpoints.clear()
        self.closing = False
        if paused and paused[0] == "1":
            self.provider_ready.clear()
        else:
            self.provider_ready.set()
        self.workers = [asyncio.create_task(self._worker()) for _ in range(max(1, self.settings.worker_concurrency))]
        self.recovery = asyncio.create_task(self._recover())

    async def close(self):
        self.closing = True
        if self.recovery:
            self.recovery.cancel()
            await asyncio.gather(self.recovery, return_exceptions=True)
        for task in self.workers:
            task.cancel()
        if self.workers:
            await asyncio.gather(*self.workers, return_exceptions=True)
        async with self._db() as db:
            await db.execute("UPDATE documents SET status='cancelled' WHERE status='processing' AND batch_id IN (SELECT id FROM batches WHERE status='cancelled')")
            await db.execute("UPDATE documents SET status='queued' WHERE status='processing'")
            await db.commit()

    @asynccontextmanager
    async def _db(self):
        db = await aiosqlite.connect(self.settings.database_path)
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA busy_timeout=10000")
        try:
            yield db
        finally:
            await db.close()

    async def _record_usage(self, result: dict[str,Any]) -> None:
        usage=result.get("usage") or {}
        if not usage:
            return
        async with self._db() as db:
            await db.execute("INSERT INTO usage(model,prompt_tokens,completion_tokens,provider,latency_ms) VALUES(?,?,?,?,?)",
                (result.get("model"),usage.get("prompt_tokens"),usage.get("completion_tokens"),result.get("provider"),result.get("latency_ms")))
            await db.commit()

    async def _interpret_section(self, model: str, text: str, images: list[tuple[bytes, str]] | None,
                                 section: str) -> ExtractionSpec:
        raise ValueError("Cloud guideline interpretation was removed. Projects compile guidelines locally.")
        result = await self.provider.interpret_guidelines(model, text, images)
        await self._record_usage(result)
        try:
            return _parse_guideline_response(result, section)
        except GuidelineResponseError:
            if self.settings.max_retries <= 0:
                raise
        # Retry only the original input once. Never send back a malformed model reply.
        try:
            result = await self.provider.interpret_guidelines(model, text, images, compact=True)
            await self._record_usage(result)
            return _parse_guideline_response(result, section)
        except (GuidelineResponseError, ProviderError) as exc:
            exc.attempts = getattr(exc, "attempts", 1) + 1
            raise

    async def interpret_guidelines(self, raw: bytes, filename: str) -> tuple[str, dict[str, Any], bool]:
        raise ValueError("Cloud guideline interpretation was removed. Projects compile guidelines locally.")
        checksum = hashlib.sha256(raw).hexdigest()
        async with self._db() as db:
            async with db.execute("SELECT id,spec_json FROM guideline_cache WHERE checksum=?", (checksum,)) as cur:
                cached = await cur.fetchone()
        if cached:
            return cached[0], json.loads(cached[1]), True
        suffix = Path(filename).suffix.lower()
        text = ""
        images: list[tuple[bytes, str]] = []
        try:
            if suffix in (".txt", ".md"):
                text = raw.decode("utf-8-sig")
            elif suffix == ".json":
                obj = json.loads(raw.decode("utf-8-sig"))
                text = json.dumps(obj, ensure_ascii=False, indent=2)
            elif suffix == ".docx":
                from docx import Document
                doc = Document(io.BytesIO(raw))
                text = "\n".join([*(p.text for p in doc.paragraphs), *(
                    " | ".join(str(c.text) for c in row.cells) for table in doc.tables for row in table.rows)])
            elif suffix == ".xlsx":
                from openpyxl import load_workbook
                wb = load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
                parts = []
                for ws in wb.worksheets:
                    parts.append(f"Worksheet: {ws.title}")
                    parts.extend(" | ".join(str(c.value or "") for c in row) for row in ws.iter_rows())
                text = "\n".join(parts)
            elif suffix == ".pdf":
                import fitz
                with fitz.open(stream=raw, filetype="pdf") as pdf:
                    page_text = []
                    for page in pdf:
                        page_text.append(page.get_text())
                        if len(page_text) <= 5 and len(page_text[-1].strip()) < 20:
                            pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                            images.append((pix.tobytes("png"), "image/png"))
                    text = "\n".join(page_text)
            else:
                raise ValueError("Guideline file must be PDF, DOCX, TXT, JSON, or XLSX.")
        except Exception as exc:
            if isinstance(exc, ValueError):
                raise
            raise ValueError("Could not read the guideline file.") from None
        if not text.strip() and not images:
            raise ValueError("No guideline text or readable scanned pages were found.")
        selected_model=self.provider.primary_model() if hasattr(self.provider,"primary_model") else self.settings.nvidia_primary_model
        spec = await self._interpret_section(selected_model, text[:100000], images, "the guideline")
        if not spec.fields:
            raise ValueError("The guideline did not define any extraction fields.")
        spec_json = spec.model_dump(mode="json", exclude_none=True)
        spec_json["json_schema"] = spec.json_schema()
        spec_id = str(uuid.uuid4())
        async with self._db() as db:
            await db.execute("INSERT OR IGNORE INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)",
                             (spec_id, checksum, json.dumps(spec_json, ensure_ascii=False), Path(filename).name))
            async with db.execute("SELECT id,spec_json FROM guideline_cache WHERE checksum=?", (checksum,)) as cur:
                cached = await cur.fetchone()
            await db.commit()
        return cached[0], json.loads(cached[1]), False

    async def interpret_guidelines_path(self, path: Path, filename: str, progress=None, project_selector=None) -> tuple[str, dict[str, Any], bool]:
        raise ValueError("Cloud guideline interpretation was removed. Projects compile guidelines locally.")
        digest=hashlib.sha256()
        with path.open("rb") as source:
            while chunk:=source.read(1024*1024): digest.update(chunk)
        selected_project = None
        model = self.provider.primary_model() if hasattr(self.provider,"primary_model") else self.settings.nvidia_primary_model
        text_model = self.provider.primary_text_model() if hasattr(self.provider,"primary_text_model") else model
        references={}
        original_dir=self.settings.storage_dir/"guidelines"/"originals"
        original_dir.mkdir(parents=True,exist_ok=True)
        original=original_dir/f"{digest.hexdigest()}-{Path(filename).name}"
        if not original.exists():
            if not self._disk_reserve_ok(original_dir,path.stat().st_size):
                raise ValueError("Not enough free disk space to preserve the original guideline and configured reserve.")
            shutil.copyfile(path,original)
        suffix=Path(filename).suffix.lower(); images=[]; sections=[]; formatting=[]; warnings=[]; metadata={}
        work=self.settings.storage_dir/"tmp_uploads"/f"guideline-{uuid.uuid4().hex}"
        work.mkdir(parents=True,exist_ok=True)
        try:
            async with self._db() as db:
                await db.execute("CREATE TABLE IF NOT EXISTS guideline_sections (checksum TEXT NOT NULL, section_key TEXT NOT NULL, kind TEXT NOT NULL, source_ref TEXT, result_json TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(checksum,section_key))")
                await db.commit()
            if progress: await progress("inspecting",10,"Inspecting workbook package and safety bounds.")
            if suffix==".xlsx":
                loop=asyncio.get_running_loop()
                def report_from_thread(stage,percent,detail):
                    if progress: asyncio.run_coroutine_threadsafe(progress(stage,percent,detail),loop).result()
                inspection=await asyncio.to_thread(inspect_xlsx_guideline,path,work,self.settings,report_from_thread)
                sections=inspection.sections; formatting=inspection.formatting_notes; warnings=inspection.warnings
                images=inspection.visual_examples
                coverage={"worksheets_discovered":len(inspection.sheet_names),"worksheets_interpreted":0,
                          "worksheets_with_text":inspection.sheets_with_text or [],
                          "unique_images_discovered":len(inspection.visual_examples)+len({item["media"] for item in (inspection.images_excluded or [])}),
                          "unique_media_paths_discovered":inspection.unique_media_discovered,"images_analyzed":0,
                          "image_placements":inspection.visual_placements,"images_reused":inspection.images_reused,
                          "images_excluded":inspection.images_excluded or [],"unresolved_visuals":inspection.unresolved_visuals or [],
                          "conflicts":[]}
                metadata={"worksheets":inspection.sheet_names,"rows_read":inspection.rows_read,
                          "nonempty_cells":inspection.nonempty_cells,"raw_cell_text_characters":inspection.raw_cell_text_characters,
                          "text_characters":inspection.text_characters,"visual_examples":len(images),"coverage":coverage,
                          "formatting_notes":formatting,"inspection_warnings":warnings,
                          "interpretation_version":self.settings.guideline_interpretation_version}
                project_ids=_discover_project_specs(sections,filename)
                selected_project=None
                unresolved_project_sections=[]
                excluded_project_sections=0
                if len(project_ids)>1:
                    if project_selector is None: raise ValueError("Multiple project specifications were discovered; select one before interpretation.")
                    selected_project=await project_selector(project_ids)
                    if selected_project not in project_ids: raise ValueError("The selected project specification is not present in this guideline.")
                    # The legacy row filter cannot separate parallel project tables. Do not
                    # send mixed rows or repeat the old all-fields consolidation for them.
                    if any(sum(bool(re.search(r"(?<![A-Za-z0-9])"+re.escape(code)+r"(?![A-Za-z0-9])",line,re.I))
                               for code in project_ids)>1 for section in sections for line in section.splitlines()):
                        raise ValueError("Side-by-side projects require a reference Excel. Open Projects to compile the saved sections locally.")
                    last_project_by_sheet={};filtered_sections=[]
                    for section in sections:
                        kept=[]
                        for line in section.splitlines():
                            found=_project_codes(line,set(project_ids))
                            sheet_match=re.match(r"Worksheet: (.*?); row \d+:",line)
                            sheet=sheet_match.group(1) if sheet_match else ""
                            if len(found)>1:
                                unresolved_project_sections.append(f"Conflicting project references at {sheet_match.group(0) if sheet_match else 'an unscoped row'}");excluded_project_sections+=1;continue
                            if found and sheet and _PROJECT_CUE.search(line): last_project_by_sheet[sheet]=found[0]
                            owner=found[0] if found else last_project_by_sheet.get(sheet)
                            if found and not _PROJECT_CUE.search(line):
                                unresolved_project_sections.append(f"Check standalone project reference on {sheet or 'an unscoped row'}.")
                            if owner is None or owner==selected_project: kept.append(line)
                            else: excluded_project_sections+=1
                        if kept: filtered_sections.append("\n".join(kept))
                    sections=filtered_sections
                    filtered_images=[]
                    for visual in images:
                        kept=[]
                        for placement in visual.placements or []:
                            refs=_project_codes(placement.get("context", ""),set(project_ids))
                            if len(refs)>1:
                                unresolved_project_sections.append(f"Visual on {placement['sheet']} row {placement['row']}: conflicting project references.")
                            elif not refs or refs[0]==selected_project: kept.append(placement)
                        if kept:
                            visual.placements=kept;visual.sheet=kept[0]["sheet"];visual.row=kept[0]["row"];visual.context=kept[0]["context"]
                            filtered_images.append(visual)
                        else:
                            coverage["images_excluded"].append({"media":visual.filename,"reason":f"Belongs to a different project than {selected_project}"})
                    images=filtered_images
                elif project_ids: selected_project=project_ids[0]
                if project_ids:
                    metadata["project_specifications"]=project_ids
                    metadata["selected_project_specification"]=selected_project
                    metadata["excluded_project_sections"]=excluded_project_sections
                    coverage["unresolved_project_sections"]=unresolved_project_sections
                exclusion_lists=inspection.exclusion_lists or []
                full_text="\n".join(sections).casefold()
                strip_zeros=bool(re.search(r"(?:strip|remove|ignore|drop|normaliz\w*)\s+(?:any\s+)?leading\s+zeros?|leading\s+zeros?\s+(?:are\s+)?(?:ignored|removed|stripped)",full_text))
                preserve_zeros=bool(re.search(r"(?:preserve|retain|keep|pad|left.?pad)\s+(?:any\s+)?leading\s+zeros?|leading\s+zeros?\s+(?:must\s+be\s+)?(?:preserved|retained|kept)",full_text))
                zero_policy="strip" if strip_zeros else "preserve" if preserve_zeros else "exact"
                for exclusion in exclusion_lists: exclusion["leading_zero_policy"]=zero_policy
                metadata["exclusion_lists"]=exclusion_lists
                if formatting:
                    sections.append("Workbook tables, display formats, conditional formatting and style notes:\n"+"\n".join(formatting))
            elif suffix in (".txt",".md"):
                with path.open("r",encoding="utf-8-sig") as source: sections=[source.read(self.settings.max_guideline_text_chars+1)]
            elif suffix==".json":
                with path.open("r",encoding="utf-8-sig") as source: sections=[json.dumps(json.load(source),ensure_ascii=False,indent=2)]
            elif suffix==".docx":
                from docx import Document
                doc=await asyncio.to_thread(Document,str(path))
                sections=["\n".join([*(p.text for p in doc.paragraphs),*(" | ".join(c.text for c in row.cells) for table in doc.tables for row in table.rows)])]
            elif suffix==".pdf":
                import fitz
                def read_pdf():
                    with fitz.open(path) as pdf:
                        if pdf.page_count>500: raise ValueError("Guideline PDF exceeds the 500-page safety limit.")
                        return [page.get_text() for page in pdf]
                sections=await asyncio.to_thread(read_pdf)
            else: raise ValueError("Guideline must be PDF, DOCX, TXT, MD, JSON, or XLSX.")
            identity = ["sections-v3", self.settings.guideline_interpretation_version, digest.hexdigest(),
                        suffix, selected_project, text_model, model, self.settings.max_completion_tokens,
                        self.settings.gemini_max_tokens if model.startswith("gemini:") else None,
                        self.settings.groq_max_tokens if model.startswith("groq:") else None]
            checksum=hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            async with self._db() as db:
                async with db.execute("SELECT id,spec_json FROM guideline_cache WHERE checksum=?",(checksum,)) as cur:
                    cached=await cur.fetchone()
            if cached:
                if progress: await progress("ready",100,"Loaded compatible guideline interpretation.")
                return cached[0],json.loads(cached[1]),True
            metadata.update(source_sha256=digest.hexdigest(), text_model=text_model, vision_model=model)
            if suffix==".xlsx":
                # Local list entries carry no instruction. Keep their summary and any neighbouring cells.
                placeholder = re.compile(r"Worksheet: .*?; row \d+: [A-Z]+\d+=\[stored locally as an exclusion-list value\]")
                sections=["\n".join(line for line in section.splitlines() if not placeholder.fullmatch(line.strip()))
                          for section in sections]
            sections=[section for section in sections if section.strip()]
            total=sum(len(part) for part in sections)
            if total>self.settings.max_guideline_text_chars:
                raise ValueError("Guideline text exceeds the configured character limit; split the guideline. No content was discarded.")
            if not total and not images: raise ValueError("No readable text or visual examples were found in the guideline.")
            if progress: await progress("extracting",70,"Local text, tables, formatting and visual placements were extracted; source workbook stays local.")
            # Bound each API call while retaining every section, including long individual rows.
            chunks=list(section_chunks(sections))

            partial_specs=[]
            completed_text=completed_visuals=0
            splits=set()
            async with self._db() as db:
                await db.execute("CREATE TABLE IF NOT EXISTS guideline_splits (checksum TEXT, part TEXT, PRIMARY KEY(checksum,part))")
                splits.update(row[0] for row in await db.execute_fetchall("SELECT part FROM guideline_splits WHERE checksum=?", (checksum,)))
            def track_failure(exc, kind, ref, model_id):
                exc.section = f"{kind} section {ref}"
                exc.model = model_id
                exc.attempts = getattr(exc, "attempts", 1)
                return exc
            async def interpret_cached(section_key,kind,source_ref,text,image_data=None,model_override=None):
                async with self._db() as db:
                    async with db.execute("SELECT result_json FROM guideline_sections WHERE checksum=? AND section_key=?",(checksum,section_key)) as cur: row=await cur.fetchone()
                if row: return ExtractionSpec.model_validate_json(row[0]),True
                try:
                    spec=await self._interpret_section(model_override or model, text, image_data, f"{kind} section {source_ref}")
                except (GuidelineResponseError, ProviderError) as exc:
                    track_failure(exc, kind, source_ref, model_override or model)
                    raise
                payload=spec.model_dump_json(exclude_none=True)
                async with self._db() as db:
                    await db.execute("INSERT OR IGNORE INTO guideline_sections(checksum,section_key,kind,source_ref,result_json) VALUES(?,?,?,?,?)",(checksum,section_key,kind,source_ref,payload));await db.commit()
                return spec,False
            async def text_parts(text, ref, depth=0):
                key=hashlib.sha256(("text:"+text).encode()).hexdigest()
                rows=re.findall(r"Worksheet: (.*?); row (\d+):", text)
                if key not in splits:
                    try:
                        spec, cached=await interpret_cached(key,"text",ref,text,model_override=text_model)
                        references[ref]={"key":key, "rows":list(dict.fromkeys(f"{s}!{n}" for s,n in rows)),
                                         "fields":[f.name for f in spec.fields]}
                        return [spec], cached
                    except (GuidelineResponseError,ProviderError) as exc:
                        size_error=isinstance(exc,GuidelineResponseError) or exc.status_code==413
                        if not size_error or depth>=2 or len(text)<800 or self.settings.max_retries<=0:
                            raise
                        # Checkpoint the decision as well as the halves for quota recovery.
                        async with self._db() as db:
                            await db.execute("INSERT OR IGNORE INTO guideline_splits VALUES(?,?)",(checksum,key))
                            await db.commit()
                        splits.add(key)
                left, right = split_text(text)
                if progress:
                    await progress("extracting",70+int(12*completed_text/len(chunks)),
                                   f"Retrying text section {ref} in smaller parts. {completed_text} sections complete.")
                a, ac=await text_parts(left,ref+".1",depth+1)
                b, bc=await text_parts(right,ref+".2",depth+1)
                return a+b, ac and bc

            interpreted_sheets=set()
            for index,text in enumerate(chunks):
                if progress:
                    await progress("extracting", 70 + int(12*index/len(chunks)),
                                   f"Interpreting text section {index+1} of {len(chunks)} with {text_model}.")
                parts,was_cached=await text_parts(text,str(index+1))
                partial_specs.extend(parts)
                completed_text+=1
                if "coverage" in metadata:
                    interpreted_sheets.update(sheet for sheet in metadata["coverage"]["worksheets_with_text"] if f"Worksheet: {sheet};" in text)
                    metadata["coverage"]["worksheets_interpreted"]=len(interpreted_sheets)
                if progress: await progress("extracting",70+int(12*completed_text/max(1,len(chunks))),f"Text sections completed: {completed_text}/{len(chunks)}; {('reused cached' if was_cached else 'saved')} section result.")
            if images and progress: await progress("visual_interpretation",82,f"Analyzing {len(images)} unique embedded image(s) across {inspection.visual_placements} placements using one configured vision model.")
            vision_sem=asyncio.Semaphore(self.settings.guideline_vision_concurrency)
            visual_queue=list(reversed(list(enumerate(images))))
            visual_specs=[None]*len(images);visual_failures=[]
            async def visual_worker(queue):
                nonlocal completed_visuals
                while True:
                    if visual_failures:return
                    try: visual=queue.pop()
                    except IndexError: return
                    visual_index,visual=visual
                    placements=visual.placements or [{"sheet":visual.sheet,"row":visual.row,"context":visual.context}]
                    context="\n".join(f"Worksheet {p['sheet']}, row {p['row']}: {p['context']}" for p in placements)
                    key=hashlib.sha256(("visual:"+visual.checksum+":"+context).encode("utf-8")).hexdigest()
                    try:
                        async with vision_sem:
                            raw=await asyncio.to_thread(visual.path.read_bytes)
                            spec,was_cached=await interpret_cached(key,"visual",str(visual_index+1),context,[(raw,visual.mime)])
                        visual_specs[visual_index]=spec
                        references["visual "+str(visual_index+1)]={"key":key,
                            "rows":[f"{p['sheet']}!{p['row']}" for p in placements],"fields":[f.name for f in spec.fields]}
                    except Exception as exc:
                        visual_failures.append(exc);return
                    completed_visuals+=1
                    if "coverage" in metadata: metadata["coverage"]["images_analyzed"]=completed_visuals
                    if progress: await progress("visual_interpretation",82+int(12*completed_visuals/max(1,len(images))),f"Unique images analyzed: {completed_visuals}/{len(images)}; {inspection.images_reused} placements reused.")
            if images:
                await asyncio.gather(*(visual_worker(visual_queue) for _ in range(min(self.settings.guideline_vision_concurrency,len(images)))) )
            if visual_failures: raise visual_failures[0]
            partial_specs.extend(spec for spec in visual_specs if spec is not None)
            if progress: await progress("consolidating",96,"Consolidating interpreted sections and checking for conflicts.")
            fields={}; rules=[]; conflicts=[]; multiple=False; nested=False; missing=None; languages=[]
            variants={}
            for spec in partial_specs:
                multiple=multiple or spec.multiple_records_per_image; nested=nested or spec.nested_and_repeating
                if spec.missing_value is not None and missing is not None and spec.missing_value!=missing: conflicts.append("Conflicting missing-value rules were found across guideline sections.")
                elif spec.missing_value is not None: missing=spec.missing_value
                if spec.language_policy and spec.language_policy not in languages: languages.append(spec.language_policy)
                for field in spec.fields:
                    key=field.name
                    if key in fields and fields[key].model_dump(exclude_none=True)!=field.model_dump(exclude_none=True):
                        conflicts.append(f"Field '{field.name}' has differing definitions in separate sections.")
                        old=fields[key]
                        versions=variants.setdefault(key,[old.model_dump(exclude_none=True)])
                        candidate=field.model_dump(exclude_none=True)
                        if candidate not in versions:
                            versions.append(candidate)
                        if field.description and field.description not in (old.description or ""):
                            old.description=(old.description+"; "+field.description) if old.description else field.description
                        old.required=old.required or field.required
                    else: fields[key]=field
                rules.extend(rule for rule in spec.rules if rule not in rules)
            if not fields: raise ValueError("The guideline did not define any extraction fields.")
            if len(fields)>100:
                raise ValueError("This guideline contains multiple field sets. Use Projects with the reference Excel to consolidate the saved sections locally.")
            merged=ExtractionSpec(fields=list(fields.values()),rules=rules,multiple_records_per_image=multiple,
                                  nested_and_repeating=nested,missing_value=missing)
            if languages:
                merged.language_policy="; ".join(languages)
            spec_json=merged.model_dump(mode="json",exclude_none=True)
            if variants: spec_json["field_variants"]=variants
            if conflicts:
                spec_json["missing_value_variants"]=[spec.missing_value for spec in partial_specs if spec.missing_value is not None]
            coverage=metadata.setdefault("coverage",{})
            coverage.update(text_sections_completed=completed_text, adaptive_splits=len(splits),
                            source_sections=references, conflicts=list(dict.fromkeys(conflicts)))
            excluded_unique=len({item.get("media") for item in coverage.get("images_excluded",[])})
            coverage["complete"]=not warnings and not conflicts and not coverage.get("unresolved_visuals") and not coverage.get("unresolved_project_sections") and coverage.get("images_analyzed",0)+excluded_unique>=coverage.get("unique_images_discovered",0)
            spec_json.update(metadata); spec_json["ambiguities"]=list(dict.fromkeys(conflicts)); spec_json["json_schema"]=merged.json_schema()
            spec_id=str(uuid.uuid4())
            async with self._db() as db:
                await db.execute("INSERT OR IGNORE INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)",(spec_id,checksum,json.dumps(spec_json,ensure_ascii=False),Path(filename).name))
                async with db.execute("SELECT id,spec_json FROM guideline_cache WHERE checksum=?",(checksum,)) as cur: cached=await cur.fetchone()
                await db.commit()
            if progress: await progress("ready",100,"Guideline is ready for inline schema review.")
            return cached[0],json.loads(cached[1]),False
        except (GuidelineResponseError,ProviderError) as exc:
            exc.completed_sections=len(references)
            raise
        finally:
            shutil.rmtree(work,ignore_errors=True)

    def _read_template(self, raw: bytes, name: str):
        from openpyxl import load_workbook
        if Path(name).suffix.lower() != ".xlsx":
            raise ValueError("Template must be an XLSX workbook.")
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                total_uncompressed = sum(item.file_size for item in archive.infolist())
                if total_uncompressed > 250 * 1024 * 1024 or any(item.file_size > 0 and item.file_size / max(item.compress_size, 1) > 200 for item in archive.infolist()):
                    raise ValueError("Template has an unsafe compressed size profile.")
        except zipfile.BadZipFile:
            raise ValueError("Template is not a valid XLSX package.") from None
        try:
            wb = load_workbook(io.BytesIO(raw), read_only=False, data_only=False)
        except Exception:
            raise ValueError("Could not read the XLSX template.") from None
        self._sanitize_template(wb)
        return wb

    async def template_info(self, raw: bytes, name: str) -> dict[str, Any]:
        wb = await asyncio.to_thread(self._read_template,raw,name)
        result = {"sheets": []}
        for ws in wb.worksheets:
            header_row = next((i for i, row in enumerate(ws.iter_rows(min_row=1, max_row=min(ws.max_row, 30)), 1)
                               if any(c.value is not None for c in row)), 1)
            headers = [str(c.value) if c.value is not None else "" for c in ws[header_row]]
            result["sheets"].append({"name": ws.title, "header_row": header_row, "headers": headers,
                                     "freeze_panes": str(ws.freeze_panes) if ws.freeze_panes else None})
        return result

    @staticmethod
    def _sanitize_template(wb):
        if getattr(wb, "_external_links", []):
            raise ValueError("Templates with external workbook links are not supported.")
        for ws in wb.worksheets:
            if ws.max_row*ws.max_column > 2_000_000:
                raise ValueError("Reference sheet is too large to process safely. Reduce its used range.")
            for cell in ws._cells.values():
                if cell.data_type == "f":
                    raise ValueError("Templates containing formulas are not accepted for security.")
                if cell.hyperlink:
                    cell.hyperlink = None

    async def _batch_spec(self, spec_id, template, mappings, expected_revision, reviewed):
        async with self._db() as db:
            async with db.execute("SELECT spec_json FROM guideline_cache WHERE id=?", (spec_id,)) as cur:
                row = await cur.fetchone()
        if not row:
            raise ValueError("Unknown or expired guideline specification.")
        return snapshot(row[0], template, mappings, expected_revision, reviewed)

    async def create_batch(self, spec_id: str, files, template=None, external_authorized: bool = False,
                           *, mappings=None, expected_revision=None, reviewed=False, template_sha256=None) -> dict[str, Any]:
        raise ValueError("Legacy guideline batches were removed. Use a project batch.")
        if not external_authorized:
            raise ValueError("Confirm that documents are public or synthetic and permitted for the selected provider before processing.")
        batch_id = str(uuid.uuid4())
        batch_dir = self.settings.storage_dir / "batches" / batch_id
        template_path, template_json = None, None
        if template:
            name = Path(template.filename or "template.xlsx").name
            raw = await template.read(self.settings.max_template_mb*1024*1024+1)
            if len(raw)>self.settings.max_template_mb*1024*1024: raise ValueError(f"Template exceeds {self.settings.max_template_mb} MB.")
            template_json = await self.template_info(raw, name)
        if template_sha256 and (not template or hashlib.sha256(raw).hexdigest()!=template_sha256):
            raise ValueError("This workbook changed. Inspect it and confirm the mappings again.")
        spec = await self._batch_spec(spec_id, template_json, mappings, expected_revision, reviewed)
        batch_dir.mkdir(parents=True, exist_ok=True)
        if template:
            template_path = batch_dir / "template.xlsx"
            template_path.write_bytes(raw)
        aggregate_limit = self.settings.max_batch_mb * 1024 * 1024
        aggregate, position, accepted = 0, 0, []
        duplicate_names = []
        hashes = set()
        if len(files) > self.settings.max_batch_files:
            raise ValueError(f"Batch exceeds the {self.settings.max_batch_files} file limit.")
        for upload in files:
            safe_name = Path(upload.filename or "document").name
            ext = Path(safe_name).suffix.lower()
            if ext not in (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".pdf"):
                raise ValueError(f"Unsupported input type: {safe_name}")
            dest = batch_dir / f"source-{uuid.uuid4().hex}{ext}"
            digest = hashlib.sha256()
            size = 0
            with dest.open("wb") as out:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk); aggregate += len(chunk)
                    if size>self._file_limit(ext):
                        out.close();dest.unlink(missing_ok=True)
                        raise ValueError(f"{safe_name} exceeds its {self._file_limit(ext)//(1024*1024)} MB individual limit.")
                    if aggregate > aggregate_limit:
                        out.close(); dest.unlink(missing_ok=True)
                        raise ValueError(f"Batch exceeds configured aggregate limit ({self.settings.max_batch_mb} MB).")
                    if not self._disk_reserve_ok(batch_dir,len(chunk)):
                        out.close();dest.unlink(missing_ok=True);raise ValueError("Upload stopped to preserve the configured free-disk reserve.")
                    digest.update(chunk); out.write(chunk)
            checksum = digest.hexdigest()
            if checksum in hashes:
                dest.unlink(missing_ok=True); duplicate_names.append(safe_name); continue
            hashes.add(checksum)
            if shutil.disk_usage(batch_dir).free < max(100 * 1024 * 1024, size):
                dest.unlink(missing_ok=True)
                raise ValueError("Not enough free disk space for this upload.")
            for page_no, page_path in await asyncio.to_thread(self._expand_source, dest, ext, batch_dir):
                if position >= self.settings.max_batch_files:
                    raise ValueError(f"Batch exceeds the {self.settings.max_batch_files} page/image limit.")
                position += 1
                accepted.append((str(uuid.uuid4()), safe_name, str(page_path), checksum if page_no is None else f"{checksum}:{page_no}", page_no, position))
        if not accepted:
            raise ValueError("No new supported documents were uploaded.")
        template_dump = json.dumps(template_json, ensure_ascii=False) if template_json else None
        async with self._db() as db:
            await db.execute("INSERT INTO batches(id,spec_id,template_path,template_json,status,total,uploaded_bytes,external_authorized) VALUES(?,?,?,?,?,?,?,1)",
                             (batch_id, spec_id, str(template_path) if template_path else None, template_dump, "queued", len(accepted), aggregate))
            await db.execute("INSERT INTO batch_specs(batch_id,spec_json) VALUES(?,?)",
                             (batch_id, json.dumps(spec,ensure_ascii=False)))
            await db.executemany("INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,page,position,status) VALUES(?,?,?,?,?,?,?,'queued')",
                                 [(i, batch_id, n, p, h, page, pos) for i,n,p,h,page,pos in accepted])
            await db.commit()
        async with self._lock:
            for item in accepted:
                self.queue.put_nowait(item[0])
        suggestions = suggest_mappings(spec["fields"],template_json) if template_json else []
        return {"batch_id": batch_id, "documents": len(accepted), "duplicates_skipped": duplicate_names,
                "template": template_json, "suggested_mappings": suggestions, "status": "queued"}

    async def initialize_batch(self, spec_id: str, template=None, external_authorized: bool = False,
                               *, mappings=None, expected_revision=None, reviewed=False, template_sha256=None) -> dict[str, Any]:
        raise ValueError("Legacy guideline batches were removed. Use a project batch.")
        if not external_authorized:
            raise ValueError("Confirm that documents are public or synthetic and permitted for the selected provider before processing.")
        batch_id = str(uuid.uuid4())
        folder = self.settings.storage_dir / "batches" / batch_id
        template_path = template_info = None
        if template:
            name = Path(template.filename or "template.xlsx").name
            raw = await template.read(self.settings.max_template_mb * 1024 * 1024 + 1)
            if len(raw) > self.settings.max_template_mb * 1024 * 1024:
                raise ValueError(f"Template exceeds {self.settings.max_template_mb} MB.")
            template_info = await self.template_info(raw, name)
        if template_sha256 and (not template or hashlib.sha256(raw).hexdigest()!=template_sha256):
            raise ValueError("This workbook changed. Inspect it and confirm the mappings again.")
        spec = await self._batch_spec(spec_id, template_info, mappings, expected_revision, reviewed)
        folder.mkdir(parents=True, exist_ok=True)
        if template:
            template_path = folder / "template.xlsx"
            template_path.write_bytes(raw)
        async with self._db() as db:
            await db.execute("INSERT INTO batches(id,spec_id,template_path,template_json,status,total,external_authorized) VALUES(?,?,?,?,?,0,1)",
                             (batch_id, spec_id, str(template_path) if template_path else None,
                              json.dumps(template_info, ensure_ascii=False) if template_info else None, "queued"))
            await db.execute("INSERT INTO batch_specs(batch_id,spec_json) VALUES(?,?)",
                             (batch_id, json.dumps(spec,ensure_ascii=False)))
            await db.commit()
        return {"batch_id": batch_id, "template": template_info, "status": "ready_for_upload"}

    async def uploaded_checksums(self, batch_id: str) -> list[str]:
        async with self._db() as db:
            async with db.execute("SELECT DISTINCT substr(checksum,1,64) FROM documents WHERE batch_id=?", (batch_id,)) as cur:
                return [row[0] for row in await cur.fetchall()]

    async def add_upload(self, batch_id: str, upload, expected_checksum=None) -> dict[str, Any]:
        async with self.upload_semaphore:
            return await self._add_upload(batch_id,upload,expected_checksum)

    async def _add_upload(self, batch_id: str, upload, expected_checksum=None) -> dict[str, Any]:
        async with self._db() as db:
            async with db.execute("SELECT status,uploaded_bytes FROM batches WHERE id=?", (batch_id,)) as cur:
                batch = await cur.fetchone()
            if not batch:
                raise ValueError("Batch not found.")
            if batch["status"] == "cancelled":
                raise ValueError("Cancelled batch must be resumed before uploading more files.")
            async with db.execute("SELECT COUNT(*) FROM documents WHERE batch_id=?", (batch_id,)) as cur:
                count = (await cur.fetchone())[0]
        safe_name = Path(upload.filename or "document").name
        ext = Path(safe_name).suffix.lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".pdf"):
            raise ValueError(f"Unsupported input type: {safe_name}")
        folder = self.settings.storage_dir / "batches" / batch_id
        if not self._disk_reserve_ok(folder): raise ValueError("Upload unavailable: free disk space is at or below the configured reserve.")
        dest = folder / f"source-{uuid.uuid4().hex}{ext}"
        digest = hashlib.sha256(); size = 0
        try:
            with dest.open("wb") as out:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size>self._file_limit(ext): raise ValueError(f"{safe_name} exceeds its {self._file_limit(ext)//(1024*1024)} MB individual limit.")
                    if batch["uploaded_bytes"] + size > self.settings.max_batch_mb * 1024 * 1024:
                        raise ValueError("Batch exceeds configured aggregate upload limit.")
                    if not self._disk_reserve_ok(folder,len(chunk)):
                        raise ValueError("Upload stopped to preserve the configured free-disk reserve.")
                    digest.update(chunk); out.write(chunk)
            checksum = digest.hexdigest()
            if expected_checksum and expected_checksum != checksum:
                raise ValueError("Upload checksum mismatch. Select the original image again.")
            if await self._is_duplicate_source(batch_id, checksum):
                await self._save_duplicate(batch_id,checksum,safe_name)
                dest.unlink(missing_ok=True)
                return {"source": safe_name, "status": "duplicate_skipped", "checksum": checksum}
            try:
                async with self.decode_semaphore:
                    pages = await asyncio.to_thread(self._expand_source, dest, ext, folder)
            except Exception:
                dest.unlink(missing_ok=True)
                for extra in folder.glob(f"{dest.stem}-page-*"):
                    extra.unlink(missing_ok=True)
                raise
            if count + len(pages) > self.settings.max_batch_files:
                raise ValueError(f"Batch exceeds the {self.settings.max_batch_files} page/image limit.")
            entries=[]
            for page_no, page_path in pages:
                page_checksum = checksum if page_no is None else f"{checksum}:{page_no}"
                entries.append((str(uuid.uuid4()), batch_id, safe_name, str(page_path), page_checksum, page_no, count + len(entries) + 1))
            async with self._lock:
                try:
                    async with self._db() as db:
                        async with db.execute("SELECT COUNT(*),COALESCE(MAX(position),0) FROM documents WHERE batch_id=?",(batch_id,)) as cur:
                            current_count,max_position=await cur.fetchone()
                        latest=(await db.execute_fetchall("SELECT status,uploaded_bytes FROM batches WHERE id=?", (batch_id,)))[0]
                        if latest[0]=="cancelled":
                            raise ValueError("Batch cancelled while uploading.")
                        if latest[1]+size>self.settings.max_batch_mb*1024*1024:
                            raise ValueError("Batch exceeds configured aggregate upload limit.")
                        if current_count+len(entries)>self.settings.max_batch_files:
                            raise ValueError(f"Batch exceeds the {self.settings.max_batch_files} page/image limit.")
                        entries=[entry[:6]+(max_position+n+1,) for n,entry in enumerate(entries)]
                        await db.executemany("INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,page,position,status) VALUES(?,?,?,?,?,?,?,'queued')", entries)
                        await db.execute("UPDATE batches SET total=total+?,uploaded_bytes=uploaded_bytes+?,status=CASE WHEN status IN ('paused','waiting','paused_quota') THEN status ELSE 'processing' END,updated_at=CURRENT_TIMESTAMP WHERE id=? AND status!='cancelled'", (len(entries), size, batch_id))
                        await db.commit()
                except sqlite3.IntegrityError:
                    await self._save_duplicate(batch_id,checksum,safe_name)
                    dest.unlink(missing_ok=True)
                    for extra in folder.glob(f"{dest.stem}-page-*"):
                        extra.unlink(missing_ok=True)
                    return {"source":safe_name,"status":"duplicate_skipped","checksum":checksum}
                if latest[0] not in ("waiting","paused","paused_quota"):
                    for entry in entries:
                        self.queue.put_nowait(entry[0])
            return {"source": safe_name, "status": "queued", "documents": len(entries), "checksum": checksum}
        except Exception:
            dest.unlink(missing_ok=True)
            for extra in folder.glob(f"{dest.stem}-page-*"):
                extra.unlink(missing_ok=True)
            raise

    async def _save_duplicate(self,batch,checksum,name):
        async with self._db() as db:
            await db.execute("BEGIN IMMEDIATE")
            await db.execute("INSERT OR IGNORE INTO duplicate_sources VALUES(?,?,?)",(batch,checksum,name))
            await db.commit()

    async def _is_duplicate_source(self, batch_id: str, checksum: str) -> bool:
        async with self._db() as db:
            async with db.execute("SELECT 1 FROM documents WHERE batch_id=? AND (checksum=? OR checksum LIKE ?) LIMIT 1", (batch_id, checksum, checksum + ":%")) as cur:
                return await cur.fetchone() is not None

    def _expand_source(self, path: Path, ext: str, batch_dir: Path):
        if ext == ".pdf":
            import fitz
            results = []
            with fitz.open(path) as pdf:
                if pdf.page_count == 0:
                    raise ValueError("Empty PDF.")
                if pdf.page_count > self.settings.max_batch_files:
                    raise ValueError("PDF page count exceeds the configured batch document limit.")
                for index, page in enumerate(pdf, 1):
                    rect = page.rect
                    if rect.width * 2 > self.settings.image_max_dimension or rect.height * 2 > self.settings.image_max_dimension or rect.width * rect.height * 4 > self.settings.image_max_pixels:
                        raise ValueError("PDF page dimensions exceed configured safety limits.")
                    if not self._disk_reserve_ok(batch_dir,int(rect.width*rect.height*16)):
                        raise ValueError("Insufficient disk reserve for PDF expansion.")
                    target = batch_dir / f"{path.stem}-page-{index:05}.png"
                    page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).save(target)
                    results.append((index, target))
            return results
        if ext in (".tif", ".tiff"):
            results = []
            with Image.open(path) as im:
                for index, frame in enumerate(ImageSequence.Iterator(im), 1):
                    if index > self.settings.max_batch_files:
                        raise ValueError("TIFF frame count exceeds the configured batch document limit.")
                    if frame.width > self.settings.image_max_dimension or frame.height > self.settings.image_max_dimension or frame.width*frame.height > self.settings.image_max_pixels:
                        raise ValueError("TIFF frame dimensions exceed configured safety limits.")
                    target = batch_dir / f"{path.stem}-page-{index:05}.png"
                    if not self._disk_reserve_ok(batch_dir,frame.width*frame.height*4):
                        raise ValueError("Insufficient disk reserve for TIFF expansion.")
                    frame.convert("RGB").save(target, format="PNG")
                    results.append((index, target))
            return results
        try:
            with Image.open(path) as im:
                if max(im.size)>self.settings.image_max_dimension or im.width*im.height>self.settings.image_max_pixels:
                    raise ValueError("Image dimensions exceed configured safety limits.")
                im.verify()
        except (UnidentifiedImageError, OSError):
            path.unlink(missing_ok=True)
            raise ValueError(f"Invalid image: {path.name}") from None
        return [(None, path)]

    async def _worker(self):
        while True:
            document_id = await self.queue.get()
            try:
                if document_id is None:
                    return
                await self.process_document(document_id)
            finally:
                self.queue.task_done()

    @staticmethod
    def _required_missing(fields, record) -> bool:
        def missing(field, value):
            if field.required and (value is None or (isinstance(value,str) and not value.strip())):
                return True
            if isinstance(value, dict):
                return any(missing(child, value.get(child.name)) for child in field.properties)
            if isinstance(value, list) and field.items:
                return any(missing(field.items, item) for item in value)
            return False
        return any(missing(field, record.get(field.name)) for field in fields)

    def _verified_pool(self, pool=None):
        verified = self.provider.verified_models() if hasattr(self.provider, "verified_models") else []
        configured = (set(self.provider.configured_providers())
                      if hasattr(self.provider, "configured_providers") else {m.split(":", 1)[0] for m in verified})
        candidates = [m for m in (pool if pool else verified) if m in verified and m.split(":", 1)[0] in configured]
        return candidates

    async def _available_models(self, *, db=None, pool=None):
        models = self._verified_pool(pool)
        async def check(database):
            snapshot = await self.router.capacity.snapshot(database, time.time())
            return [m for m in models if self.router.capacity.check(snapshot, m, 1)[0] is None]
        if db is not None:
            return await check(db)
        async with self._db() as database:
            return await check(database)

    async def _has_quota_event(self, db, batch_id, seconds=3600):
        rows = await db.execute_fetchall(
            "SELECT 1 FROM quota_events WHERE batch_id=? AND at>? LIMIT 1", (batch_id, time.time()-seconds))
        return bool(rows)

    async def _handle_standby(self, doc, document_id, exc):
        """Apply QUOTA_EXHAUSTION_POLICY. Never mark a quota-failed page complete."""
        batch_id = doc["batch_id"]
        policy = doc["quota_policy"] or self.settings.quota_exhaustion_policy
        now = time.time()
        until = exc.until if exc.until is not None and math.isfinite(exc.until) else None
        timeout = self.settings.max_quota_wait_seconds
        pool = json.loads(doc["models"]) if doc["models"] else []
        failures = getattr(exc, "failures", None) or []
        reason = (json.dumps(failures, ensure_ascii=False)[:500] if failures else str(exc)[:500])
        async with self._db() as db:
            await db.execute("BEGIN IMMEDIATE")
            state = await db.execute_fetchall("SELECT status FROM batches WHERE id=?", (batch_id,))
            current = state[0][0] if state else "processing"
            if current in ("paused", "paused_quota", "cancelled"):
                target = "cancelled" if current == "cancelled" else "queued"
                await db.execute("UPDATE documents SET status=?,error=? WHERE id=?", (target, reason, document_id))
                await db.commit()
                return
            quota_seen = await self._has_quota_event(db, batch_id)
            available = await self._available_models(db=db, pool=pool)
            if policy == "pause":
                action = "pause" if quota_seen else "wait"
            elif policy == "wait":
                action = "pause" if until is None or until - now > timeout else "wait"
            else:  # failover
                if quota_seen and available:
                    action = "failover"
                elif quota_seen:
                    action = "pause"
                elif until is None:
                    action = "pause"
                else:
                    action = "wait"
            if action == "pause":
                await db.execute("DELETE FROM routing_wait WHERE batch_id=?", (batch_id,))
                await db.execute("UPDATE batches SET status='paused_quota',paused_reason=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                                 (reason, batch_id))
                await db.execute("UPDATE documents SET status='queued',error=? WHERE id=?", (reason, document_id))
            elif action == "failover":
                await db.execute("DELETE FROM routing_wait WHERE batch_id=?", (batch_id,))
                await db.execute("UPDATE documents SET status='queued',error=? WHERE id=?", (reason, document_id))
            else:
                target = until if until is not None else now + 1
                existing = await db.execute_fetchall("SELECT until FROM routing_wait WHERE batch_id=?", (batch_id,))
                if not existing or existing[0][0] > target:
                    await db.execute("INSERT OR REPLACE INTO routing_wait(batch_id,until,reason) VALUES(?,?,?)",
                                     (batch_id, target, reason))
                await db.execute("UPDATE documents SET status='queued',error=? WHERE id=?", (reason, document_id))
                await db.execute("UPDATE batches SET status='waiting',updated_at=CURRENT_TIMESTAMP WHERE id=? AND status NOT IN ('paused','paused_quota','cancelled')", (batch_id,))
            await db.commit()
        self.checkpoints.set()
        if action == "failover":
            await asyncio.sleep(0.05)
            self.queue.put_nowait(document_id)

    async def _handle_all_unavailable(self, doc, document_id, exc):
        """All configured providers failed or are exhausted beyond MAX_QUOTA_WAIT_SECONDS.

        Keep the failure list in documents.error, mark the page unresolved with reason
        all_providers_unavailable, pause the batch as paused_quota and emit an event.
        Resume requeues these pages after the cooldown.
        """
        batch_id = doc["batch_id"]
        failures = list(exc.failures) + [{"provider": "all", "model": "", "reason": "all_providers_unavailable"}]
        error = json.dumps(failures, ensure_ascii=False)[:4000]
        reason = "All configured providers are unavailable. Check quota and resume."
        async with self._db() as db:
            await db.execute("BEGIN IMMEDIATE")
            await db.execute("INSERT INTO quota_events(batch_id,provider,model,kind,detail_json,at) VALUES(?,?,?,?,?,?)",
                             (batch_id, "all", "", "all_providers_unavailable",
                              json.dumps({"failures": exc.failures, "until": exc.until if exc.until and math.isfinite(exc.until) else None,
                                          "reason": reason}, ensure_ascii=False), time.time()))
            state = await db.execute_fetchall("SELECT status FROM batches WHERE id=?", (batch_id,))
            current = state[0][0] if state else "processing"
            if current in ("paused", "paused_quota", "cancelled"):
                target = "cancelled" if current == "cancelled" else "unresolved"
                await db.execute("UPDATE documents SET status=?,error=? WHERE id=?", (target, error, document_id))
                await db.commit()
                return
            await db.execute("DELETE FROM routing_wait WHERE batch_id=?", (batch_id,))
            await db.execute("UPDATE batches SET status='paused_quota',paused_reason=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                             (reason, batch_id))
            await db.execute("UPDATE documents SET status='unresolved',error=?,completed_at=CURRENT_TIMESTAMP WHERE id=?",
                             (error, document_id))
            await db.commit()
        self.checkpoints.set()

    async def process_document(self, document_id: str):
        async with self._db() as db:
            async with db.execute("SELECT d.*,b.spec_id,b.status AS batch_status,b.external_authorized,b.quota_policy,pb.models FROM documents d JOIN batches b ON b.id=d.batch_id LEFT JOIN project_batches pb ON pb.batch_id=b.id WHERE d.id=?", (document_id,)) as cur:
                doc = await cur.fetchone()
                if not doc or doc["batch_status"] in ("cancelled","paused","waiting","paused_quota"):
                    return
                if not doc["models"] and not self.provider_ready.is_set() and asyncio.current_task() in self.workers:
                    return
                if not doc["external_authorized"]:
                    await db.execute("UPDATE documents SET status='failed',error='External processing consent was not recorded.' WHERE id=?", (document_id,))
                    await db.commit()
                    return
            cur = await db.execute("UPDATE documents SET status='processing',attempts=attempts+1,error=NULL,started_at=COALESCE(started_at,CURRENT_TIMESTAMP),completed_at=NULL WHERE id=? AND status='queued' AND batch_id IN (SELECT id FROM batches WHERE status NOT IN ('cancelled','paused','waiting','paused_quota'))", (document_id,))
            if cur.rowcount != 1:
                return
            await db.commit()
        selected_model="Provider"
        try:
            batch_id = doc["batch_id"]
            cached = self.compiled.get(batch_id)
            if not cached:
                async with self._db() as db:
                    raw = (await db.execute_fetchall("SELECT spec_json FROM batch_specs WHERE batch_id=? "
                        "UNION ALL SELECT spec_json FROM guideline_cache WHERE id=? LIMIT 1",
                        (batch_id,doc["spec_id"])))[0][0]
                cached = self.compiled.setdefault(batch_id, (json.loads(raw), {}))
                if len(self.compiled)>16:
                    self.compiled.popitem(last=False)
            spec, variants = cached
            self.compiled.move_to_end(batch_id)
            source_base=Path(doc["source_name"]).name.casefold()
            for exclusion in spec.get("exclusion_lists",[]):
                for raw_prefix in exclusion.get("values",[]):
                    prefix=str(raw_prefix).strip().casefold()
                    if not prefix: continue
                    if exclusion.get("match_mode")=="do_not_key":
                        if (spec.get("p14") or {}).get("do_not_key_exception"):
                            matched=False
                        else:
                            digits=re.match(r"^(\d+)(?:_|\.|$)", source_base)
                            matched=bool(digits and (digits.group(1).lstrip("0") or "0")==(prefix.lstrip("0") or "0"))
                    elif exclusion.get("leading_zero_policy")=="strip" and prefix.isdigit():
                        digits=re.match(r"\d+", source_base)
                        matched=bool(digits and (digits.group().lstrip("0") or "0").startswith(prefix.lstrip("0") or "0"))
                    elif exclusion.get("match_mode")=="exact": matched=source_base==prefix or Path(source_base).stem==prefix
                    else: matched=source_base.startswith(prefix)
                    if matched:
                        async with self._db() as db:
                            await db.execute("UPDATE documents SET status='excluded' ,error=NULL,completed_at=CURRENT_TIMESTAMP WHERE id=?",(document_id,));await db.commit()
                        await self._update_batch_status(doc["batch_id"])
                        return
            project = bool(doc["models"])
            if project:
                if self.settings.free_tier_only and spec.get("paid_usage_approved"):
                    raise BudgetReached("Free-tier mode blocks paid batches. Start a free-authorized batch.")
                if doc["page"] is None and await asyncio.to_thread(sha,Path(doc["storage_path"])) != doc["checksum"]:
                    raise ValueError("Stored image checksum mismatch")
                full_spec = spec
                # The only filename-dependent schema choice is the series prefix.
                series = spec.get("series") or doc["source_name"]
                variant = any(series.startswith(s) for s in spec["prefixes"])
                if variant not in variants:
                    scoped = inference_spec(full_spec,doc["source_name"])
                    model = ExtractionSpec.model_validate({k:v for k,v in scoped.items() if k!="json_schema"})
                    variants[variant] = scoped, model, model.validator()
                spec, spec_model, validator = variants[variant]
            async with self.decode_semaphore:
                image, mime = await asyncio.to_thread(self._image_bytes, Path(doc["storage_path"]))
            primary_model=self.provider.primary_model() if hasattr(self.provider,"primary_model") else self.settings.nvidia_primary_model
            fallback_model=(self.provider.fallback_model() if hasattr(self.provider,"fallback_model") else self.settings.nvidia_fallback_model if self.settings.nvidia_api_key else "")
            selected_model=primary_model
            if not project:
                spec_model=ExtractionSpec.model_validate({k:v for k,v in spec.items() if k != "json_schema"})
                validator=spec_model.validator()

            def validated_records(response):
                if str(response.get("finish_reason") or "").lower() in ("length","max_tokens"):
                    raise ValueError("Truncated record response")
                parsed=json.loads(response["text"])
                if not isinstance(parsed,dict) or set(parsed)!={"records"}:
                    raise ValueError("Unexpected record envelope")
                found=parsed["records"]
                if not isinstance(found,list) or (not found and not spec_model.allow_empty_records):
                    raise ValueError("No records")
                for record in found:
                    try:
                        validator.model_validate(record, strict=True)
                    except ValidationError as exc:
                        if any(error.get("type") == "extra_forbidden" for error in exc.errors()):
                            raise UnexpectedField("unexpected_field") from None
                        raise
                    if project:
                        validate_evidence(record,full_spec)
                        if not any(record.get(f.name) not in (None,"",[],{}) for f in spec_model.fields):
                            record["_unresolved_reason"] = record.get("_unresolved_reason") or "No readable values returned."
                    for field, entries in spec_model.dictionaries.items():
                        value=record.get(field)
                        if isinstance(value,str) and value in entries:
                            record.setdefault("_original_values",{})[field]=value
                            record[field]=entries[value]
                return found

            if project:
                result, records, selected_model = await routed(
                    self,doc,image,mime,spec,validated_records,spec_model.fields,
                    {**full_spec.get("routing",{}), "type":full_spec.get("type_hint")})
                unresolved = records is None
                if unresolved:
                    records = [{"_unresolved_reason":"Invalid or truncated response. Check the source before retrying."}]
                for row in records:
                    for field in full_spec["fields"]:
                        row.setdefault(field["name"],None)
                    for field, entries in full_spec.get("dictionaries",{}).items():
                        value = row.get(field)
                        if isinstance(value,str) and value in entries:
                            row.setdefault("_original_values",{})[field]=value
                            row[field]=entries[value]
            else:
                try:
                    result=await self.provider.extract_spec(primary_model,image,mime,spec)
                except ProviderError:
                    if (not self.settings.enable_fallback_model or not fallback_model or primary_model==fallback_model or
                            (hasattr(self.provider,"verified_models") and fallback_model not in self.provider.verified_models())):
                        raise
                    selected_model=fallback_model
                    result=await self.provider.extract_spec(fallback_model,image,mime,spec)
                await self._record_usage(result)
                first_model, first_result=selected_model, result
                unresolved=False
                records=None
                try:
                    records=validated_records(result)
                    if any(self._required_missing(spec_model.fields,row) for row in records):
                        raise ValueError("Required information is missing or illegible.")
                except (ValueError,ValidationError,TypeError,KeyError,json.JSONDecodeError):
                    try:
                        if not self.settings.enable_fallback_model or not fallback_model or fallback_model==selected_model:
                            raise RuntimeError("Fallback is disabled.")
                        selected_model=fallback_model
                        fallback=await self.provider.extract_spec(fallback_model,image,mime,spec)
                        await self._record_usage(fallback)
                        alternative=validated_records(fallback)
                        if records and (len(alternative)!=len(records) or any(self._required_missing(spec_model.fields,row) for row in alternative)):
                            raise ValueError("Keep primary records for review.")
                        records=alternative
                        result=fallback
                    except ProviderError:
                        if records is None:
                            raise
                        # A failed optional second opinion cannot erase a readable page.
                        for row in records:
                            if self._required_missing(spec_model.fields,row):
                                row["_unresolved_reason"]="Required information is missing. The fallback provider was unavailable."
                    except (ValueError, TypeError, KeyError, RuntimeError):
                        if records is None:
                            records=[{f.name:None for f in spec_model.fields}]
                            records[0]["_evidence"]=[]
                            truncated=str(result.get("finish_reason") or "").lower() in ("length","max_tokens")
                            records[0]["_unresolved_reason"]=("Response reached its output limit." if truncated else
                                "No valid structured records were returned. Review the source or retry with another vision model.")
                            unresolved=True
                if records and result is first_result:
                    selected_model=first_model
            has_unresolved = unresolved
            rows_to_store = []
            for n, record in enumerate(records):
                record["_source_filename"] = doc["source_name"]
                record["_page"] = doc["page"]
                record["_provider"] = result.get("provider")
                record["_model"] = result.get("model") or selected_model
                row_unresolved = unresolved or bool(record.get("_unresolved_reason")) or self._required_missing(spec_model.fields, record)
                if row_unresolved:
                    record.setdefault("_unresolved_reason","Required information is missing or illegible.")
                has_unresolved = has_unresolved or row_unresolved
                rows_to_store.append((doc["batch_id"], document_id, n,
                                      json.dumps(record, ensure_ascii=False), int(row_unresolved)))
            async with self._db() as db:
                await db.execute("BEGIN IMMEDIATE")
                if project and doc["attempts"]:
                    saved = await db.execute_fetchall(
                        "SELECT data_json FROM records WHERE document_id=? ORDER BY record_index",(document_id,))
                    if saved and (len(saved)!=len(records) or any(
                        v is not None and row.get(k)!=v for old,row in zip(saved,records)
                        for k,v in json.loads(old[0]).items() if not k.startswith("_"))):
                        await db.execute("UPDATE documents SET status='unresolved',error='Retry disagrees with saved evidence. Original retained.',completed_at=CURRENT_TIMESTAMP WHERE id=?",(document_id,))
                        await db.commit()
                        await self._update_batch_status(batch_id)
                        return
                await db.executemany(
                    "INSERT OR REPLACE INTO records(batch_id,document_id,record_index,data_json,unresolved) VALUES(?,?,?,?,?)",
                    rows_to_store,
                )
                await db.execute("DELETE FROM records WHERE document_id=? AND record_index>=?", (document_id, len(records)))
                status="unresolved" if has_unresolved else "complete" if records else "excluded"
                issue=next((r.get("_unresolved_reason") for r in records if r.get("_unresolved_reason")),None)
                await db.execute("UPDATE documents SET status=?,error=?,completed_at=CURRENT_TIMESTAMP WHERE id=?", (status,issue,document_id))
                await db.commit()
        except Standby as exc:
            await self._handle_standby(doc, document_id, exc)
            return
        except AllProvidersUnavailable as exc:
            await self._handle_all_unavailable(doc, document_id, exc)
            return
        except BudgetReached as exc:
            async with self._db() as db:
                await db.execute("DELETE FROM routing_wait WHERE batch_id=?", (doc["batch_id"],))
                await db.execute("UPDATE batches SET status='paused',paused_reason=? WHERE id=? AND status!='cancelled'", (str(exc)[:500], doc["batch_id"]))
                await db.execute("UPDATE documents SET status=CASE WHEN (SELECT status FROM batches WHERE id=batch_id)='cancelled' THEN 'cancelled' ELSE 'queued' END,error=? WHERE id=?", (str(exc),document_id))
                await db.commit()
            return
        except Exception as exc:
            async with self._db() as db:
                message = str(exc) if isinstance(exc, ProviderError) else f"Document processing failed ({type(exc).__name__})."
                pause = False
                if isinstance(exc,ProviderError):
                    pause = (exc.quota_exhausted or exc.status_code in (401,402,403,404,408,429)
                             or (exc.status_code or 0)>=500 or exc.status_code is None)
                    message = f"{selected_model} · {exc.attempts} attempt(s). {message}"
                    if pause:
                        message = "Provider paused. " + message
                await db.execute("UPDATE documents SET status='failed',error=?,completed_at=CURRENT_TIMESTAMP WHERE id=?", (message[:500], document_id))
                if pause and not doc["models"]:
                    self.provider_ready.clear()
                    await db.execute("INSERT INTO runtime_flags(name,value) VALUES('provider_paused','1') ON CONFLICT(name) DO UPDATE SET value='1'")
                await db.commit()
        await self._update_batch_status(doc["batch_id"])

    async def provider_paused(self) -> bool:
        if not self.provider_ready.is_set():
            return True
        async with self._db() as db:
            return bool(await db.execute_fetchall("SELECT 1 FROM routing_wait LIMIT 1"))

    async def _recover(self):
        while True:
            await self.checkpoints.wait()
            await asyncio.sleep(max(.1,self.settings.batch_worker_poll_seconds))
            try:
                await self._wake_batches()
            except (sqlite3.OperationalError, OSError):
                # SQLite busy or a temporarily disconnected storage volume.
                await asyncio.sleep(2)

    async def _wake_batches(self, manual=False):
        ids = []
        async with self._db() as db:
            await db.execute("BEGIN IMMEDIATE")
            waits = await db.execute_fetchall("SELECT batch_id,until FROM routing_wait")
            for batch,until in waits:
                if not manual and until>time.time():
                    continue
                updated = await db.execute("UPDATE batches SET status='processing' WHERE id=? AND status='waiting'",(batch,))
                await db.execute("DELETE FROM routing_wait WHERE batch_id=?",(batch,))
                if updated.rowcount:
                    ids.extend(row[0] for row in await db.execute_fetchall(
                        "SELECT id FROM documents WHERE batch_id=? AND status='queued' ORDER BY position",(batch,)))
            await db.commit()
            if not waits:
                self.checkpoints.clear()
        for item in ids:
            self.queue.put_nowait(item)
        return len(ids)

    async def resume_provider(self):
        resumed = await self._wake_batches(manual=True)
        async with self._db() as db:
            await db.execute("INSERT INTO runtime_flags(name,value) VALUES('provider_paused','0') ON CONFLICT(name) DO UPDATE SET value='0'")
            async with db.execute("SELECT id FROM documents WHERE batch_id IN (SELECT id FROM batches WHERE status NOT IN ('cancelled','paused')) AND status='failed' AND (error LIKE 'Provider paused.%' OR error LIKE '%quota or credits are exhausted%' OR error LIKE '%rate limit retries exhausted%') ORDER BY batch_id,position") as cur:
                ids=[r[0] for r in await cur.fetchall()]
            if ids:
                marks=",".join("?" for _ in ids)
                await db.execute(f"UPDATE documents SET status='queued',error=NULL WHERE id IN ({marks})",ids)
                await db.execute(f"UPDATE batches SET status='processing',updated_at=CURRENT_TIMESTAMP WHERE id IN (SELECT batch_id FROM documents WHERE id IN ({marks}))",ids)
            await db.commit()
            if not self.provider_ready.is_set():
                ids = list(dict.fromkeys(ids + [r[0] for r in await db.execute_fetchall(
                    "SELECT id FROM documents WHERE status='queued' AND batch_id NOT IN (SELECT batch_id FROM project_batches)")]))
        self.provider_ready.set()
        for document_id in ids:
            self.queue.put_nowait(document_id)
        return {"resumed_documents":resumed+len(ids)}

    def _image_bytes(self, path: Path):
        with Image.open(path) as im:
            w, h = im.size
            if w > self.settings.image_max_dimension or h > self.settings.image_max_dimension or w*h > self.settings.image_max_pixels:
                raise ValueError("Image dimensions exceed configured safety limits.")
            im.load()
            # Re-encode pixels only. Never forward EXIF, filenames or embedded metadata.
            transposed = ImageOps.exif_transpose(im)
            if transposed.mode in ("RGBA", "LA") or (transposed.mode == "P" and "transparency" in transposed.info):
                rgba = transposed.convert("RGBA")
                pixels = Image.new("RGB", rgba.size, (255, 255, 255))
                pixels.paste(rgba, mask=rgba.getchannel("A"))
            else:
                pixels = transposed.convert("RGB")
            pixels.info.clear()
            out = io.BytesIO()
            if max(w, h) <= 128:
                pixels.save(out, format="PNG", compress_level=1)
                mime = "image/png"
            else:
                # Scanned pages compress and upload far faster as JPEG than as full-size PNG.
                pixels.save(out, format="JPEG", quality=92, subsampling=0, optimize=False)
                mime = "image/jpeg"
        return out.getvalue(), mime

    async def _update_batch_status(self, batch_id: str):
        async with self._db() as db:
            await db.execute("BEGIN IMMEDIATE")
            async with db.execute("SELECT status,COUNT(*) FROM documents WHERE batch_id=? GROUP BY status", (batch_id,)) as cur:
                counts = dict(await cur.fetchall())
            remaining = sum(v for k,v in counts.items() if k in ("queued", "processing"))
            status = "processing" if remaining else ("partial" if not counts.get("complete") or counts.get("failed") or counts.get("unresolved") or counts.get("cancelled") else "complete")
            await db.execute("UPDATE batches SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND status NOT IN ('cancelled','paused','waiting','paused_quota')", (status,batch_id))
            await db.commit()

    async def batch_status(self, batch_id: str) -> dict[str, Any]:
        async with self._db() as db:
            async with db.execute("SELECT * FROM batches WHERE id=?", (batch_id,)) as cur:
                batch = await cur.fetchone()
            if not batch: raise KeyError("Batch not found.")
            async with db.execute("SELECT status,COUNT(*) AS n FROM documents WHERE batch_id=? GROUP BY status", (batch_id,)) as cur:
                counts = dict(await cur.fetchall())
            async with db.execute("SELECT id,source_name,page,status,attempts,error,position FROM documents WHERE batch_id=? ORDER BY position", (batch_id,)) as cur:
                docs = [dict(row) for row in await cur.fetchall()]
            waits = await db.execute_fetchall("SELECT until,reason FROM routing_wait WHERE batch_id=?", (batch_id,))
            wait = {"reason":waits[0][1],"until":waits[0][0] if math.isfinite(waits[0][0]) else None} if waits else None
            event_rows = await db.execute_fetchall(
                "SELECT provider,model,kind,detail_json,at FROM quota_events WHERE batch_id=? ORDER BY id DESC LIMIT 20", (batch_id,))
            events = []
            for row in event_rows:
                try:
                    detail = json.loads(row[3]) if row[3] else {}
                except ValueError:
                    detail = {}
                events.append({"provider": row[0], "model": row[1], "kind": row[2],
                               "detail": detail, "at": row[4]})
            pool_rows = await db.execute_fetchall("SELECT models FROM project_batches WHERE batch_id=?", (batch_id,))
            pool_value = json.loads(pool_rows[0][0]) if pool_rows and pool_rows[0][0] else None
            available = await self._available_models(db=db, pool=pool_value)
            remaining_eligible = sorted({m.split(":", 1)[0] for m in available})
            cooldown_rows = await db.execute_fetchall(
                "SELECT MIN(until) FROM cooldowns WHERE until>? AND until<?", (time.time(), 1e12))
            next_cooldown = cooldown_rows[0][0] if cooldown_rows and cooldown_rows[0][0] else None
            provider_states = await self._provider_states(db, events)
            details = await db.execute_fetchall("SELECT project_id,version,budget,models,series,(SELECT count(*) FROM requests WHERE batch_id=?) AS used, (SELECT count(*) FROM duplicate_sources WHERE batch_id=?) AS duplicates FROM project_batches WHERE batch_id=?", (batch_id,batch_id,batch_id))
            async with db.execute("SELECT MIN(started_at) FROM documents WHERE batch_id=? AND started_at IS NOT NULL",(batch_id,)) as cur:
                first_start=(await cur.fetchone())[0]
        normalized={key:int(counts.get(key,0)) for key in ("queued","processing","complete","failed","unresolved","cancelled","excluded")}
        elapsed=0.0
        if first_start:
            try:
                started=datetime.fromisoformat(first_start.replace(" ","T").replace("Z","+00:00"))
                if started.tzinfo is None: started=started.replace(tzinfo=timezone.utc)
                end = datetime.now(timezone.utc) if normalized["queued"]+normalized["processing"] else datetime.fromisoformat(batch["updated_at"]).replace(tzinfo=timezone.utc)
                elapsed=max(0.0,(end-started).total_seconds())
            except ValueError: pass
        throughput=normalized["complete"]/(elapsed/60) if elapsed>0 else 0.0
        remaining=normalized["queued"]+normalized["processing"]
        eta=(remaining/(throughput/60)) if throughput>0 and remaining else (0.0 if remaining==0 else None)
        if remaining and batch["status"] in ("paused","waiting","paused_quota"):
            eta=None
        failed_quota = batch["status"] in ("paused_quota", "waiting")
        active_quota = bool(events) and (
            failed_quota or (remaining > 0 and batch["status"] not in ("complete", "cancelled")))
        next_resume = (wait["until"] if wait and wait.get("until") else None) or (
            next_cooldown if failed_quota else None)
        quota = {"active": active_quota, "events": events, "next_resume_at": next_resume,
                 "policy": batch["quota_policy"] or self.settings.quota_exhaustion_policy,
                 "remaining_eligible_providers": remaining_eligible,
                 "providers": provider_states}
        return {"batch_id":batch["id"],"waiting":wait,"project":dict(details[0]) if details else None,"status":batch["status"],"total":batch["total"],"uploaded_bytes":batch["uploaded_bytes"],
                "created_at":batch["created_at"],"updated_at":batch["updated_at"],"counts":normalized,"documents":docs,"elapsed_seconds":round(elapsed),
                "throughput_per_minute":round(throughput,2),"eta_seconds":round(eta) if eta is not None else None,
                "paused_reason": batch["paused_reason"], "quota": quota}

    def _configured(self):
        provider = self.provider
        if hasattr(provider, "configured_providers"):
            return list(provider.configured_providers())
        return configured_providers(self.settings)

    async def _provider_states(self, db, events):
        """Live state per configured provider for the dashboard indicator."""
        now = time.time()
        rows = await db.execute_fetchall("SELECT provider,MAX(until),reason FROM cooldowns WHERE until>? GROUP BY provider", (now,))
        cooldowns = {}
        for scope, until, reason in rows:
            base = scope.split(":", 1)[0]
            if not base:
                continue
            item = cooldowns.get(base)
            if item is None or (until or 0) > item[0]:
                cooldowns[base] = (until or 0, reason or "")
        latest_kind = {}
        for event in events:
            name = (event.get("provider") or "").lower()
            if name and name not in latest_kind:
                latest_kind[name] = event.get("kind")
        active = getattr(getattr(self, "router", None), "active", {})
        states = []
        for name in self._configured():
            inflight = sum(n for key, n in active.items() if key.split(":", 1)[0] == name)
            cooled = cooldowns.get(name)
            if cooled:
                until, reason = cooled
                exhausted = (not math.isfinite(until)) or ("daily quota" in reason) or ("Disabled" in reason) or until - now > 3600
                states.append({"provider": name, "state": "exhausted" if exhausted else "cooldown",
                               "until": until if math.isfinite(until) else None, "reason": reason[:160]})
            elif inflight > 0:
                states.append({"provider": name, "state": "busy", "until": None,
                               "reason": f"{inflight} call(s) in flight"})
            else:
                states.append({"provider": name, "state": "ready", "until": None, "reason": ""})
        return states

    async def history(self, limit: int=30) -> list[dict[str,Any]]:
        async with self._db() as db:
            async with db.execute("""SELECT b.id,b.status,b.total,b.created_at,b.updated_at,
                SUM(CASE WHEN d.status='queued' THEN 1 ELSE 0 END) queued,
                SUM(CASE WHEN d.status='processing' THEN 1 ELSE 0 END) processing,
                SUM(CASE WHEN d.status='complete' THEN 1 ELSE 0 END) complete,
                SUM(CASE WHEN d.status='failed' THEN 1 ELSE 0 END) failed,
                SUM(CASE WHEN d.status='unresolved' THEN 1 ELSE 0 END) unresolved,
                SUM(CASE WHEN d.status='excluded' THEN 1 ELSE 0 END) excluded,
                (SELECT COUNT(*) FROM quota_events q WHERE q.batch_id=b.id) quota_events
                FROM batches b LEFT JOIN documents d ON d.batch_id=b.id GROUP BY b.id ORDER BY b.created_at DESC LIMIT ?""",(limit,)) as cur:
                return [dict(row) for row in await cur.fetchall()]

    async def source_image(self,batch_id:str,document_id:str)->tuple[Path,str,int|None]:
        async with self._db() as db:
            async with db.execute("SELECT storage_path,source_name,page FROM documents WHERE id=? AND batch_id=?",(document_id,batch_id)) as cur:
                row=await cur.fetchone()
        if not row: raise KeyError("Document not found.")
        path=Path(row["storage_path"]).resolve()
        allowed=(self.settings.storage_dir/"batches"/batch_id).resolve()
        if not path.is_relative_to(allowed) or not path.is_file(): raise KeyError("Source image not found.")
        return path,row["source_name"],row["page"]

    async def issue_csv(self,batch_id:str)->bytes:
        async with self._db() as db:
            async with db.execute("SELECT COALESCE(bs.spec_json,g.spec_json) FROM batches b LEFT JOIN guideline_cache g ON g.id=b.spec_id LEFT JOIN batch_specs bs ON bs.batch_id=b.id WHERE b.id=?", (batch_id,)) as cur:
                entry=await cur.fetchone()
            if not entry: raise KeyError("Batch not found.")
            spec = json.loads(entry[0])
            unresolved=[(data,source,page) async for data,flag,source,page in self._record_rows(db,batch_id,spec) if flag]
            async with db.execute("SELECT id,source_name,page,status,error FROM documents WHERE batch_id=? AND status IN ('failed','cancelled') ORDER BY position",(batch_id,)) as cur:
                failures=await cur.fetchall()
            async with db.execute("SELECT id,source_name,page FROM documents WHERE batch_id=?", (batch_id,)) as cur:
                doc_ids = await cur.fetchall()
        header = ["Batch ID","Document ID","Source filename","Page","Field ID","Workbook column","Reason code","Issue","Raw model value","Unverified record"]
        stream=io.StringIO(newline="");writer=csv.writer(stream);writer.writerow(header)
        fields = spec.get("fields", [])
        doc_lookup = {}
        for did, name, page in doc_ids:
            doc_lookup.setdefault((name, page), did)
            doc_lookup.setdefault((name, None), did)
        for data,source,page in unresolved:
            did = doc_lookup.get((source, page)) or doc_lookup.get((source, None)) or ""
            issue=data.get("_unresolved_reason") or "Required information is missing or illegible."
            raw_values = data.get("_raw_values") or {}
            reasons = data.get("_unresolved_reasons") or []
            per_field = {}
            for item in reasons:
                if ":" in str(item):
                    key, code = str(item).split(":", 1)
                    per_field[key] = code
            remaining = []
            uncertain = set(data.get("_uncertain") or [])
            for field in fields:
                key = field["name"]
                if field.get("binding") in ("@filename", "@page", "@blank"):
                    continue
                column = f"{field.get('column_letter') or ''} {field.get('header') or field.get('output_column') or ''}".strip()
                if key in per_field:
                    raw = raw_values.get(key, data.get(key))
                    writer.writerow([batch_id, did, _excel_value(source), page, _excel_value(key),
                                     _excel_value(column), per_field[key], _excel_value(issue),
                                     "" if raw is None else _excel_value(raw), json.dumps(data, ensure_ascii=False)])
                elif data.get(key) is None and (key in uncertain or field.get("required")):
                    code = "uncertain" if key in uncertain else "missing_or_unresolved"
                    remaining.append(key)
                    writer.writerow([batch_id, did, _excel_value(source), page, _excel_value(key),
                                     _excel_value(column), code, _excel_value(issue), "",
                                     json.dumps(data, ensure_ascii=False)])
                elif data.get(key) is None:
                    remaining.append(key)
            if not per_field and not remaining:
                writer.writerow([batch_id, did, _excel_value(source), page, "", "", "", _excel_value(issue),
                                 "", json.dumps(data, ensure_ascii=False)])
            elif data.get("_unresolved_reason") and not remaining:
                # Record-level issue (classification, uncertain, conflict) in one extra row.
                code = "unresolved_record"
                writer.writerow([batch_id, did, _excel_value(source), page, "", "", code, _excel_value(issue),
                                 "", json.dumps(data, ensure_ascii=False)])
        for did, source, page, status, error in failures:
            writer.writerow([batch_id, did, _excel_value(source), page, "", "", f"document_{status}",
                             _excel_value(error or f"Document {status}."), "", ""])
        return ("\ufeff"+stream.getvalue()).encode("utf-8")

    async def runtime_settings(self)->dict[str,str]:
        async with self._db() as db:
            async with db.execute("SELECT name,value FROM app_settings") as cur:
                return {row[0]:row[1] for row in await cur.fetchall()}

    async def save_runtime_settings(self,values:dict[str,str]):
        async with self._db() as db:
            await db.executemany("INSERT INTO app_settings(name,value) VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",values.items())
            await db.commit()

    async def pause(self,batch_id):
        async with self._db() as db:
            await db.execute("DELETE FROM routing_wait WHERE batch_id=?",(batch_id,))
            await db.execute("UPDATE batches SET status='paused',paused_reason=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('queued','processing','waiting')",(batch_id,))
            await db.commit()

    async def cancel(self, batch_id: str):
        async with self._db() as db:
            async with db.execute("SELECT 1 FROM batches WHERE id=?", (batch_id,)) as cur:
                if not await cur.fetchone(): raise KeyError("Batch not found.")
            await db.execute("DELETE FROM routing_wait WHERE batch_id=?",(batch_id,))
            await db.execute("UPDATE batches SET status='cancelled',updated_at=CURRENT_TIMESTAMP WHERE id=?", (batch_id,))
            await db.execute("UPDATE documents SET status='cancelled' WHERE batch_id=? AND status='queued'", (batch_id,))
            await db.commit()

    async def resume_batch(self, batch_id: str, budget=None, acknowledge_quota: bool = False):
        async with self._db() as db:
            async with db.execute("SELECT status,quota_policy FROM batches WHERE id=?", (batch_id,)) as cur:
                batch=await cur.fetchone()
                if not batch:
                    raise KeyError("Batch not found.")
            if batch["status"]=="paused_quota" and not acknowledge_quota:
                pool_rows = await db.execute_fetchall("SELECT models FROM project_batches WHERE batch_id=?", (batch_id,))
                pool = json.loads(pool_rows[0][0]) if pool_rows and pool_rows[0][0] else None
                if not await self._available_models(db=db, pool=pool):
                    raise ValueError("No configured provider is available. Confirm quota resume with acknowledge_quota=true.")
            if budget is not None and batch["status"] in ("paused","paused_quota"):
                await db.execute("UPDATE project_batches SET budget=? WHERE batch_id=? AND budget<?",(budget,batch_id,budget))
            target="queued" if batch["status"] in ("paused","paused_quota") else "cancelled"
            async with db.execute("SELECT id FROM documents WHERE batch_id=? AND status=? ORDER BY position", (batch_id,target)) as cur:
                ids=[r[0] for r in await cur.fetchall()]
            if ids or batch["status"] in ("paused","paused_quota","cancelled"):
                await db.execute("UPDATE batches SET status='processing',paused_reason=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=?", (batch_id,))
            await db.execute("DELETE FROM routing_wait WHERE batch_id=?", (batch_id,))
            await db.execute("UPDATE documents SET status='queued',error=NULL WHERE batch_id=? AND status='cancelled'", (batch_id,))
            if batch["status"] in ("paused", "paused_quota"):
                # Pages that ended unresolved because all providers were unavailable are resumable.
                async with db.execute("SELECT id FROM documents WHERE batch_id=? AND status='unresolved' AND error LIKE '%all_providers_unavailable%' ORDER BY position", (batch_id,)) as cur:
                    extra = [r[0] for r in await cur.fetchall()]
                if extra:
                    marks = ",".join("?" for _ in extra)
                    await db.execute(f"UPDATE documents SET status='queued',error=NULL WHERE id IN ({marks})", extra)
                    ids = list(dict.fromkeys([*ids, *extra]))
            await db.commit()
        for item in ids:
            self.queue.put_nowait(item)
        if not ids and batch["status"] in ("paused","paused_quota","cancelled"):
            await self._update_batch_status(batch_id)
        return {"queued":len(ids)}

    async def retry(self, batch_id: str, document_id: str | None = None):
        async with self._db() as db:
            sql = ("SELECT id FROM documents WHERE batch_id=? AND status IN ('failed','unresolved') "
                   "AND batch_id IN (SELECT id FROM batches WHERE status NOT IN ('paused','paused_quota','cancelled','waiting'))")
            args: tuple = (batch_id,)
            if document_id:
                sql += " AND id=?"; args += (document_id,)
            async with db.execute(sql + " ORDER BY position", args) as cur:
                ids=[r[0] for r in await cur.fetchall()]
            if ids:
                placeholders=",".join("?" for _ in ids)
                await db.execute(f"UPDATE documents SET status='queued',error=NULL WHERE id IN ({placeholders})",ids)
                await db.execute("UPDATE batches SET status='processing',updated_at=CURRENT_TIMESTAMP WHERE id=?", (batch_id,))
            await db.commit()
        for item in ids: self.queue.put_nowait(item)
        return {"queued":len(ids)}

    async def _record_rows(self, db, batch_id, spec, include_missing: bool=False):
        """Apply an approved boundary rule without changing the per-page evidence."""
        key=spec.get("adjacent_record_key")
        pending=None
        last_position=None
        documents = await db.execute_fetchall("SELECT id,source_name,page,checksum,status,error FROM documents WHERE batch_id=?", (batch_id,))
        copies = {}
        if spec.get("profile"):
            for checksum, name in await db.execute_fetchall("SELECT checksum,filename FROM duplicate_sources WHERE batch_id=?", (batch_id,)):
                copies.setdefault(checksum,set()).add(name)
        ordered = []
        for did, name, page, checksum, status, error in documents:
            aliases = copies.get(checksum[:64],set()) | {name}
            names = sorted(aliases,key=natural_key)
            # Byte-identical scans use the earliest filename, independent of network arrival.
            ordered.append((names[0],page,checksum,did,status,error))
            if spec.get("duplicate_policy")=="classify" and page in (None,1):
                ordered.extend((alias,page,checksum,None,status,error) for alias in names[1:])
        ordered.sort(key=lambda d:(natural_key(d[0]),d[1] or 0,d[2]))
        records = {}
        async with db.execute("SELECT document_id,record_index,data_json,unresolved FROM records WHERE batch_id=? ORDER BY record_index", (batch_id,)) as cur:
            async for did,index,raw,flag in cur:
                records.setdefault(did,[]).append((index,raw,flag))
        for position,(source,page,checksum,did,status,error) in enumerate(ordered):
            pages=records.get(did,[])
            if did is None and status in ("complete","unresolved"):
                pages=[(0,json.dumps({spec["class_field"]:"Duplicate","_duplicate":True}),False)]
            if include_missing and not pages and status != "excluded":
                if pending:
                    yield pending
                    pending=None
                reason = error or ("No extracted record is available for this image yet."
                                   if status in ("queued","processing") else "No extracted record was returned for this image.")
                placeholder = {"_source_filename": source, "_page": page,
                               "_unresolved_reason": str(reason)}
                yield placeholder, True, source, page
                last_position = position
                continue
            for index,raw,unresolved in pages:
                unresolved = bool(unresolved) or status not in ("complete", "excluded")
                row=json.loads(raw)
                row["_source_filename"]=source
                identifier=row.get(key)
                class_field=spec.get("class_field")
                continuation=spec.get("continuation_type")
                fragment=bool(continuation and row.get(class_field)==continuation)
                adjacent=bool(pending and last_position+1==position and index==0 and not pending[0].get("_duplicate")
                              and not row.get("_duplicate") and not (continuation and pending[0].get(class_field)==continuation))
                same_id=bool(key and pending and identifier is not None and str(identifier).strip() and pending[0].get(key)==identifier)
                prev_has_data=bool(pending) and any(value not in (None,"") for k,value in pending[0].items()
                                                    if not k.startswith("_") and k!=class_field)
                if adjacent and (same_id or (fragment and not key and prev_has_data and not pending[0].get("_unresolved_reason"))):
                    prev, flag, src, num=pending
                    names=[f["name"] for f in spec["fields"] if not fragment or f["name"]!=class_field]
                    if all(prev.get(k) is None or row.get(k) is None or prev[k]==row[k] for k in names):
                        for k in names:
                            if prev.get(k) is None: prev[k]=row.get(k)
                        prev.setdefault("_continuations",[]).append({"source":source,"page":page,
                            "model":row.get("_model"),"provider":row.get("_provider"),"evidence":row.get("_evidence",[])})
                        if unresolved:
                            prev.setdefault("_unresolved_reason",row.get("_unresolved_reason") or "Review this continuation.")
                        pending=(prev,flag or unresolved,src,num)
                        last_position=position
                        continue
                    prev["_unresolved_reason"]="Conflicting values across adjacent records with the same key."
                    pending=(prev,True,src,num)
                    row["_unresolved_reason"]=prev["_unresolved_reason"]
                    unresolved=True
                if fragment and not (adjacent and not prev_has_data):
                    row.setdefault("_unresolved_reason","Continuation has no unambiguous preceding record.")
                    unresolved=True
                if pending:
                    yield pending
                pending=(row,unresolved,source,page)
                last_position=position
        if pending:
            yield pending

    async def results(self, batch_id: str):
        async with self._db() as db:
            async with db.execute("SELECT COALESCE(bs.spec_json,g.spec_json) FROM batches b LEFT JOIN guideline_cache g ON g.id=b.spec_id LEFT JOIN batch_specs bs ON bs.batch_id=b.id WHERE b.id=?",(batch_id,)) as cur:
                entry=await cur.fetchone()
            if not entry: raise KeyError("Batch not found.")
            return [row async for row,_,_,_ in self._record_rows(db,batch_id,json.loads(entry[0]))]

    async def export_workbook(self, batch_id: str, include_issues: bool = True, partial: bool = False) -> bytes:
        from openpyxl import Workbook, load_workbook
        from openpyxl.styles import PatternFill
        async with self._db() as db:
            async with db.execute("SELECT template_path,spec_id,template_json,status,total FROM batches WHERE id=?",(batch_id,)) as cur:
                batch=await cur.fetchone()
            if not batch: raise KeyError("Batch not found.")
            async with db.execute("SELECT COALESCE((SELECT spec_json FROM batch_specs WHERE batch_id=?),(SELECT spec_json FROM guideline_cache WHERE id=?))",(batch_id,batch["spec_id"])) as cur:
                spec=json.loads((await cur.fetchone())[0])
            async with db.execute("SELECT source_name,page,status,error FROM documents WHERE batch_id=? AND status IN ('failed','cancelled') ORDER BY position",(batch_id,)) as cur:
                document_issues=await cur.fetchall()
            if not batch["template_path"]:
                return await self._export_default_workbook(db, batch_id, spec, include_issues, document_issues,
                                                           partial=partial, batch_status=batch["status"], total=batch["total"])
            rows=[entry async for entry in self._record_rows(db,batch_id,spec,include_missing=partial)]
        meta = {"partial": bool(partial), "batch_status": batch["status"], "total_pages": batch["total"],
                "rows": len(rows)}
        if spec.get("profile"):
            from .project_export import render
            spec["sheets"] = json.loads(batch["template_json"])
            data = await asyncio.to_thread(render,Path(batch["template_path"]),spec,rows,self._sanitize_template)
            if partial:
                wb = load_workbook(io.BytesIO(data))
                sheet = wb.create_sheet("__meta")
                for key, value in meta.items():
                    sheet.append([key, value])
                out = io.BytesIO(); wb.save(out); return out.getvalue()
            return data
        wb=load_workbook(batch["template_path"])
        self._sanitize_template(wb)
        template_info=self.template_info_sync(wb)
        field_list=spec["fields"]
        if spec.get("guideline_revision"):
            # New batches have exact, prevalidated bindings. Never rematch during export.
            mappings=[{"field":f["name"],"column":f.get("output_column")} for f in field_list]
        else:
            mappings=suggest_mappings(field_list,template_info)
        sheet_specs=[]
        bindings={f["name"]:f.get("binding") for f in field_list}
        for sheet in template_info["sheets"]:
            ws=wb[sheet["name"]]
            headers=sheet["headers"]
            header_row=sheet["header_row"]
            mapping={h:m["field"] for m in mappings for h in headers if m["column"]==f"{ws.title}!{h}"}
            for header, source_field in list(mapping.items()):
                if bindings.get(source_field)=="@filename": mapping[header]="_source_filename"
                elif bindings.get(source_field)=="@page": mapping[header]="_page"
            for header, key in (("ImageName","_source_filename"),("Source filename","_source_filename"),
                                ("Page","_page"),("AI status","_ai_status")):
                if header in headers:
                    mapping.setdefault(header,key)
            if not mapping:
                continue
            sheet_specs.append((ws,headers,header_row,mapping))
            if not ws.column_dimensions and ws.sheet_format.defaultColWidth is None:
                from openpyxl.utils import get_column_letter
                for col,h in enumerate(headers,1):
                    width=max([len(h),*(len(str(data.get(mapping.get(h)) or "")) for data,_,_,_ in rows)])
                    ws.column_dimensions[get_column_letter(col)].width=min(60,max(12,width+4))
            for row in ws.iter_rows(min_row=header_row+1):
                for cell in row[:len(headers)]:
                    if cell.value is not None: cell.value=None
        if not sheet_specs:
            raise ValueError("No fields are mapped to template columns. Review the field mappings.")
        style_snapshots = []
        for ws, headers, header_row, mapping in sheet_specs:
            style_row = header_row + 1
            style_snapshots.append({col: copy(ws.cell(style_row, col)._style) for col in range(1, len(headers) + 1)})
        for row_offset,(data, unresolved, source, page) in enumerate(rows,1):
            data["_ai_status"]="Unverified" if not unresolved else "Unverified — unresolved values"
            for sheet_index,(ws,headers,header_row,mapping) in enumerate(sheet_specs):
                vals=[]
                for header in headers:
                    source_field=mapping.get(header)
                    if source_field is None:
                        vals.append(None);continue
                    value=data.get(source_field)
                    if value is None and source_field not in ("_source_filename","_page","_ai_status"):
                        field_spec=next((f for f in field_list if f["name"]==source_field),{})
                        value=field_spec.get("missing_value",spec.get("missing_value"))
                    if isinstance(value,(dict,list)):
                        value=json.dumps(value,ensure_ascii=False)
                    vals.append(_excel_value(value))
                target_row=header_row+row_offset
                style_row=header_row+1
                for col,value in enumerate(vals,1):
                    cell=ws.cell(target_row,col,value=value)
                    if batch["template_path"] and target_row!=style_row:
                        cell._style=copy(style_snapshots[sheet_index][col])
                        cell.number_format=ws.cell(style_row,col).number_format
                    if mapping.get(headers[col-1]) == "_source_filename":
                        cell.fill = PatternFill("solid", fgColor="FF0000") if unresolved else PatternFill(fill_type=None)
                if batch["template_path"] and ws.row_dimensions[style_row].height:
                    ws.row_dimensions[target_row].height=ws.row_dimensions[style_row].height
        if include_issues:
            issues=wb.create_sheet("Issues")
            issues.append(["Source filename","Page","Issue","AI status"])
            for col,width in zip("ABCD",(36,10,76,24)):
                issues.column_dimensions[col].width=width
            for data,unresolved,source,page in rows:
                if unresolved:
                    issues.append([_excel_value(source),page,_excel_value(data.get("_unresolved_reason") or "Required information is missing."),"Unverified"])
            for source,page,status,error in document_issues:
                issues.append([_excel_value(source),page,_excel_value(error or f"Document was {status}."),"Unverified"])
        if partial:
            sheet = wb.create_sheet("__meta")
            for key, value in meta.items():
                sheet.append([key, value])
        out=io.BytesIO(); wb.save(out); return out.getvalue()

    async def _export_default_workbook(self, db, batch_id: str, spec: dict[str, Any],
                                       include_issues: bool, document_issues,
                                       partial: bool = False, batch_status: str = "", total: int = 0) -> bytes:
        """Stream database rows into write-only sheets for bounded row-memory use."""
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell
        from openpyxl.styles import PatternFill
        wb = Workbook(write_only=True)
        if partial:
            meta_sheet = wb.create_sheet("__meta")
        data_sheet = wb.create_sheet("Extracted Data")
        fields = [field for field in spec["fields"] if not field.get("skip_output")]
        data_sheet.append([*(_excel_value(f.get("output_column") or f["name"]) for f in fields),
                           "Source filename", "Page", "AI status"])
        issue_sheet = wb.create_sheet("Issues") if include_issues else None
        if issue_sheet:
            issue_sheet.append(["Source filename", "Page", "Issue", "AI status"])
        async for record, unresolved, source, page in self._record_rows(db,batch_id,spec,include_missing=partial):
            values = []
            for field in fields:
                value = record.get(field["name"])
                if value is None:
                    value = field.get("missing_value", spec.get("missing_value"))
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False)
                values.append(_excel_value(value))
            ai_status = "Unverified — unresolved values" if unresolved else "Unverified"
            source_cell = WriteOnlyCell(data_sheet, value=_excel_value(source))
            if unresolved:
                source_cell.fill = PatternFill("solid", fgColor="FF0000")
            data_sheet.append([*values, source_cell, page, ai_status])
            if issue_sheet and unresolved:
                issue_sheet.append([_excel_value(source), page, _excel_value(record.get("_unresolved_reason") or "One or more required fields are missing or illegible."), "Unverified"])
        if issue_sheet:
            for source, page, status, error in document_issues:
                issue_sheet.append([_excel_value(source), page, _excel_value(error or f"Document was {status}."), "Unverified"])
        if partial:
            meta_sheet.append(["partial", True])
            meta_sheet.append(["batch_status", batch_status])
            meta_sheet.append(["total_pages", total])
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()

    @staticmethod
    def template_info_sync(wb):
        result={"sheets":[]}
        for ws in wb.worksheets:
            hrow=next((i for i,row in enumerate(ws.iter_rows(min_row=1,max_row=min(ws.max_row,30)),1) if any(c.value is not None for c in row)),1)
            result["sheets"].append({"name":ws.title,"header_row":hrow,"headers":[str(c.value) if c.value is not None else "" for c in ws[hrow]]})
        return result
