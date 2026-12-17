"""Generic extraction spec schemas: no domain-specific fields or languages."""
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator


class UnexpectedField(ValueError):
    """The model returned a field that is not in the approved extraction specification."""


class FieldSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str
    type: str = "string"
    required: bool = False
    description: str = ""
    format: str | None = None
    missing_value: Any = None
    historical_spelling: str | None = None
    output_column: str | None = None
    skip_output: bool = False
    items: "FieldSpec | None" = None
    properties: list["FieldSpec"] = Field(default_factory=list)


class ExtractionSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    fields: list[FieldSpec]
    rules: list[str] = Field(default_factory=list)
    adjacent_record_key: str | None = None
    dictionaries: dict[str, dict[str,str]] = Field(default_factory=dict)
    allow_empty_records: bool = False
    multiple_records_per_image: bool = False
    nested_and_repeating: bool = False
    missing_value: Any = None
    language_policy: str = "Preserve original-language content and spelling unless translation is requested."

    @model_validator(mode="after")
    def check_fields(self):
        def walk(fields, depth=0):
            if depth > 6 or len(fields) > 100:
                raise ValueError("Extraction schema nesting or field count exceeds safe limits.")
            names=[field.name for field in fields]
            if any(not name.strip() for name in names) or len(names)!=len(set(names)):
                raise ValueError("Field names must be nonempty and unique at each schema level.")
            for field in fields:
                walk(field.properties, depth+1)
                if field.items and field.items.properties:
                    walk(field.items.properties, depth+1)
        walk(self.fields)
        names={field.name for field in self.fields}
        if self.adjacent_record_key and self.adjacent_record_key not in names:
            raise ValueError("Choose an existing field for joining consecutive pages.")
        if not self.dictionaries.keys() <= names:
            raise ValueError("A dictionary refers to an unknown field.")
        return self

    def json_schema(self) -> dict[str, Any]:
        def convert(field: FieldSpec) -> dict[str, Any]:
            typemap = {"string": "string", "text": "string", "date": "string", "identifier": "string",
                       "integer": "integer", "number": "number", "boolean": "boolean", "object": "object", "array": "array"}
            typ = field.type.lower()
            if typ == "array":
                item_schema = convert(field.items) if field.items else {"type": ["string", "null"]}
                result = {"type": "array", "items": item_schema}
            elif typ == "object" or field.properties:
                props = {x.name: convert(x) for x in field.properties}
                result = {"type": "object", "properties": props, "required": [x.name for x in field.properties], "additionalProperties": False}
            else:
                result = {"type": typemap.get(typ, "string")}
            if result.get("type") in ("string", "integer", "number", "boolean", "object", "array"):
                result["type"] = [result["type"], "null"]
            notes = [field.description or field.name]
            if field.required: notes.append("Client marks this field required; return null if missing or illegible, never invent it.")
            if field.format: notes.append("Requested format: " + field.format)
            if field.historical_spelling: notes.append("Historical spelling rule: " + field.historical_spelling)
            if field.missing_value is not None: notes.append("Client missing-value marker: " + str(field.missing_value))
            result["description"] = " ".join(notes)
            return result
        props = {f.name: convert(f) for f in self.fields}
        envelope_description = "Return every distinct record visible; zero or multiple records are allowed."
        if self.multiple_records_per_image:
            envelope_description += " The client explicitly expects multiple records per image when present."
        if self.nested_and_repeating:
            envelope_description += " Preserve nested and repeating structures defined by the field schema."
        return {"type": "object", "properties": {"records": {"type": "array", "description": envelope_description, "items": {"type": "object", "properties": props,
                "required": list(props), "additionalProperties": False}}}, "required": ["records"], "additionalProperties": False}

    def validator(self):
        # Internal Python field names stay safe while aliases preserve client names.
        def annotation(field: FieldSpec):
            kind = field.type.lower()
            if field.properties or kind == "object":
                nested = create_model("NestedRecord", __config__=ConfigDict(extra="forbid"),
                    **{f"field_{i}": (annotation(child), Field(..., alias=child.name)) for i, child in enumerate(field.properties)})
                return nested | None
            if kind == "array":
                inner = annotation(field.items) if field.items else str | None
                return list[inner] | None
            return {"integer": int | None, "number": float | int | None, "boolean": bool | None}.get(kind, str | None)
        return create_model("ExtractedRecord", __config__=ConfigDict(extra="forbid"),
            uncertain_fields=(list[str], Field(default_factory=list, alias="_uncertain")),
            evidence_excerpts=(list[str], Field(default_factory=list, alias="_evidence")),
            subtype_hint=(str | None, Field(default=None, alias="subtype")),
            **{f"field_{i}": (annotation(field), Field(..., alias=field.name)) for i, field in enumerate(self.fields)})
