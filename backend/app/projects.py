"""Versioned local project profiles. Approved versions and batch snapshots are immutable."""
import asyncio
import hashlib
import json
import re
import uuid
import zipfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .compiler import (VERSION, compile_guide, inspect_reference, inspect_source, norm,
                       suggest_columns, unique)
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


async def profiles(service):
    async with service._db() as db:
        rows = await db.execute_fetchall("SELECT project_id,version,name,status,created_at FROM project_versions ORDER BY rowid DESC")
    groups = {}
    for row in rows:
        groups.setdefault(row["project_id"], []).append((row["version"], row["status"]))
    revisions = {pid: _revision(versions) for pid, versions in groups.items()}
    return [{**dict(row), "revision": revisions[row["project_id"]]} for row in rows]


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
    async with service._db() as db:
        # Reconstruct per-document identities; never borrow a different project's results.
        models = {f"{r[0]}:{r[1]}" for r in await db.execute_fetchall("SELECT DISTINCT provider,model FROM usage")}
        cfg = service.settings
        models.update([cfg.nvidia_primary_model, "nvidia:"+cfg.nvidia_primary_model, "gemini:"+cfg.gemini_model,
                       "groq:"+cfg.groq_text_model, "groq:"+cfg.groq_vision_model])
        keys = await db.execute_fetchall("SELECT checksum FROM guideline_sections GROUP BY checksum ORDER BY count(*) DESC")
        known = {row[0] for row in keys}
        for document in documents:
            if not document["source"].get("rows"):
                document["saved"] = []
                continue
            src_suffix = Path(document["name"]).suffix.lower()
            ids = set()
            for model in models:
                for text in models:
                    identity = ["sections-v3",cfg.guideline_interpretation_version,document["sha256"],src_suffix,
                                selected or None,text,model,cfg.max_completion_tokens,
                                cfg.gemini_max_tokens if model.startswith("gemini:") else None,
                                cfg.groq_max_tokens if model.startswith("groq:") else None]
                    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
                    if key in known:
                        ids.add(key)
            saved = []
            for key in ids:
                saved.extend(await db.execute_fetchall(
                    "SELECT section_key,result_json FROM guideline_sections WHERE checksum=? AND kind='text'", (key,)))
            document["saved"] = saved
            document["legacy_ids"] = sorted(ids)
    legacy_ids = unique(key for document in documents for key in document.get("legacy_ids",[]))
    guide_data = await asyncio.to_thread(compile_guide, {"documents":documents}, selected, [])
    maps = suggest_columns(guide_data, template)
    for col in template["columns"]:
        label = maps[col["key"]]
        field = guide_data["definitions"].get(label,{})
        if col["markers"] or (field.get("type") in ("integer","number") and col["zero_padded"]):
            guide_data["warnings"].append(f"Verify reference formatting or missing markers for {col['header']}: {col['markers']}. Guideline rules take precedence.")
    return await save(service, {**p,"template":template,"guide":guide_data,"mappings":maps,
                       "checkpoint_count":sum(len({row[0] for row in document.get("saved",[])}) for document in documents),
                       "legacy_ids":legacy_ids,
                       "interpretation":"compiled", "status":"review"}, base)


def extraction_spec(p):
    guide, columns = p["guide"], p["template"]["columns"]
    fields = []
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
        definition.update(name=c["key"], description=description, binding=label,
                          address=c["address"], output_column=c["sheet"]+"!"+c["header"])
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
    spec = ExtractionSpec(fields=fields, rules=rules, multiple_records_per_image=True, **options)
    classes = {k:{i:v for i,v in d.items() if i in ("description","rules","fields")} for k,d in guide["classification"].items()}
    return {**spec.model_dump(exclude_none=True), "guideline_revision":p["fingerprint"],"profile":p["project_id"],
            "version":p["version"], "reference_sha256":p["reference"]["sha256"],"class_field":classification,
            "duplicate_policy":p["duplicate_policy"], "continuation_type":p["continuation_type"],
            "classes":classes, "examples":p["template"]["examples"], "exclusion_lists":guide["exclusion_lists"],
            "conditional_fields":guide["conditional_fields"], "prefixes":guide["prefixes"]}


async def approve(service, pid, payload):
    p = await profile(service, pid, payload.version)
    if not payload.reviewed or p["status"] not in ("review","approved"):
        raise ValueError("Confirm the selected project, warnings and column mappings.")
    draft = p["status"]=="review"
    p.update(payload.model_dump(exclude={"version"}))
    extraction_spec(p)
    p["status"] = "approved"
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
    if len(set(payload.models)) != len(payload.models) or any(m not in verified for m in payload.models):
        raise ValueError("Choose distinct enabled models that passed a vision test.")
    if p["guide"]["conditional_fields"] and not payload.series.strip():
        raise ValueError("Enter the batch series to evaluate conditional fields.")
    spec = extraction_spec(p)
    if payload.document_type and payload.document_type not in spec["classes"]:
        raise ValueError("Unknown document type.")
    path = original(service,"references",p["reference"])
    if await asyncio.to_thread(sha,path) != p["reference"]["sha256"]:
        raise ValueError("The reference checksum has changed. Restore the original or create a new version.")
    batch = str(uuid.uuid4())
    directory = service.settings.storage_dir / "batches" / batch
    spec["type_hint"] = payload.document_type
    spec["series"] = payload.series.strip()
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
        await db.execute("INSERT INTO batches(id,spec_id,template_path,template_json,status,external_authorized) VALUES(?,?,?,?,'queued',1)",
                         (batch,pid,str(path),json.dumps(p["template"]["sheets"])))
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
    issues = []
    uncertain = set(row.get("_uncertain", []))
    kind = row.get(spec["class_field"])
    if spec["class_field"] and spec["classes"] and kind not in spec["classes"]:
        issues.append("Missing or unrecognized document classification.")
    if spec.get("type_hint") and kind and kind not in (spec["type_hint"],spec.get("continuation_type")):
        issues.append("Classification differs from the expected batch type.")
    for f in spec["fields"]:
        key = f["name"]
        value = row.get(key)
        if key in uncertain:
            row[key] = None
        if not isinstance(value,str):
            continue
        if any(e["shape"].get(f["address"])==value for e in spec["examples"]) and value not in " ".join(row.get("_evidence",[])):
            row[key] = None
            issues.append("Possible copied example mask for "+key+".")
        if value.isdecimal() and len(value)<=4:
            # Month 13 occurs in historical calendars. Never force Gregorian normalization.
            if norm(key).endswith("day") and not 1<=int(value)<=31:
                issues.append("Check historical day for "+key+".")
            if norm(key).endswith("month") and not 1<=int(value)<=13:
                issues.append("Check historical month for "+key+".")
    if uncertain:
        issues.append("Uncertain fields: "+", ".join(sorted(uncertain)))
    if issues:
        row["_unresolved_reason"]=" ".join(issues)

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
