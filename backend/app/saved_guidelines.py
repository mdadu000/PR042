"""Reusable interpreted rules. Only finalized guideline_cache rows are eligible."""
import hashlib
import json
from collections import Counter
from typing import Any

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from .schemas import ExtractionSpec


class GuidelineChanged(ValueError):
    """Another tab saved edits after the user reviewed this guideline."""


def revision(spec: dict) -> str:
    body = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def check_revision(spec: dict, expected: str | None):
    if expected is not None and revision(spec) != expected:
        raise GuidelineChanged("This guideline has changed. Reload it and review the mappings again.")


def review_required(spec: dict) -> bool:
    coverage = spec.get("coverage") or {}
    return bool(coverage.get("complete") is False or spec.get("ambiguities")
                or spec.get("inspection_warnings") or coverage.get("unresolved_project_sections")
                or coverage.get("unresolved_visuals") or coverage.get("conflicts"))


def read_spec(raw: str) -> dict:
    try:
        spec = json.loads(raw)
        parsed = ExtractionSpec.model_validate(spec)
        if not parsed.fields or not isinstance(spec.get("coverage", {}), dict):
            raise ValueError()
        projects = spec.get("project_specifications") or []
        if projects and spec.get("selected_project_specification") not in projects:
            raise ValueError()
        return spec
    except (ValueError, TypeError, AttributeError):
        raise ValueError("This saved interpretation is invalid or incomplete. Interpret the guideline again.") from None


async def saved_guidelines(db):
    # Only return summary data to the picker, never the rule text or local exclusions.
    result = []
    async with db.execute("SELECT id,source_name,created_at,spec_json FROM guideline_cache "
                          "ORDER BY created_at DESC,rowid DESC") as rows:
        async for spec_id, name, created, raw in rows:
            try:
                spec = read_spec(raw)
            except ValueError:
                continue
            result.append({"spec_id": spec_id, "source_name": name, "created_at": created,
                           "project": spec.get("selected_project_specification"),
                           "field_count": len(spec["fields"]), "review_required": review_required(spec)})
    return result


async def delete_guideline(db, spec_id: str, expected: str | None):
    await db.execute("BEGIN IMMEDIATE")
    rows = await db.execute_fetchall("SELECT checksum,spec_json FROM guideline_cache WHERE id=?", (spec_id,))
    if not rows:
        raise KeyError("Saved guideline not found.")
    checksum, raw = rows[0]
    if expected is not None:
        check_revision(read_spec(raw), expected)
    # Older batches may still rely on the library entry. Keep their exact rules.
    await db.execute("INSERT OR IGNORE INTO batch_specs(batch_id,spec_json) "
                     "SELECT id,? FROM batches WHERE spec_id=?", (raw,spec_id))
    # A later upload of a corrected guideline must not revive rejected interpretations.
    await db.execute("DELETE FROM guideline_sections WHERE checksum=?", (checksum,))
    await db.execute("DELETE FROM guideline_splits WHERE checksum=?", (checksum,))
    await db.execute("DELETE FROM guideline_cache WHERE id=?", (spec_id,))
    await db.commit()


def detail(spec_id: str, spec: dict) -> dict:
    return {"spec_id": spec_id, "revision": revision(spec), "review_required": review_required(spec),
            "spec": {k: v for k, v in spec.items() if k != "json_schema"},
            "json_schema": ExtractionSpec.model_validate(spec).json_schema()}


def fields_for_template(spec: dict) -> list[dict]:
    """Ignore sheet bindings and skipped fields from pre-library batches."""
    result = []
    for field in spec["fields"]:
        column = field.get("output_column")
        if column and "!" in column:
            column = None
        result.append({**field, "output_column": column, "skip_output": False})
    return result


class Mapping(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    field: str
    column: str | None


def bind_columns(spec: dict, template: dict, raw: str) -> None:
    """Validate the whole mapping against the actual uploaded workbook before inference."""
    try:
        pairs = TypeAdapter(list[Mapping]).validate_json(raw)
    except ValidationError:
        raise ValueError("Invalid field mappings. Inspect the template again.") from None
    bindings = {pair.field: pair.column for pair in pairs}
    if len(bindings) != len(pairs) or bindings.keys() != {f["name"] for f in spec["fields"]}:
        raise ValueError("Map each guideline field exactly once. Review the current template.")
    available = Counter(f"{s['name']}!{h}" for s in template["sheets"] for h in s["headers"] if h)
    used = set()
    for field in spec["fields"]:
        target = bindings[field["name"]]
        if target is None:
            if field.get("required"):
                raise ValueError("Every required guideline field needs an output column.")
        elif available[target] != 1 or target in used:
            raise ValueError("Choose a distinct, exact worksheet and column for each mapped field. Check duplicate headers.")
        else:
            used.add(target)
        field["output_column"] = target
        field["skip_output"] = target is None
    if not used:
        raise ValueError("Map at least one field to the Excel template.")


def snapshot(raw: str, template: dict | None, mappings: str | None,
             expected_revision: str | None, reviewed: bool) -> dict[str, Any]:
    # json.loads gives each batch a private copy. Never write these bindings to the library.
    spec = read_spec(raw)
    check_revision(spec, expected_revision)
    if review_required(spec) and not reviewed:
        raise ValueError("Review and acknowledge the guideline warnings before starting extraction.")
    spec["guideline_revision"] = revision(spec)
    if template is not None:
        if mappings is None:
            # Legacy consumers may have explicitly saved their template bindings with PUT.
            pairs = [{"field": f["name"], "column": None if f.get("skip_output") else f.get("output_column")}
                     for f in spec["fields"]]
            if any(not f.get("skip_output") and not f.get("output_column") for f in spec["fields"]):
                raise ValueError("Inspect the template and confirm mappings before starting extraction.")
            mappings = json.dumps(pairs)
        bind_columns(spec, template, mappings)
    elif mappings is not None:
        raise ValueError("Template mappings require an Excel workbook.")
    else:
        spec["fields"] = fields_for_template(spec)
    spec["json_schema"] = ExtractionSpec.model_validate(spec).json_schema()
    return spec
