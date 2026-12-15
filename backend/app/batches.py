"""Persistent, disk-backed batch pipeline with restart recovery."""
import asyncio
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
from PIL import Image, ImageSequence, UnidentifiedImageError
from pydantic import ValidationError

from .config import Settings
from .provider import NVIDIAProvider, ProviderError
from .schemas import ExtractionSpec
from .guidelines import inspect_xlsx_guideline

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS guideline_cache (id TEXT PRIMARY KEY, checksum TEXT UNIQUE, spec_json TEXT NOT NULL, source_name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS guideline_sections (checksum TEXT NOT NULL, section_key TEXT NOT NULL, kind TEXT NOT NULL, source_ref TEXT, result_json TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(checksum,section_key));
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
_PROJECT_CUE=re.compile(r"project|projet|proyecto|specification|spec\b|series|s?rie|serie|programme|referential|r?f?rentiel|referentiel|project code",re.I)


def _project_codes(text: str, known: set[str] | None=None) -> list[str]:
    result=set()
    for match in _PROJECT_CODE.findall(text):
        code=match.upper();prefix=re.split(r"[_-]",code)[0]
        if len(prefix)>6 or re.fullmatch(r"[A-Z]\d{5,}",prefix): continue
        if known is None or code in known: result.add(code)
    return sorted(result)


def _discover_project_specs(sections: list[str], filename: str) -> list[str]:
    counts={};sheets={};cued=set()
    filename_codes=set(_project_codes(filename))
    for section in sections:
        for line in section.splitlines():
            codes=_project_codes(line)
            sheet_match=re.match(r"Worksheet: (.*?); row \d+:",line)
            sheet=sheet_match.group(1) if sheet_match else ""
            for code in codes:
                counts[code]=counts.get(code,0)+1;sheets.setdefault(code,set()).add(sheet)
                match=re.search(re.escape(code),line,re.I)
                context=line[max(0,match.start()-32):min(len(line),match.end()+32)] if match else ""
                if _PROJECT_CUE.search(context):cued.add(code)
    discovered={code for code in counts if code in filename_codes or code in cued}
    discovered.update(filename_codes)
    return sorted(discovered)


class BatchService:
    def __init__(self, settings: Settings, provider: NVIDIAProvider):
        self.settings, self.provider = settings, provider
        self.queue: asyncio.Queue[str | None] = asyncio.Queue()
        self.workers: list[asyncio.Task] = []
        self.closing = False
        self._lock = asyncio.Lock()
        self.provider_ready = asyncio.Event()
        self.upload_semaphore=asyncio.Semaphore(settings.concurrent_uploads)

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
            await db.execute("DROP INDEX IF EXISTS documents_checksum_global")
            async with db.execute("PRAGMA table_info(batches)") as cur:
                cols = {r[1] for r in await cur.fetchall()}
            if "uploaded_bytes" not in cols:
                await db.execute("ALTER TABLE batches ADD COLUMN uploaded_bytes INTEGER NOT NULL DEFAULT 0")
            if "external_authorized" not in cols:
                await db.execute("ALTER TABLE batches ADD COLUMN external_authorized INTEGER NOT NULL DEFAULT 0")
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
            selected=saved_settings.get("ai_primary_model","")
            if selected.endswith(":auto"):
                selected_provider=selected.split(":",1)[0]
                defaults={"nvidia":self.settings.nvidia_primary_model,"gemini":self.settings.gemini_model,"groq":self.settings.groq_vision_model}
                if selected_provider in defaults:
                    saved_settings["ai_primary_model"]=f"{selected_provider}:{defaults[selected_provider]}"
                    await db.execute("UPDATE app_settings SET value=? WHERE name='ai_primary_model'",(saved_settings["ai_primary_model"],))
            async with db.execute("SELECT value FROM runtime_flags WHERE name='provider_paused'") as cur:
                paused = await cur.fetchone()
            for name in ("primary_model","fallback_model","ai_primary_model","ai_provider","max_concurrency","requests_per_minute","enable_fallback_model","processing_mode"):
                if name not in saved_settings: continue
                value=saved_settings[name]
                if name in ("max_concurrency","requests_per_minute"): value=int(value)
                elif name=="enable_fallback_model": value=value=="true"
                if name=="primary_model": self.settings.nvidia_primary_model=value
                elif name=="fallback_model": self.settings.nvidia_fallback_model=value
                elif name=="ai_primary_model": self.settings.ai_primary_model=value
                elif name=="ai_provider": self.settings.ai_provider=value
                elif name=="max_concurrency": self.settings.max_concurrency=value
                elif name=="requests_per_minute": self.settings.requests_per_minute=value
                elif name=="enable_fallback_model": self.settings.enable_fallback_model=value
            if hasattr(self.provider,"update_concurrency"):
                self.provider.update_concurrency(self.settings.max_concurrency)
            elif hasattr(self.provider,"_semaphore"):
                self.provider._semaphore=asyncio.Semaphore(max(1,self.settings.max_concurrency))
            self.settings.gemini_requests_per_minute=self.settings.requests_per_minute
            self.settings.groq_requests_per_minute=self.settings.requests_per_minute
            await db.commit()
            async with db.execute("SELECT d.id FROM documents d JOIN batches b ON b.id=d.batch_id WHERE d.status IN ('queued','processing') AND b.status!='cancelled' ORDER BY d.batch_id,d.position") as cur:
                queued = [row[0] for row in await cur.fetchall()]
            await db.execute("UPDATE documents SET status='queued' WHERE status='processing' AND batch_id IN (SELECT id FROM batches WHERE status!='cancelled')")
            await db.commit()
        self.closing = False
        if paused and paused[0] == "1":
            self.provider_ready.clear()
        else:
            self.provider_ready.set()
        self.workers = [asyncio.create_task(self._worker()) for _ in range(max(1, self.settings.worker_concurrency))]
        for item in queued:
            self.queue.put_nowait(item)

    async def close(self):
        self.closing = True
        for task in self.workers:
            task.cancel()
        if self.workers:
            await asyncio.gather(*self.workers, return_exceptions=True)
        async with self._db() as db:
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

    async def interpret_guidelines(self, raw: bytes, filename: str) -> tuple[str, dict[str, Any], bool]:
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
        response = await self.provider.interpret_guidelines(selected_model, text[:100000], images)
        await self._record_usage(response)
        try:
            spec = ExtractionSpec.model_validate_json(response["text"])
        except (ValidationError, ValueError, TypeError):
            raise ValueError("The model returned an invalid guideline specification.") from None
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
        """Interpret a locally stored guideline without retaining the source file in RAM."""
        digest=hashlib.sha256()
        with path.open("rb") as source:
            while chunk:=source.read(1024*1024): digest.update(chunk)
        checksum=hashlib.sha256((self.settings.guideline_interpretation_version+":"+digest.hexdigest()).encode()).hexdigest()
        async with self._db() as db:
            async with db.execute("SELECT id,spec_json FROM guideline_cache WHERE checksum=?",(checksum,)) as cur: cached=await cur.fetchone()
        if cached:
            if progress: await progress("ready",100,"Loaded cached guideline interpretation.")
            return cached[0],json.loads(cached[1]),True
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
                    last_project_by_sheet={};filtered_sections=[]
                    for section in sections:
                        kept=[]
                        for line in section.splitlines():
                            found=_project_codes(line,set(project_ids))
                            sheet_match=re.match(r"Worksheet: (.*?); row \d+:",line)
                            sheet=sheet_match.group(1) if sheet_match else ""
                            if len(found)>1:
                                unresolved_project_sections.append(line[:300]);excluded_project_sections+=1;continue
                            if found: last_project_by_sheet[sheet]=found[0]
                            owner=found[0] if found else last_project_by_sheet.get(sheet)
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
                else: project_ids=[];selected_project=None;unresolved_project_sections=[];excluded_project_sections=0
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
            total=sum(len(part) for part in sections)
            if total>self.settings.max_guideline_text_chars:
                raise ValueError("Guideline text exceeds the configured character limit; split the guideline. No content was discarded.")
            if not total and not images: raise ValueError("No readable text or visual examples were found in the guideline.")
            if progress: await progress("extracting",70,"Local text, tables, formatting and visual placements were extracted; source workbook stays local.")
            # Bound each API call while retaining every section, including long individual rows.
            chunks=[]
            for section in sections:
                lines=section.splitlines() or [section]
                current=[]; chars=0
                for line in lines:
                    while len(line)>8000:
                        if current: chunks.append("\n".join(current)); current=[]; chars=0
                        chunks.append(line[:8000]); line=line[8000:]
                    if chars+len(line)>8000 and current:
                        chunks.append("\n".join(current)); current=[]; chars=0
                    current.append(line); chars+=len(line)
                if current: chunks.append("\n".join(current))
            if not chunks and images: chunks=["Interpret the visual examples as client extraction instructions, preserving visible requirements."]
            partial_specs=[]
            model=self.provider.primary_model() if hasattr(self.provider,"primary_model") else self.settings.nvidia_primary_model
            text_model=self.provider.primary_text_model() if hasattr(self.provider,"primary_text_model") else model
            async def interpret_cached(section_key,kind,source_ref,text,image_data=None,model_override=None):
                async with self._db() as db:
                    async with db.execute("SELECT result_json FROM guideline_sections WHERE checksum=? AND section_key=?",(checksum,section_key)) as cur: row=await cur.fetchone()
                if row: return ExtractionSpec.model_validate_json(row[0]),True
                result=await self.provider.interpret_guidelines(model_override or model,text,image_data)
                await self._record_usage(result)
                try: spec=ExtractionSpec.model_validate_json(result["text"])
                except (ValidationError,ValueError,TypeError): raise ValueError(f"The model returned an invalid specification for {kind} section {source_ref}.") from None
                payload=spec.model_dump_json(exclude_none=True)
                async with self._db() as db:
                    await db.execute("INSERT OR IGNORE INTO guideline_sections(checksum,section_key,kind,source_ref,result_json) VALUES(?,?,?,?,?)",(checksum,section_key,kind,source_ref,payload));await db.commit()
                return spec,False
            completed_text=0; interpreted_sheets=set()
            for index,text in enumerate(chunks):
                key=hashlib.sha256(("text:"+text).encode("utf-8")).hexdigest()
                spec,was_cached=await interpret_cached(key,"text",f"section {index+1}",text,model_override=text_model)
                partial_specs.append(spec);completed_text+=1
                if "coverage" in metadata:
                    interpreted_sheets.update(sheet for sheet in metadata["worksheets_with_text"] if f"Worksheet: {sheet};" in text)
                    metadata["coverage"]["worksheets_interpreted"]=len(interpreted_sheets)
                if progress: await progress("extracting",70+int(12*completed_text/max(1,len(chunks))),f"Text sections completed: {completed_text}/{len(chunks)}; {('reused cached' if was_cached else 'saved')} section result.")
            if images and progress: await progress("visual_interpretation",82,f"Analyzing {len(images)} unique embedded image(s) across {inspection.visual_placements} placements using one configured vision model.")
            vision_sem=asyncio.Semaphore(self.settings.guideline_vision_concurrency)
            completed_visuals=0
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
                            spec,was_cached=await interpret_cached(key,"visual",visual.filename,context,[(raw,visual.mime)])
                        visual_specs[visual_index]=spec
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
            for spec in partial_specs:
                multiple=multiple or spec.multiple_records_per_image; nested=nested or spec.nested_and_repeating
                if spec.missing_value is not None and missing is not None and spec.missing_value!=missing: conflicts.append("Conflicting missing-value rules were found across guideline sections.")
                elif spec.missing_value is not None: missing=spec.missing_value
                if spec.language_policy and spec.language_policy not in languages: languages.append(spec.language_policy)
                for field in spec.fields:
                    key=field.name.casefold().strip()
                    if key in fields and fields[key].model_dump(exclude_none=True)!=field.model_dump(exclude_none=True):
                        conflicts.append(f"Field '{field.name}' has differing definitions in separate sections.")
                        old=fields[key]
                        if field.description and field.description not in (old.description or ""):
                            old.description=(old.description+"; "+field.description) if old.description else field.description
                        old.required=old.required or field.required
                    else: fields[key]=field
                rules.extend(rule for rule in spec.rules if rule not in rules)
            if not fields: raise ValueError("The guideline did not define any extraction fields.")
            merged=ExtractionSpec(fields=list(fields.values()),rules=rules,multiple_records_per_image=multiple,
                                  nested_and_repeating=nested,missing_value=missing,
                                  language_policy="; ".join(languages) or None)
            spec_json=merged.model_dump(mode="json",exclude_none=True)
            coverage=metadata.setdefault("coverage",{})
            coverage["conflicts"]=list(dict.fromkeys(conflicts))
            excluded_unique=len({item.get("media") for item in coverage.get("images_excluded",[])})
            coverage["complete"]=not conflicts and not coverage.get("unresolved_visuals") and not coverage.get("unresolved_project_sections") and coverage.get("images_analyzed",0)+excluded_unique>=coverage.get("unique_images_discovered",0)
            spec_json.update(metadata); spec_json["ambiguities"]=list(dict.fromkeys(conflicts)); spec_json["json_schema"]=merged.json_schema()
            spec_id=str(uuid.uuid4())
            async with self._db() as db:
                await db.execute("INSERT OR IGNORE INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)",(spec_id,checksum,json.dumps(spec_json,ensure_ascii=False),Path(filename).name))
                async with db.execute("SELECT id,spec_json FROM guideline_cache WHERE checksum=?",(checksum,)) as cur: cached=await cur.fetchone()
                await db.commit()
            if progress: await progress("ready",100,"Guideline is ready for inline schema review.")
            return cached[0],json.loads(cached[1]),False
        finally:
            shutil.rmtree(work,ignore_errors=True)

    async def template_info(self, raw: bytes, name: str) -> dict[str, Any]:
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
            for row in ws.iter_rows():
                for cell in row:
                    if cell.data_type == "f":
                        raise ValueError("Templates containing formulas are not accepted for security.")
                    if cell.hyperlink:
                        cell.hyperlink = None

    async def create_batch(self, spec_id: str, files, template=None, external_authorized: bool = False) -> dict[str, Any]:
        if not external_authorized:
            raise ValueError("Confirm that documents are public or synthetic and permitted for the selected provider before processing.")
        async with self._db() as db:
            async with db.execute("SELECT id FROM guideline_cache WHERE id=?", (spec_id,)) as cur:
                if not await cur.fetchone():
                    raise ValueError("Unknown or expired guideline specification.")
        batch_id = str(uuid.uuid4())
        batch_dir = self.settings.storage_dir / "batches" / batch_id
        batch_dir.mkdir(parents=True, exist_ok=True)
        template_path, template_json = None, None
        if template:
            name = Path(template.filename or "template.xlsx").name
            raw = await template.read(self.settings.max_template_mb*1024*1024+1)
            if len(raw)>self.settings.max_template_mb*1024*1024: raise ValueError(f"Template exceeds {self.settings.max_template_mb} MB.")
            template_json = await self.template_info(raw, name)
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
            await db.executemany("INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,page,position,status) VALUES(?,?,?,?,?,?,?,'queued')",
                                 [(i, batch_id, n, p, h, page, pos) for i,n,p,h,page,pos in accepted])
            await db.commit()
        async with self._lock:
            for item in accepted:
                self.queue.put_nowait(item[0])
        suggestions = []
        if template_json:
            async with self._db() as db:
                async with db.execute("SELECT spec_json FROM guideline_cache WHERE id=?", (spec_id,)) as cur:
                    spec = json.loads((await cur.fetchone())[0])
            headers = template_json["sheets"][0]["headers"]
            for field in spec["fields"]:
                target = field.get("output_column")
                if not target:
                    for sheet in template_json["sheets"]:
                        target = next((f"{sheet['name']}!{h}" for h in sheet["headers"] if h and h.casefold().replace(" ", "_") == field["name"].casefold().replace(" ", "_")), None)
                        if target: break
                if target:
                    suggestions.append({"field": field["name"], "column": target})
        return {"batch_id": batch_id, "documents": len(accepted), "duplicates_skipped": duplicate_names,
                "template": template_json, "suggested_mappings": suggestions, "status": "queued"}

    async def initialize_batch(self, spec_id: str, template=None, external_authorized: bool = False) -> dict[str, Any]:
        if not external_authorized:
            raise ValueError("Confirm that documents are public or synthetic and permitted for the selected provider before processing.")
        async with self._db() as db:
            async with db.execute("SELECT id FROM guideline_cache WHERE id=?", (spec_id,)) as cur:
                if not await cur.fetchone():
                    raise ValueError("Unknown or expired guideline specification.")
        batch_id = str(uuid.uuid4())
        folder = self.settings.storage_dir / "batches" / batch_id
        folder.mkdir(parents=True, exist_ok=True)
        template_path = template_info = None
        if template:
            name = Path(template.filename or "template.xlsx").name
            raw = await template.read(self.settings.max_template_mb * 1024 * 1024 + 1)
            if len(raw) > self.settings.max_template_mb * 1024 * 1024:
                raise ValueError(f"Template exceeds {self.settings.max_template_mb} MB.")
            template_info = await self.template_info(raw, name)
            template_path = folder / "template.xlsx"
            template_path.write_bytes(raw)
        async with self._db() as db:
            await db.execute("INSERT INTO batches(id,spec_id,template_path,template_json,status,total,external_authorized) VALUES(?,?,?,?,?,0,1)",
                             (batch_id, spec_id, str(template_path) if template_path else None,
                              json.dumps(template_info, ensure_ascii=False) if template_info else None, "queued"))
            await db.commit()
        return {"batch_id": batch_id, "template": template_info, "status": "ready_for_upload"}

    async def uploaded_checksums(self, batch_id: str) -> list[str]:
        async with self._db() as db:
            async with db.execute("SELECT DISTINCT substr(checksum,1,64) FROM documents WHERE batch_id=?", (batch_id,)) as cur:
                return [row[0] for row in await cur.fetchall()]

    async def add_upload(self, batch_id: str, upload) -> dict[str, Any]:
        async with self.upload_semaphore:
            return await self._add_upload(batch_id,upload)

    async def _add_upload(self, batch_id: str, upload) -> dict[str, Any]:
        async with self._db() as db:
            async with db.execute("SELECT status,uploaded_bytes FROM batches WHERE id=?", (batch_id,)) as cur:
                batch = await cur.fetchone()
            if not batch:
                raise ValueError("Batch not found.")
            if batch["status"] == "cancelled":
                raise ValueError("Cancelled batch must be resumed before uploading more files.")
            async with db.execute("SELECT COUNT(*) FROM documents WHERE batch_id=?", (batch_id,)) as cur:
                count = (await cur.fetchone())[0]
        if count >= self.settings.max_batch_files:
            raise ValueError(f"Batch exceeds the {self.settings.max_batch_files} page/image limit.")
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
            if await self._is_duplicate_source(batch_id, checksum):
                dest.unlink(missing_ok=True)
                return {"source": safe_name, "status": "duplicate_skipped", "checksum": checksum}
            try:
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
                        if current_count+len(entries)>self.settings.max_batch_files:
                            raise ValueError(f"Batch exceeds the {self.settings.max_batch_files} page/image limit.")
                        entries=[entry[:6]+(max_position+n+1,) for n,entry in enumerate(entries)]
                        await db.executemany("INSERT INTO documents(id,batch_id,source_name,storage_path,checksum,page,position,status) VALUES(?,?,?,?,?,?,?,'queued')", entries)
                        await db.execute("UPDATE batches SET total=total+?,uploaded_bytes=uploaded_bytes+?,status='processing',updated_at=CURRENT_TIMESTAMP WHERE id=?", (len(entries), size, batch_id))
                        await db.commit()
                except sqlite3.IntegrityError:
                    dest.unlink(missing_ok=True)
                    for extra in folder.glob(f"{dest.stem}-page-*"):
                        extra.unlink(missing_ok=True)
                    return {"source":safe_name,"status":"duplicate_skipped","checksum":checksum}
                for entry in entries:
                    self.queue.put_nowait(entry[0])
            return {"source": safe_name, "status": "queued", "documents": len(entries), "checksum": checksum}
        except Exception:
            dest.unlink(missing_ok=True)
            for extra in folder.glob(f"{dest.stem}-page-*"):
                extra.unlink(missing_ok=True)
            raise

    async def _is_duplicate_source(self, batch_id: str, checksum: str) -> bool:
        async with self._db() as db:
            async with db.execute("SELECT 1 FROM documents WHERE batch_id=? AND (checksum=? OR checksum LIKE ?) LIMIT 1", (batch_id, checksum, checksum + ":%")) as cur:
                return await cur.fetchone() is not None

    def _expand_source(self, path: Path, ext: str, batch_dir: Path):
        if ext == ".pdf":
            import fitz
            results = []
            with fitz.open(path) as pdf:
                if pdf.page_count > self.settings.max_batch_files:
                    raise ValueError("PDF page count exceeds the configured batch document limit.")
                for index, page in enumerate(pdf, 1):
                    rect = page.rect
                    if rect.width * 2 > self.settings.image_max_dimension or rect.height * 2 > self.settings.image_max_dimension or rect.width * rect.height * 4 > self.settings.image_max_pixels:
                        raise ValueError("PDF page dimensions exceed configured safety limits.")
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
                    frame.convert("RGB").save(target, format="PNG")
                    results.append((index, target))
            return results
        try:
            with Image.open(path) as im:
                im.verify()
        except (UnidentifiedImageError, OSError):
            path.unlink(missing_ok=True)
            raise ValueError(f"Invalid image: {path.name}") from None
        return [(None, path)]

    async def _worker(self):
        while True:
            await self.provider_ready.wait()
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
            if field.required and value is None:
                return True
            if isinstance(value, dict):
                return any(missing(child, value.get(child.name)) for child in field.properties)
            if isinstance(value, list) and field.items:
                return any(missing(field.items, item) for item in value)
            return False
        return any(missing(field, record.get(field.name)) for field in fields)

    async def process_document(self, document_id: str):
        async with self._db() as db:
            async with db.execute("SELECT d.*,b.spec_id,b.status AS batch_status,b.external_authorized,g.spec_json FROM documents d JOIN batches b ON b.id=d.batch_id JOIN guideline_cache g ON g.id=b.spec_id WHERE d.id=?", (document_id,)) as cur:
                doc = await cur.fetchone()
                if not doc or doc["batch_status"] == "cancelled":
                    return
                if not doc["external_authorized"]:
                    await db.execute("UPDATE documents SET status='failed',error='External processing consent was not recorded.' WHERE id=?", (document_id,))
                    await db.commit()
                    return
            cur = await db.execute("UPDATE documents SET status='processing',attempts=attempts+1,error=NULL,started_at=COALESCE(started_at,CURRENT_TIMESTAMP),completed_at=NULL WHERE id=? AND status='queued'", (document_id,))
            if cur.rowcount != 1:
                return
            await db.commit()
        try:
            spec = json.loads(doc["spec_json"])
            source_base=Path(doc["source_name"]).name.casefold()
            for exclusion in spec.get("exclusion_lists",[]):
                for raw_prefix in exclusion.get("values",[]):
                    prefix=str(raw_prefix).strip().casefold()
                    if not prefix: continue
                    if exclusion.get("leading_zero_policy")=="strip" and prefix.isdigit():
                        name_digits="".join(re.findall(r"\d",source_base))
                        matched=name_digits.lstrip("0").startswith(prefix.lstrip("0"))
                    else: matched=source_base.startswith(prefix)
                    if matched:
                        async with self._db() as db:
                            await db.execute("UPDATE documents SET status='excluded',error=NULL,completed_at=CURRENT_TIMESTAMP WHERE id=?",(document_id,));await db.commit()
                        return
            image, mime = await asyncio.to_thread(self._image_bytes, Path(doc["storage_path"]))
            primary_model=self.provider.primary_model() if hasattr(self.provider,"primary_model") else self.settings.nvidia_primary_model
            fallback_model=self.settings.nvidia_fallback_model
            selected_model=primary_model
            spec_model=ExtractionSpec.model_validate({k:v for k,v in spec.items() if k != "json_schema"})

            def validated_records(response):
                parsed=json.loads(response["text"])
                found=parsed["records"]
                if not isinstance(found,list) or not found: raise ValueError("No records")
                validator=spec_model.validator()
                for record in found:
                    validator.model_validate(record)
                    if self._required_missing(spec_model.fields,record): raise ValueError("Required field unresolved")
                return found

            try:
                result=await self.provider.extract_spec(primary_model,image,mime,spec)
            except ProviderError as primary_error:
                # Never cross-route quota, rate-limit, authentication or access-denied failures.
                if (not self.settings.enable_fallback_model or primary_error.quota_exhausted or
                    primary_error.status_code in (401,403,402,404,429)):
                    raise
                result=await self.provider.extract_spec(fallback_model,image,mime,spec)
                selected_model=fallback_model
            await self._record_usage(result)
            unresolved=False
            try:
                records=validated_records(result)
            except (ValueError,ValidationError,TypeError,KeyError,json.JSONDecodeError):
                try:
                    if not self.settings.enable_fallback_model or fallback_model==selected_model:
                        raise RuntimeError("Fallback is disabled.")
                    fallback=await self.provider.extract_spec(fallback_model,image,mime,spec)
                    await self._record_usage(fallback)
                    records=validated_records(fallback)
                    result=fallback
                    selected_model=fallback_model
                except ProviderError:
                    raise
                except Exception:
                    records=[{f.name:None for f in spec_model.fields}]
                    records[0]["_evidence"]=[]
                    records[0]["_unresolved_reason"]="Primary extraction was invalid; fallback was disabled or did not produce valid structured data."
                    unresolved=True
            if not isinstance(records, list) or not records:
                records = [{f.name: None for f in spec_model.fields}]
                records[0]["_evidence"] = []
                records[0]["_unresolved_reason"] = "The model returned no document records."
                unresolved = True
            has_unresolved = unresolved
            rows_to_store = []
            for n, record in enumerate(records):
                record["_source_filename"] = doc["source_name"]
                record["_page"] = doc["page"]
                record["_provider"] = result.get("provider")
                record["_model"] = result.get("model") or selected_model
                row_unresolved = unresolved or self._required_missing(spec_model.fields, record)
                has_unresolved = has_unresolved or row_unresolved
                rows_to_store.append((doc["batch_id"], document_id, n,
                                      json.dumps(record, ensure_ascii=False), int(row_unresolved)))
            async with self._db() as db:
                await db.executemany(
                    "INSERT OR REPLACE INTO records(batch_id,document_id,record_index,data_json,unresolved) VALUES(?,?,?,?,?)",
                    rows_to_store,
                )
                await db.execute("DELETE FROM records WHERE document_id=? AND record_index>=?", (document_id, len(records)))
                await db.execute("UPDATE documents SET status=?,completed_at=CURRENT_TIMESTAMP WHERE id=?", ("unresolved" if has_unresolved else "complete", document_id))
                await db.commit()
        except Exception as exc:
            async with self._db() as db:
                await db.execute("UPDATE documents SET status='failed',error=?,completed_at=CURRENT_TIMESTAMP WHERE id=?", (str(exc)[:500], document_id))
                if isinstance(exc, ProviderError) and exc.quota_exhausted:
                    self.provider_ready.clear()
                    await db.execute("INSERT INTO runtime_flags(name,value) VALUES('provider_paused','1') ON CONFLICT(name) DO UPDATE SET value='1'")
                await db.commit()
        await self._update_batch_status(doc["batch_id"])

    async def provider_paused(self) -> bool:
        return not self.provider_ready.is_set()

    async def resume_provider(self):
        async with self._db() as db:
            await db.execute("INSERT INTO runtime_flags(name,value) VALUES('provider_paused','0') ON CONFLICT(name) DO UPDATE SET value='0'")
            async with db.execute("SELECT id FROM documents WHERE status='failed' AND (error LIKE '%quota or credits are exhausted%' OR error LIKE '%rate limit retries exhausted%') ORDER BY batch_id,position") as cur:
                ids=[r[0] for r in await cur.fetchall()]
            if ids:
                marks=",".join("?" for _ in ids)
                await db.execute(f"UPDATE documents SET status='queued',error=NULL WHERE id IN ({marks})",ids)
                await db.execute(f"UPDATE batches SET status='processing',updated_at=CURRENT_TIMESTAMP WHERE id IN (SELECT batch_id FROM documents WHERE id IN ({marks}))",ids)
            await db.commit()
        self.provider_ready.set()
        for document_id in ids:
            self.queue.put_nowait(document_id)
        return {"resumed_documents":len(ids)}

    def _image_bytes(self, path: Path):
        with Image.open(path) as im:
            w, h = im.size
            if w > self.settings.image_max_dimension or h > self.settings.image_max_dimension or w*h > self.settings.image_max_pixels:
                raise ValueError("Image dimensions exceed configured safety limits.")
            im.load()
            # Lossless encoding reduces upload bytes without shrinking or blurring archival text.
            out = io.BytesIO(); im.convert("RGB").save(out, format="PNG", optimize=True)
        return out.getvalue(), "image/png"

    async def _update_batch_status(self, batch_id: str):
        async with self._db() as db:
            async with db.execute("SELECT status,COUNT(*) FROM documents WHERE batch_id=? GROUP BY status", (batch_id,)) as cur:
                counts = dict(await cur.fetchall())
            remaining = sum(v for k,v in counts.items() if k in ("queued", "processing"))
            status = "processing" if remaining else ("partial" if counts.get("failed") else "complete")
            await db.execute("UPDATE batches SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND status!='cancelled'", (status,batch_id))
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
            async with db.execute("SELECT MIN(started_at) FROM documents WHERE batch_id=? AND started_at IS NOT NULL",(batch_id,)) as cur:
                first_start=(await cur.fetchone())[0]
        normalized={key:int(counts.get(key,0)) for key in ("queued","processing","complete","failed","unresolved","cancelled","excluded")}
        elapsed=0.0
        if first_start:
            try:
                started=datetime.fromisoformat(first_start.replace(" ","T").replace("Z","+00:00"))
                if started.tzinfo is None: started=started.replace(tzinfo=timezone.utc)
                elapsed=max(0.0,(datetime.now(timezone.utc)-started).total_seconds())
            except ValueError: pass
        throughput=(normalized["complete"]+normalized["unresolved"]+normalized["excluded"])/(elapsed/60) if elapsed>0 else 0.0
        remaining=normalized["queued"]+normalized["processing"]
        eta=(remaining/(throughput/60)) if throughput>0 and remaining else (0.0 if remaining==0 else None)
        return {"batch_id":batch["id"],"status":batch["status"],"total":batch["total"],"uploaded_bytes":batch["uploaded_bytes"],
                "created_at":batch["created_at"],"counts":normalized,"documents":docs,"elapsed_seconds":round(elapsed),
                "throughput_per_minute":round(throughput,2),"eta_seconds":round(eta) if eta is not None else None}

    async def history(self, limit: int=30) -> list[dict[str,Any]]:
        async with self._db() as db:
            async with db.execute("""SELECT b.id,b.status,b.total,b.created_at,b.updated_at,
                SUM(CASE WHEN d.status='queued' THEN 1 ELSE 0 END) queued,
                SUM(CASE WHEN d.status='processing' THEN 1 ELSE 0 END) processing,
                SUM(CASE WHEN d.status='complete' THEN 1 ELSE 0 END) complete,
                SUM(CASE WHEN d.status='failed' THEN 1 ELSE 0 END) failed,
                SUM(CASE WHEN d.status='unresolved' THEN 1 ELSE 0 END) unresolved,
                SUM(CASE WHEN d.status='excluded' THEN 1 ELSE 0 END) excluded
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
            async with db.execute("SELECT 1 FROM batches WHERE id=?",(batch_id,)) as cur:
                if not await cur.fetchone(): raise KeyError("Batch not found.")
            async with db.execute("SELECT r.data_json,d.source_name,d.page FROM records r JOIN documents d ON d.id=r.document_id WHERE r.batch_id=? AND r.unresolved=1 ORDER BY d.position,r.record_index",(batch_id,)) as cur:
                unresolved=await cur.fetchall()
            async with db.execute("SELECT source_name,page,status,error FROM documents WHERE batch_id=? AND status IN ('failed','cancelled') ORDER BY position",(batch_id,)) as cur:
                failures=await cur.fetchall()
        stream=io.StringIO(newline="");writer=csv.writer(stream);writer.writerow(["Source filename","Page","Issue","Unverified record"])
        for raw,source,page in unresolved:
            data=json.loads(raw);issue=data.get("_unresolved_reason") or "Required information is missing or illegible."
            writer.writerow([source,page,issue,json.dumps(data,ensure_ascii=False)])
        for source,page,status,error in failures:
            writer.writerow([source,page,error or f"Document {status}.",""])
        return ("\ufeff"+stream.getvalue()).encode("utf-8")

    async def runtime_settings(self)->dict[str,str]:
        async with self._db() as db:
            async with db.execute("SELECT name,value FROM app_settings") as cur:
                return {row[0]:row[1] for row in await cur.fetchall()}

    async def save_runtime_settings(self,values:dict[str,str]):
        async with self._db() as db:
            await db.executemany("INSERT INTO app_settings(name,value) VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",values.items())
            await db.commit()

    async def cancel(self, batch_id: str):
        async with self._db() as db:
            async with db.execute("SELECT 1 FROM batches WHERE id=?", (batch_id,)) as cur:
                if not await cur.fetchone(): raise KeyError("Batch not found.")
            await db.execute("UPDATE batches SET status='cancelled',updated_at=CURRENT_TIMESTAMP WHERE id=?", (batch_id,))
            await db.execute("UPDATE documents SET status='cancelled' WHERE batch_id=? AND status='queued'", (batch_id,))
            await db.commit()

    async def resume_batch(self, batch_id: str):
        async with self._db() as db:
            async with db.execute("SELECT status FROM batches WHERE id=?", (batch_id,)) as cur:
                batch=await cur.fetchone()
                if not batch:
                    raise KeyError("Batch not found.")
            async with db.execute("SELECT id FROM documents WHERE batch_id=? AND status='cancelled' ORDER BY position", (batch_id,)) as cur:
                ids=[r[0] for r in await cur.fetchall()]
            if ids or batch["status"] == "cancelled":
                await db.execute("UPDATE batches SET status='processing',updated_at=CURRENT_TIMESTAMP WHERE id=?", (batch_id,))
            await db.execute("UPDATE documents SET status='queued',error=NULL WHERE batch_id=? AND status='cancelled'", (batch_id,))
            await db.commit()
        for item in ids:
            self.queue.put_nowait(item)
        return {"queued":len(ids)}

    async def retry(self, batch_id: str, document_id: str | None = None):
        async with self._db() as db:
            sql = "SELECT id FROM documents WHERE batch_id=? AND status IN ('failed','unresolved','cancelled')"
            args: tuple = (batch_id,)
            if document_id:
                sql += " AND id=?"; args += (document_id,)
            async with db.execute(sql + " ORDER BY position", args) as cur:
                ids=[r[0] for r in await cur.fetchall()]
            if ids:
                placeholders=",".join("?" for _ in ids)
                await db.execute(f"UPDATE documents SET status='queued',error=NULL WHERE id IN ({placeholders})",ids)
            await db.execute("UPDATE batches SET status='processing',updated_at=CURRENT_TIMESTAMP WHERE id=?", (batch_id,)); await db.commit()
        for item in ids: self.queue.put_nowait(item)
        return {"queued":len(ids)}

    async def results(self, batch_id: str):
        async with self._db() as db:
            async with db.execute("SELECT r.data_json FROM records r JOIN documents d ON d.id=r.document_id WHERE r.batch_id=? ORDER BY d.position,r.record_index",(batch_id,)) as cur:
                return [json.loads(row[0]) for row in await cur.fetchall()]

    async def export_workbook(self, batch_id: str, include_issues: bool = True) -> bytes:
        from openpyxl import Workbook, load_workbook
        async with self._db() as db:
            async with db.execute("SELECT template_path,spec_id FROM batches WHERE id=?",(batch_id,)) as cur:
                batch=await cur.fetchone()
            if not batch: raise KeyError("Batch not found.")
            async with db.execute("SELECT spec_json FROM guideline_cache WHERE id=?",(batch["spec_id"],)) as cur:
                spec=json.loads((await cur.fetchone())[0])
            async with db.execute("SELECT source_name,page,status,error FROM documents WHERE batch_id=? AND status IN ('failed','cancelled') ORDER BY position",(batch_id,)) as cur:
                document_issues=await cur.fetchall()
            if not batch["template_path"]:
                return await self._export_default_workbook(db, batch_id, spec, include_issues, document_issues)
            async with db.execute("SELECT r.data_json,r.unresolved,d.source_name,d.page FROM records r JOIN documents d ON d.id=r.document_id WHERE r.batch_id=? ORDER BY d.position,r.record_index",(batch_id,)) as cur:
                rows=[(json.loads(r[0]),r[1],r[2],r[3]) for r in await cur.fetchall()]
        if batch["template_path"]:
            wb=load_workbook(batch["template_path"])
            self._sanitize_template(wb)
            template_info=self.template_info_sync(wb)
            sheet_specs=[(wb[s["name"]],s["headers"],s["header_row"]) for s in template_info["sheets"]]
            # Keep the original template untouched; clear example/body values in
            # this export copy while retaining row styles and exact headers.
            for ws,headers,header_row in sheet_specs:
                for row in ws.iter_rows(min_row=header_row+1):
                    for cell in row[:len(headers)]:
                        if cell.value is not None: cell.value=None
        else:
            wb=Workbook(); ws=wb.active; ws.title="Extracted Data"
            headers=[f.get("output_column") or f["name"] for f in spec["fields"]]
            headers.extend(["Source filename","Page","AI status"])
            ws.append(headers)
            sheet_specs=[(ws,headers,1)]
        field_list=spec["fields"]
        for data, unresolved, source, page in rows:
            data["_ai_status"]="Unverified" if not unresolved else "Unverified — unresolved values"
            for sheet_index,(ws,headers,header_row) in enumerate(sheet_specs):
                mapping={}
                for field in field_list:
                    explicit=field.get("output_column")
                    if explicit:
                        if "!" in explicit:
                            target_sheet,target_header=explicit.split("!",1)
                            if target_sheet==ws.title and target_header in headers:
                                mapping[target_header]=field["name"]
                        elif explicit in headers and next((w.title for w,h,_ in sheet_specs if explicit in h),None)==ws.title:
                            mapping[explicit]=field["name"]
                    else:
                        target=next((h for h in headers if h and h.casefold().replace(" ","_")==field["name"].casefold().replace(" ","_")),None)
                        if target: mapping[target]=field["name"]
                if sheet_index==0:
                    mapping.update({"Source filename":"_source_filename","Page":"_page","AI status":"_ai_status"})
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
                    if isinstance(value,str) and value.startswith(("=","+","-","@")):
                        value="'"+value
                    vals.append(value)
                if not any(v is not None for v in vals):
                    continue
                target_row=next((r for r in range(header_row+1,ws.max_row+2) if all(ws.cell(r,c).value is None for c in range(1,max(1,len(headers))+1))),ws.max_row+1)
                style_row=header_row+1
                for col,value in enumerate(vals,1):
                    cell=ws.cell(target_row,col,value=value)
                    if batch["template_path"] and target_row!=style_row and ws.cell(style_row,col).has_style:
                        from copy import copy
                        cell._style=copy(ws.cell(style_row,col)._style)
                        cell.number_format=ws.cell(style_row,col).number_format
                if batch["template_path"] and ws.row_dimensions[style_row].height:
                    ws.row_dimensions[target_row].height=ws.row_dimensions[style_row].height
        if include_issues:
            if "Issues" in wb.sheetnames:
                del wb["Issues"]
            issues=wb.create_sheet("Issues")
            issues.append(["Source filename","Page","Issue","AI status"])
            for data,unresolved,source,page in rows:
                if unresolved:
                    issues.append([source,page,"One or more required fields are missing or illegible.","Unverified"])
            for source,page,status,error in document_issues:
                issues.append([source,page,error or f"Document was {status}.","Unverified"])
        out=io.BytesIO(); wb.save(out); return out.getvalue()

    async def _export_default_workbook(self, db, batch_id: str, spec: dict[str, Any],
                                       include_issues: bool, document_issues) -> bytes:
        """Stream database rows into write-only sheets for bounded row-memory use."""
        from openpyxl import Workbook
        wb = Workbook(write_only=True)
        data_sheet = wb.create_sheet("Extracted Data")
        fields = spec["fields"]
        data_sheet.append([*(f.get("output_column") or f["name"] for f in fields),
                           "Source filename", "Page", "AI status"])
        issue_sheet = wb.create_sheet("Issues") if include_issues else None
        if issue_sheet:
            issue_sheet.append(["Source filename", "Page", "Issue", "AI status"])
        async with db.execute(
            "SELECT r.data_json,r.unresolved,d.source_name,d.page "
            "FROM records r JOIN documents d ON d.id=r.document_id "
            "WHERE r.batch_id=? ORDER BY d.position,r.record_index", (batch_id,)
        ) as cur:
            async for raw, unresolved, source, page in cur:
                record = json.loads(raw)
                values = []
                for field in fields:
                    value = record.get(field["name"])
                    if value is None:
                        value = field.get("missing_value", spec.get("missing_value"))
                    if isinstance(value, (dict, list)):
                        value = json.dumps(value, ensure_ascii=False)
                    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
                        value = "'" + value
                    values.append(value)
                ai_status = "Unverified — unresolved values" if unresolved else "Unverified"
                data_sheet.append([*values, source, page, ai_status])
                if issue_sheet and unresolved:
                    issue_sheet.append([source, page, "One or more required fields are missing or illegible.", "Unverified"])
        if issue_sheet:
            for source, page, status, error in document_issues:
                issue_sheet.append([source, page, error or f"Document was {status}.", "Unverified"])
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
