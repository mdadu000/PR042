"""Versioned local project profiles. Approved versions and batch snapshots are immutable."""
import asyncio
import hashlib
import json
import re
import shutil
import uuid
import zipfile
from pathlib import Path
from openpyxl.utils import get_column_letter
from typing import Literal

from pydantic import BaseModel, Field

from .compiler import (VERSION, compile_guide, inspect_reference, inspect_source, norm,
                       suggest_columns, unique)
from .rules import RULES_VERSION, build_rule_table, enforce_record
from . import p14_042
from .documents import GUIDELINE_FORMATS
from .schemas import ExtractionSpec

PROJECT_SQL = """
CREATE TABLE IF NOT EXISTS project_versions(
 project_id TEXT, version INTEGER, name TEXT NOT NULL, status TEXT NOT NULL, fingerprint TEXT NOT NULL,
 profile_json TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(project_id,version));
CREATE TABLE IF NOT EXISTS project_version_history(project_id TEXT PRIMARY KEY, last_deleted INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS project_batches(
 batch_id TEXT PRIMARY KEY, project_id TEXT, version INTEGER, budget INTEGER, models TEXT, series TEXT);
CREATE TABLE IF NOT EXISTS requests(
 id INTEGER PRIMARY KEY, batch_id TEXT, document_id TEXT, model TEXT, state TEXT, http INTEGER,
 prompt_tokens INTEGER, completion_tokens INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS request_batch ON requests(batch_id);
CREATE TABLE IF NOT EXISTS cooldowns(provider TEXT PRIMARY KEY, until REAL NOT NULL, strikes INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS duplicate_sources(
 batch_id TEXT, checksum TEXT, filename TEXT, PRIMARY KEY(batch_id, checksum, filename));
"""

class Approval(BaseModel):
    version: int
    mappings: dict[str, str]
    reviewed: bool
    adjacent_record_key: str | None = None
    continuation_type: str = ""
    duplicate_policy: Literal["skip", "classify"] = "skip"
    instructions: str = Field(default="", max_length=15000)
    series_id: str = Field(default="", max_length=160)
    client_exception_confirmed: bool = False


class Launch(BaseModel):
    version: int
    external_authorized: bool
    free_usage_confirmed: bool = False
    paid_usage_approved: bool = False
    models: list[str] = Field(min_length=1)
    mode: Literal["balanced", "maximum", "accuracy"] = "maximum"
    automatic: bool | None = None
    fallback: bool | None = None
    budget: int = Field(ge=1, le=10000)
    series: str = Field(default="", max_length=120)
    document_type: str = Field(default="", max_length=120)
    series_id: str = Field(default="", max_length=160)
    client_exception_confirmed: bool = False
    do_not_key_exception: bool = False
    quota_policy: Literal["failover", "pause", "wait"] | None = None



def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _cache(folder, key, builder):
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{key}.json"
    if dest.exists():
        return json.loads(dest.read_text(encoding="utf8"))
    value = builder()
    tmp = dest.with_suffix(f".{uuid.uuid4()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")
    tmp.replace(dest)
    return value


async def preserve(service, file, kind):
    cfg = service.settings
    limit = cfg.max_guideline_mb if kind == "guidelines" else cfg.max_template_mb
    root = cfg.storage_dir / kind / "originals"
    root.mkdir(parents=True, exist_ok=True)
    name = Path(file.filename or "").name
    if not name or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or len(name)>180:
        raise ValueError("Invalid guideline filename.")
    if kind=="references" and not name.lower().endswith(".xlsx"):
        raise ValueError("The reference must be an XLSX workbook.")
    if kind=="guidelines" and Path(name).suffix.lower() not in GUIDELINE_FORMATS:
        raise ValueError("Supported guidelines: XLSX, PDF, DOCX, ODT, PPTX, TXT, Markdown, JSON, YAML, XML, CSV, HTML, RTF, and common images.")
    tmp = root / f".{uuid.uuid4()}.tmp"
    digest, size = hashlib.sha256(), 0
    try:
        with tmp.open("wb") as stream:
            while block := await file.read(1024**2):
                size += len(block)
                if size > limit * 1024**2 or not service._disk_reserve_ok(root, len(block)):
                    raise ValueError("File exceeds the upload limit or free disk reserve.")
                digest.update(block)
                stream.write(block)
        h = digest.hexdigest()
        dest = root / f"{h}-{name}"
        if not dest.exists():
            tmp.replace(dest)
        elif await asyncio.to_thread(sha, dest) != h:
            raise ValueError("The saved original has changed on disk.")
        return {"name": name, "sha256": h}
    finally:
        tmp.unlink(missing_ok=True)


def original(service, kind, info):
    return service.settings.storage_dir / kind / "originals" / (info["sha256"]+"-"+info["name"])


def _revision(versions):
    # A draft can be approved in place. Include its status as well as its version.
    return hashlib.sha256(json.dumps(sorted(versions)).encode()).hexdigest()


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PRESET = Path(__file__).resolve().parent / "presets" / "p14_042_profile.json"
BUNDLED_DEFAULT = ROOT / "projects" / "P14_042"


def is_default_profile(p) -> bool:
    """True for the approved built-in P14_042 format that needs no guideline upload."""
    return bool(p and p.get("status") == "approved" and p.get("name") == "P14_042"
                and (p.get("p14") or {}).get("project") == "P14_042")


def _materialize_original(service, kind: str, info: dict, bundled_subdir: str):
    folder = service.settings.storage_dir / kind / "originals"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{info['sha256']}-{info['name']}"
    if dest.exists() and sha(dest) == info["sha256"]:
        return dest
    source = BUNDLED_DEFAULT / bundled_subdir / info["name"]
    if not source.is_file() or sha(source) != info["sha256"]:
        return None
    tmp = folder / f".{uuid.uuid4()}.tmp"
    shutil.copyfile(source, tmp)
    tmp.replace(dest)
    return dest


async def ensure_default(service):
    """Make the built-in P14_042 approved format available without an upload step."""
    async with service._db() as db:
        rows = await db.execute_fetchall(
            "SELECT project_id,version,profile_json FROM project_versions ORDER BY rowid DESC")
    parsed = []
    for row in rows:
        try:
            candidate = json.loads(row["profile_json"])
        except (TypeError, ValueError):
            continue
        parsed.append(candidate)
    existing = next((p for p in parsed if is_default_profile(p)), None)
    if existing:
        return existing
    if not DEFAULT_PRESET.is_file():
        return None
    preset = json.loads(DEFAULT_PRESET.read_text(encoding="utf-8"))
    reference = _materialize_original(service, "references", preset["reference"], "reference")
    if reference is None:
        return None
    for guide in preset.get("guidelines") or [preset["guideline"]]:
        _materialize_original(service, "guidelines", guide, "guidelines")
    same_project = [p for p in parsed if p.get("name") == preset.get("name")
                    and (p.get("p14") or {}).get("project") == "P14_042"]
    pid = same_project[0]["project_id"] if same_project else preset["project_id"]
    versions = [int(p.get("version") or 0) for p in parsed if p.get("project_id") == pid]
    async with service._db() as db:
        history = await db.execute_fetchall("SELECT last_deleted FROM project_version_history WHERE project_id=?", (pid,))
    last_deleted = int(history[0][0]) if history else 0
    preset["project_id"] = pid
    preset["version"] = max([*versions, last_deleted, 0]) + 1
    preset["status"] = "approved"
    preset["reviewed"] = True
    preset.setdefault("do_not_key_exception", False)
    spec = extraction_spec(preset)
    try:
        digest = preset.get("digest") or preset.get("guide", {}).get("digest") or "unknown"
        folder = service.settings.storage_dir / "projects" / VERSION / digest
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "validators.json").write_text(
            json.dumps(build_rule_table(spec), ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
        (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    except OSError:
        pass
    async with service._db() as db:
        await db.execute(
            "INSERT INTO project_versions(project_id,version,name,status,fingerprint,profile_json) VALUES(?,?,?,?,?,?)",
            (pid, preset["version"], preset["name"], "approved", preset["fingerprint"],
             json.dumps(preset, ensure_ascii=False)))
        await db.commit()
    return preset


async def profiles(service):
    async with service._db() as db:
        rows = await db.execute_fetchall("SELECT project_id,version,name,status,created_at,profile_json FROM project_versions ORDER BY rowid DESC")
    groups = {}
    entries = []
    for row in rows:
        groups.setdefault(row["project_id"], []).append((row["version"], row["status"]))
        try:
            built_in = is_default_profile(json.loads(row["profile_json"]))
        except (TypeError, ValueError):
            built_in = False
        entries.append({"project_id": row["project_id"], "version": row["version"], "name": row["name"],
                        "status": row["status"], "created_at": row["created_at"], "built_in": built_in})
    revisions = {pid: _revision(versions) for pid, versions in groups.items()}
    entries.sort(key=lambda item: not item["built_in"])
    return [{**entry, "revision": revisions[entry["project_id"]]} for entry in entries]


async def delete_project(service, pid, version=None, expected=None):
    """Remove saved configurations. Historical batches own their snapshots and files."""
    async with service._db() as db:
        await db.execute("BEGIN IMMEDIATE")
        rows = await db.execute_fetchall("SELECT version,status FROM project_versions WHERE project_id=?", (pid,))
        versions = [(row[0], row[1]) for row in rows]
        if not versions or (version is not None and version not in dict(versions)):
            raise KeyError("Unknown project or version.")
        if expected is not None and expected != _revision(versions):
            raise ValueError("The project changed. Reload the project list before deleting.")
        if version is None or len(versions)==1:
            await db.execute("DELETE FROM project_versions WHERE project_id=?", (pid,))
            await db.execute("DELETE FROM project_version_history WHERE project_id=?", (pid,))
        else:
            await db.execute("DELETE FROM project_versions WHERE project_id=? AND version=?", (pid,version))
            # Never reuse a deleted version number, even when deleting the newest draft.
            await db.execute("INSERT INTO project_version_history VALUES(?,?) ON CONFLICT(project_id) "
                             "DO UPDATE SET last_deleted=MAX(last_deleted,excluded.last_deleted)", (pid,version))
        await db.commit()
    return {"project_id":pid, "deleted_versions":len(versions) if version is None else 1}


async def profile(service, pid, version):
    async with service._db() as db:
        rows = await db.execute_fetchall("SELECT profile_json FROM project_versions WHERE project_id=? AND version=?", (pid,version))
    if not rows:
        raise ValueError("Unknown project version.")
    return json.loads(rows[0][0])


async def save(service, p, base):
    async with service._db() as db:
        await db.execute("BEGIN IMMEDIATE")
        found = await db.execute_fetchall("SELECT max(version) FROM project_versions WHERE project_id=?", (p["project_id"],))
        if (found[0][0] or 0) != base:
            raise ValueError("A newer version exists. Reload the project before editing it.")
        history = await db.execute_fetchall("SELECT last_deleted FROM project_version_history WHERE project_id=?", (p["project_id"],))
        p["version"] = max(base, history[0][0] if history else 0)+1
        await db.execute("INSERT INTO project_versions(project_id,version,name,status,fingerprint,profile_json) VALUES(?,?,?,?,?,?)",
                         (p["project_id"], p["version"], p["name"], p["status"], p["fingerprint"], json.dumps(p,ensure_ascii=False)))
        await db.commit()
    return p


def guideline_digest(documents, template, reference_sha256=""):
    """Stable SHA-256 of guidelines, reference workbook structure and reference file.

    Cache key = (guideline_digest, compiler_version, reference_workbook_digest).
    """
    parts = []
    for document in documents:
        source = document["source"]
        text = source.get("text") or "\n".join(source.get("sections", []))
        parts.append({"sha256": document["sha256"], "text": norm(text)})
    structure = {"sheets": template.get("sheets"),
                 "columns": [{"key": c["key"], "header": c["header"], "format": c["format"],
                              "sheet": c["sheet"], "index": c["index"]} for c in template.get("columns", [])]}
    payload = json.dumps({"compiler": VERSION, "guidelines": parts, "reference": structure,
                          "reference_sha256": reference_sha256},
                         sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def prepare(service, name, guide_file=None, ref_file=None, selected="", pid="", base=0, stored=None,
                  guideline_files=None):
    """A second selection round reuses both saved blobs and locally parsed data."""
    if not name.strip() or len(name)>120:
        raise ValueError("Enter a project name up to 120 characters.")
    old = await profile(service, pid, base) if pid else {}
    info = stored or old
    incoming = list(guideline_files or ([] if guide_file is None else [guide_file]))
    if len(incoming)>3:
        raise ValueError("Upload no more than three guideline documents.")
    if incoming:
        guides = [await preserve(service, item, "guidelines") for item in incoming]
        if len({item["sha256"] for item in guides}) != len(guides):
            raise ValueError("Choose different guideline documents; duplicate files are not interpreted twice.")
    else:
        guides = info.get("guidelines") or ([info["guideline"]] if info.get("guideline") else [])
    ref = await preserve(service, ref_file, "references") if ref_file else info.get("reference")
    if not guides or not ref:
        raise ValueError("Choose at least one guideline document and a reference Excel workbook.")
    if sum(original(service,"guidelines",item).stat().st_size for item in guides)>service.settings.max_guideline_mb*1024**2:
        raise ValueError("The combined guideline documents exceed the configured size limit.")
    folder = service.settings.storage_dir / "projects" / VERSION
    path = original(service, "references", ref)
    documents = []
    choices = []
    total_characters = 0
    for guide in guides:
        src = original(service, "guidelines", guide)
        source = await asyncio.to_thread(_cache, folder, "guide-"+guide["sha256"]+src.suffix,
                                        lambda src=src, guide=guide: inspect_source(src, guide["name"], service.settings))
        total_characters += (len(source["text"]) if "text" in source else
                             sum(len(section) for section in source.get("sections", [])))
        if total_characters > service.settings.max_guideline_text_chars:
            raise ValueError("Combined guideline text exceeds the configured character limit. Split or shorten the documents.")
        if source.get("visuals"):
            source["visuals"] = [{**visual, "guideline_sha256":guide["sha256"],
                                  "guideline_name":guide["name"]} for visual in source["visuals"]]
        documents.append({"name":guide["name"], "sha256":guide["sha256"], "source":source,
                          "projects":source.get("projects",[])})
        choices.extend(source.get("projects",[]))
    choices = unique(choices)
    if selected and not choices:
        raise ValueError("The selected specification was not found in this guideline.")
    if len(choices)==1:
        selected = choices[0]
    if choices and selected and selected not in choices:
        raise ValueError("Select a specification from this guideline.")
    fingerprint = hashlib.sha256(json.dumps([VERSION,[(item["sha256"],Path(item["name"]).suffix.lower()) for item in guides],
                                                ref["sha256"],selected]).encode()).hexdigest()
    if not pid:
        async with service._db() as db:
            found = await db.execute_fetchall("SELECT profile_json FROM project_versions WHERE name=? AND fingerprint=? ORDER BY rowid DESC LIMIT 1",
                                             (name.strip(),fingerprint))
            if found:
                return json.loads(found[0][0])
    guide = guides[0]
    p = {"project_id":pid or str(uuid.uuid4()), "name":name.strip(), "guideline":guide, "guidelines":guides, "reference":ref,
         "selected":selected, "choices":choices, "fingerprint":fingerprint, "compiler":VERSION}
    if choices and not selected:
        return await save(service, {**p, "status":"select", "interpretation":"inspected"}, base)
    template = await asyncio.to_thread(_cache, folder, "reference-"+ref["sha256"],
                                       lambda: inspect_reference(service._read_template(path.read_bytes(),ref["name"])))
    digest = guideline_digest(documents, template, ref["sha256"])
    # Local-only compilation. The digest keys the cache under storage/projects/<compiler-version>/.
    combined_text = "\n".join((d["source"].get("text") or "\n".join(d["source"].get("sections", [])))
                               for d in documents)
    p14 = p14_042.detect(combined_text)
    if p14:
        guide_data = json.loads(json.dumps(p14_042.build_guide(p14, template)))
    else:
        guide_data = json.loads(json.dumps(
            await asyncio.to_thread(_cache, folder, "spec-"+digest,
                                    lambda: compile_guide({"documents":documents}, selected, []))))
    guide_data["digest"] = digest
    maps = suggest_columns(guide_data, template)
    if p14:
        for key, label in guide_data.get("mappings", {}).items():
            if key in maps:
                maps[key] = label
    for col in template["columns"]:
        label = maps[col["key"]]
        field = guide_data["definitions"].get(label,{})
        if col["markers"] or (field.get("type") in ("integer","number") and col["zero_padded"]):
            guide_data["warnings"].append(f"Verify reference formatting or missing markers for {col['header']}: {col['markers']}. Guideline rules take precedence.")
    return await save(service, {**p,"template":template,"guide":guide_data,"mappings":maps,
                       "p14": p14, "series_id": old.get("series_id", "") if isinstance(old, dict) else "",
                       "client_exception_confirmed": bool(old.get("client_exception_confirmed")) if isinstance(old, dict) else False,
                       "do_not_key_exception": bool(old.get("do_not_key_exception")) if isinstance(old, dict) else False,
                       "digest":digest, "interpretation":"compiled", "status":"review"}, base)


def extraction_spec(p):
    guide, columns = p["guide"], p["template"]["columns"]
    fields = []
    if p.get("p14"):
        headers = [c["header"] for c in columns]
        labels = {f["label"] for f in p14_042.canonical_fields()}
        missing = sorted(label for label in labels if label not in headers)
        extra = sorted(h for h in headers if h not in labels and h not in ("ImageName", "DocType"))
        if missing or extra:
            raise ValueError("Workbook columns do not match the P14_042 canonical field map. Missing: "
                             + (", ".join(missing) or "none") + ". Unexpected: " + (", ".join(extra) or "none") + ".")
    if set(p["mappings"]) != {c["key"] for c in columns}:
        raise ValueError("Confirm each reference column exactly once.")
    for c in columns:
        label = p["mappings"][c["key"]]
        if label not in guide["definitions"] and label not in ("@filename","@page","@blank","@class","@literal"):
            raise ValueError("Resolve every mapping before approval.")
        definition = dict(guide["definitions"].get(label, {}))
        description = definition.get("description") or c["header"]
        if label == "@class":
            description = "Classify this image using the project document types. Return the exact class label."
        if c["zero_padded"]:
            definition["type"] = "string"
            description += " Preserve all leading zeros."
            if not definition.get("zero_pad_width") and isinstance(c.get("format"), str) and re.fullmatch(r"0+", c["format"].strip()):
                definition["zero_pad_width"] = len(c["format"].strip())
        field_id = definition.get("field_id") or c["key"]
        definition.update(name=field_id, field_id=field_id, description=description, binding=label,
                          address=c["address"], output_column=c["sheet"]+"!"+c["header"],
                          header=c["header"], sheet=c["sheet"], column_index=c["index"],
                          column_letter=get_column_letter(c["index"]))
        fields.append(definition)
    if not any(f["binding"] not in ("@blank","@filename","@page") for f in fields):
        raise ValueError("Map at least one column to image evidence.")
    classification = next((f["name"] for f in fields if f["binding"]=="@class"), None)
    if (p["continuation_type"] or p["duplicate_policy"]=="classify") and not classification:
        raise ValueError("Select a document classification column to use this rule.")
    if p["continuation_type"] and p["continuation_type"] not in guide["classification"]:
        raise ValueError("Unknown continuation type.")
    if p["duplicate_policy"]=="classify" and "Duplicate" not in guide["classification"]:
        raise ValueError("No Duplicate type is defined in this project.")
    rules = unique(guide["rules"] + p["instructions"].splitlines())
    options = dict(guide["policies"])
    options["adjacent_record_key"] = p["adjacent_record_key"] or options.get("adjacent_record_key")
    if options["adjacent_record_key"] and options["adjacent_record_key"] not in [f["name"] for f in fields if not f["binding"].startswith("@") or f["binding"]=="@literal"]:
        raise ValueError("Choose a record identifier extracted from the image.")
    p14_config = p.get("p14")
    spec = ExtractionSpec(fields=fields, rules=rules, multiple_records_per_image=True, **options)
    classes = {k:{i:v for i,v in d.items() if i in ("description","rules","fields")} for k,d in guide["classification"].items()}
    column_map = [{"field_id": c["key"], "sheet": c["sheet"], "column_index": c["index"],
                   "column_letter": get_column_letter(c["index"]), "header": c["header"],
                   "format": c["format"], "zero_padded": c["zero_padded"], "order": n}
                  for n, c in enumerate(columns)]
    return {**spec.model_dump(exclude_none=True), "guideline_revision":p["fingerprint"],"profile":p["project_id"],
            "guideline_digest": p.get("digest") or p["guide"].get("digest"),
            "version":p["version"], "reference_sha256":p["reference"]["sha256"],"class_field":classification,
            "duplicate_policy":p["duplicate_policy"], "continuation_type":p["continuation_type"],
            "classes":classes, "examples":p["template"]["examples"], "exclusion_lists":guide["exclusion_lists"],
            "conditional_fields":guide["conditional_fields"], "prefixes":guide["prefixes"],
            "column_map": column_map, "sheets_layout": p["template"]["sheets"],
            "rules_version": RULES_VERSION, "compiler_version": VERSION,
            "p14": ({**p14_config,
                     "series_id": p.get("series_id", ""),
                     "batch_restricted_eligible": p14_042.is_batch_restricted_eligible(p.get("series_id", "")),
                     "client_exception_confirmed": bool(p.get("client_exception_confirmed")),
                     "do_not_key_exception": bool(p.get("do_not_key_exception"))}
                    if p14_config else None)}


async def approve(service, pid, payload):
    p = await profile(service, pid, payload.version)
    if not payload.reviewed or p["status"] not in ("review","approved"):
        raise ValueError("Confirm the selected project, warnings and column mappings.")
    draft = p["status"]=="review"
    p.update(payload.model_dump(exclude={"version"}))
    if p.get("p14") and not str(p.get("series_id") or "").strip():
        raise ValueError("Enter the batch/series ID before approval. It decides whether Mother Maiden Name and Doctype/Notes may be keyed.")
    spec = extraction_spec(p)
    p["status"] = "approved"
    # Guidelines-as-code: write the deterministic rule table next to the cached spec.
    # Key: (guideline_digest, compiler_version, reference_workbook_digest).
    try:
        digest = p.get("digest") or p.get("guide", {}).get("digest") or "unknown"
        folder = service.settings.storage_dir / "projects" / VERSION / digest
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "validators.json").write_text(
            json.dumps(build_rule_table(spec), ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
        (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    except OSError:
        pass
    if draft:
        async with service._db() as db:
            cur = await db.execute("UPDATE project_versions SET status='approved',profile_json=? WHERE project_id=? AND version=? AND status='review' AND version=(SELECT MAX(version) FROM project_versions WHERE project_id=?)",
                                   (json.dumps(p,ensure_ascii=False),pid,payload.version,pid))
            if cur.rowcount:
                await db.commit()
                return p
        raise ValueError("A newer configuration exists. Reload and review the latest project version.")
    return await save(service,p,payload.version)


async def launch(service, pid, payload):
    p = await profile(service, pid, payload.version)
    if p["status"] != "approved" or not payload.external_authorized:
        raise ValueError("Approve the project and authorize cloud processing first.")
    if not (payload.free_usage_confirmed or payload.paid_usage_approved):
        raise ValueError("Confirm free usage or explicitly approve paid requests.")
    cfg = service.settings
    if cfg.free_tier_only and (payload.paid_usage_approved or not payload.free_usage_confirmed):
        raise ValueError("Free-tier only. Confirm available free usage on all selected accounts.")
    if len(payload.models) > cfg.max_approved_models:
        raise ValueError(f"Choose at most {cfg.max_approved_models} approved models.")
    verified = set(service.provider.verified_models())
    eligible = set(service.router.eligible_models()) if hasattr(service, "router") else verified
    if len(set(payload.models)) != len(payload.models) or any(m not in verified or m not in eligible for m in payload.models):
        raise ValueError("Choose distinct enabled models that passed a vision test.")
    p14_config = p.get("p14")
    series_id = ""
    if p14_config:
        series_id = (payload.series_id or "").strip() or str(p.get("series_id") or "").strip()
        if not series_id:
            raise ValueError("Enter the batch/series ID. It decides whether Mother Maiden Name and Doctype/Notes may be keyed.")
    if p["guide"]["conditional_fields"] and not (payload.series.strip() or series_id):
        raise ValueError("Enter the batch series to evaluate conditional fields.")
    spec = extraction_spec(p)
    if p14_config:
        spec["p14"] = {**p14_config, "series_id": series_id,
                       "batch_restricted_eligible": p14_042.is_batch_restricted_eligible(series_id),
                       "client_exception_confirmed": bool(payload.client_exception_confirmed or p.get("client_exception_confirmed")),
                       "do_not_key_exception": bool(payload.do_not_key_exception or p.get("do_not_key_exception"))}
        spec["series_id"] = series_id
    if payload.document_type and payload.document_type not in spec["classes"]:
        raise ValueError("Unknown document type.")
    path = original(service,"references",p["reference"])
    if await asyncio.to_thread(sha,path) != p["reference"]["sha256"]:
        raise ValueError("The reference checksum has changed. Restore the original or create a new version.")
    batch = str(uuid.uuid4())
    directory = service.settings.storage_dir / "batches" / batch
    spec["type_hint"] = payload.document_type
    spec["series"] = series_id or payload.series.strip()
    spec["paid_usage_approved"] = payload.paid_usage_approved
    spec["routing"] = {
        "mode": payload.mode,
        "automatic": cfg.ai_routing_mode == "adaptive_parallel" if payload.automatic is None else payload.automatic,
        "fallback": cfg.enable_fallback_model if payload.fallback is None else payload.fallback,
    }
    async with service._db() as db:
        await db.execute("BEGIN IMMEDIATE")
        if not await db.execute_fetchall("SELECT 1 FROM project_versions WHERE project_id=? AND version=? AND status='approved'",
                                        (pid,payload.version)):
            raise ValueError("This project version was deleted. Select another project.")
        directory.mkdir(parents=True)
        await db.execute("INSERT INTO batches(id,spec_id,template_path,template_json,status,external_authorized,quota_policy) VALUES(?,?,?,?,'queued',1,?)",
                         (batch,pid,str(path),json.dumps(p["template"]["sheets"]), payload.quota_policy or cfg.quota_exhaustion_policy))
        await db.execute("INSERT INTO batch_specs VALUES(?,?)",(batch,json.dumps(spec,ensure_ascii=False)))
        await db.execute("INSERT INTO project_batches VALUES(?,?,?,?,?,?)",(batch,pid,payload.version,payload.budget,json.dumps(payload.models),payload.series))
        await db.commit()
    return {"batch_id":batch}


def inference_spec(spec, filename):
    """Send only the active schema, scoped rules and anonymized format examples."""
    active = []
    series = spec.get("series") or filename
    hint = spec.get("type_hint")
    classes = spec["classes"]
    scoped = set(classes.get(hint, {}).get("fields", []))
    other = set()
    if scoped:
        scoped.update(classes.get(spec["continuation_type"], {}).get("fields", []))
        other = {name for data in classes.values() for name in data.get("fields", [])} - scoped
    for field in spec["fields"]:
        label = field["binding"]
        if label in ("@filename","@page","@blank"):
            continue
        if label in other and not field.get("required") and field["name"] != spec.get("adjacent_record_key"):
            continue
        if label in spec["conditional_fields"] and not any(series.startswith(s) for s in spec["prefixes"]):
            continue
        active.append(field)
    if not active:
        raise ValueError("No active image fields.")
    rules = list(spec["rules"])
    ordered = sorted(active, key=lambda f: (f.get("sheet") or "", f.get("column_index") or 0))
    guide_lines = []
    for field in ordered:
        label = field.get("header") or field.get("output_column") or field["name"]
        attrs = ["required" if field.get("required") else "optional", field.get("type") or "string"]
        if field.get("format"):
            attrs.append("format " + str(field["format"]))
        if field.get("zero_pad_width"):
            attrs.append("exactly " + str(field["zero_pad_width"]) + " digits with leading zeros")
        if field.get("allowed_values"):
            attrs.append("allowed values: " + ", ".join(str(v) for v in field["allowed_values"]))
        if field.get("min") is not None:
            attrs.append("min " + str(field["min"]))
        if field.get("max") is not None:
            attrs.append("max " + str(field["max"]))
        if field.get("regex"):
            attrs.append("pattern " + str(field["regex"]))
        guide_lines.append((f'Field id "{field["name"]}" -> column {field.get("column_letter") or ""} '
                            f'"{label}" ({"; ".join(attrs)}). {field.get("description", "")}').strip())
    if guide_lines:
        rules.append("Workbook column order. Return JSON keys as the field ids shown.\n" + "\n".join(guide_lines))
    rules.append("Use only visible image evidence. Return null for uncertain or missing values. Never fill from examples. Preserve order. Return each logical record once.")
    selected = [spec["type_hint"]] if spec.get("type_hint") else []
    if selected:
        rules.append("Expected type "+selected[0]+". Confirm from the image and report disagreements. Never assume a value.")
    rules.append("Only apply each document type's instructions when that type is visible. Examples illustrate format only.")
    field_words = {norm(w) for f in active for w in f["name"].split()}
    for kind, data in spec["classes"].items():
        rules.append(kind+": "+data.get("description",""))
        if not selected or kind in selected or kind == spec["continuation_type"]:
            applicable = [r for r in data["rules"] if r not in data.get("fields",[]) and r!=data.get("description")
                          and not (len(r.split())>2 and all(norm(word) in field_words for word in r.split()))]
            if applicable:
                rules.append("Only for "+kind+": "+"\n".join(applicable))
    if spec.get("p14"):
        rules.extend(p14_042.prompt_rules(spec))
    if spec["continuation_type"]:
        rules.append("For a continuation return just the visible fragment with its class. Never infer an earlier page.")
    example_rows = [r for r in spec["examples"] if not selected or r["kind"] in selected or not r["kind"]]
    addresses = {f["address"]:f["name"] for f in active}
    for row in example_rows[:3]:
        shape = {addresses[k]:v for k,v in row["shape"].items() if k in addresses}
        rules.append("Format example only (X/x letters, 9 digit). Never output a mask: "+json.dumps(shape,ensure_ascii=False))
    model = ExtractionSpec(fields=active, rules=unique(rules), multiple_records_per_image=True,
                           language_policy=spec["language_policy"], allow_empty_records=spec["allow_empty_records"])
    schema = model.json_schema()
    item = schema["properties"]["records"]["items"]
    item["properties"]["_uncertain"] = {"type":"array","items":{"type":"string"},
        "description":"Names of uncertain, conflicting or illegible fields. Leave their values null. Empty array if none."}
    item["required"].append("_uncertain")
    return {**model.model_dump(exclude_none=True), "json_schema":schema}


def validate_evidence(row, spec):
    """Keep issues out of the client columns and never guess a correction."""
    reasons = enforce_record(row, spec)
    issues = []
    p14_config = spec.get("p14") or {}
    restricted_eligible = bool(p14_config.get("batch_restricted_eligible")) or bool(p14_config.get("client_exception_confirmed"))
    restricted_ids = {"MotherMaidenName", "Notes"}
    field_lookup = {}
    for field in spec["fields"]:
        field_lookup[field["name"]] = field
        field_lookup[field.get("field_id") or field["name"]] = field
    uncertain = set()
    uncertain_notes = []
    for item in row.get("_uncertain", []) or []:
        text = str(item).strip()
        if not text:
            continue
        field = field_lookup.get(text)
        if field is None:
            wanted = re.sub(r"[^a-z0-9]", "", text.casefold())
            field = next((candidate for key, candidate in field_lookup.items()
                          if re.sub(r"[^a-z0-9]", "", key.casefold()) == wanted), None)
        if field is None:
            uncertain_notes.append(text)
            continue
        field_id = field.get("field_id") or field["name"]
        if spec.get("p14") and field_id in restricted_ids and not restricted_eligible:
            continue
        uncertain.add(field["name"])
        row[field["name"]] = None
    if uncertain_notes:
        row.setdefault("_review_metadata", {})["uncertain_notes"] = uncertain_notes
    kind = row.get(spec["class_field"])
    if spec["class_field"] and spec["classes"] and kind not in spec["classes"]:
        issues.append("Missing or unrecognized document classification.")
    if spec.get("type_hint") and kind and kind not in (spec["type_hint"],spec.get("continuation_type")):
        issues.append("Classification differs from the expected batch type.")
    for f in spec["fields"]:
        key = f["name"]
        value = row.get(key)
        if not isinstance(value,str):
            continue
        if value.isdecimal() and len(value)<=4:
            # Month 13 occurs in historical calendars. Never force Gregorian normalization.
            if norm(key).endswith("day") and not 1<=int(value)<=31:
                issues.append("Check historical day for "+key+".")
            if norm(key).endswith("month") and not 1<=int(value)<=13:
                issues.append("Check historical month for "+key+".")
    if uncertain:
        issues.append("Uncertain fields: "+", ".join(sorted(uncertain)))
    if issues:
        row["_unresolved_reason"]=(row.get("_unresolved_reason","")+" "+" ".join(issues)).strip()
    if reasons:
        row["_unresolved_reasons"]=list(dict.fromkeys([*(row.get("_unresolved_reasons") or []), *reasons]))

def visual_bytes(service, p, index):
    images = p["guide"]["placements"]
    if not 0 <= index < len(images):
        raise ValueError("Unknown visual example.")
    placement = images[index]
    guides = p.get("guidelines") or [p["guideline"]]
    guide = next((item for item in guides if item["sha256"]==placement.get("guideline_sha256")),
                 p["guideline"])
    path = original(service,"guidelines",guide)
    member = placement["media"]
    with zipfile.ZipFile(path) as package:
        if package.getinfo(member).file_size > service.settings.max_guideline_image_mb*1024**2:
            raise ValueError("Visual exceeds the configured size limit.")
        raw = package.read(member)
    if hashlib.sha256(raw).hexdigest()!=placement["sha256"]:
        raise ValueError("Visual checksum mismatch.")
    mime = {".jpg":"image/jpeg",".jpeg":"image/jpeg",".png":"image/png",".webp":"image/webp"}
    return raw,mime[Path(member).suffix.lower()]


def visual_context(service,p,index):
    placement = p["guide"]["placements"][index]
    guides = p.get("guidelines") or [p["guideline"]]
    guide = next((item for item in guides if item["sha256"]==placement.get("guideline_sha256")),
                 p["guideline"])
    path = original(service,"guidelines",guide)
    source = service.settings.storage_dir/"projects"/p["compiler"]/("guide-"+guide["sha256"]+path.suffix+".json")
    parsed = json.loads(source.read_text(encoding="utf8"))
    contexts = [v for v in parsed["visuals"] if v["sha256"]==placement["sha256"] and
                v["sheet"] in {item["sheet"] for item in p["guide"]["placements"]}]
    text = "\n".join("Worksheet "+v["sheet"]+", row "+str(v["row"])+": "+v["context"] for v in contexts)
    key = hashlib.sha256(("visual:"+placement["sha256"]+":"+text).encode("utf-8")).hexdigest()
    return key,text
