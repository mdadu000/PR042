"""Guidelines-as-code: pure, deterministic rule checks compiled from a spec.

Design 2 from the addendum: the compiled spec stores a declarative rule table,
and this small local interpreter runs it on every model response. Structure is
still validated by the dynamic Pydantic model in schemas.py. No network call.

A rule check returns (normalized_value, reason_code | None). Overall field
validation returns (value, reason). The caller sets rejected values to None
and keeps the raw model value in a debug column (never in the workbook).
"""
from __future__ import annotations

import re
from typing import Any

RULES_VERSION = "rules-v2"

DATE_FORMATS: dict[str, tuple[re.Pattern[str], str]] = {
    "yyyy-mm-dd": (re.compile(r"^\d{4}-\d{2}-\d{2}$"), "%Y-%m-%d"),
    "dd/mm/yyyy": (re.compile(r"^\d{2}/\d{2}/\d{4}$"), "%d/%m/%Y"),
    "mm/dd/yyyy": (re.compile(r"^\d{2}/\d{2}/\d{4}$"), "%m/%d/%Y"),
    "dd-mm-yyyy": (re.compile(r"^\d{2}-\d{2}-\d{4}$"), "%d-%m-%Y"),
    "yyyy/mm/dd": (re.compile(r"^\d{4}/\d{2}/\d{2}$"), "%Y/%m/%d"),
    "yyyy": (re.compile(r"^\d{4}$"), None),
}


class RuleError(Exception):
    """Internal type marker; never exposed to the UI."""


def normalize_rule_field(field: dict[str, Any]) -> dict[str, Any]:
    """Deterministic rule row for one spec field (compact JSON-friendly)."""
    width = field.get("zero_pad_width")
    if width is None and field.get("zero_padded"):
        width = field.get("zero_pad_width") or _pad_width(field.get("format"))
    allowed = field.get("allowed_values")
    if allowed is not None and not isinstance(allowed, list):
        allowed = [allowed]
    return {
        "field_id": field.get("field_id") or field["name"],
        "name": field["name"],
        "header": field.get("header") or field.get("output_column") or field["name"],
        "binding": field.get("binding"),
        "sheet": field.get("sheet"),
        "column_index": field.get("column_index"),
        "column_letter": field.get("column_letter"),
        "type": (field.get("type") or "string").lower(),
        "required": bool(field.get("required")),
        "format": field.get("format"),
        "zero_pad_width": width,
        "allowed_values": allowed,
        "min": field.get("min"),
        "max": field.get("max"),
        "regex": field.get("regex"),
        "description": field.get("description") or "",
        "skip_output": bool(field.get("skip_output")),
    }


def build_rule_table(spec: dict[str, Any]) -> dict[str, Any]:
    """Compile an ExtractionSpec (plus workbook map) into a deterministic rule table."""
    fields = [normalize_rule_field(f) for f in spec.get("fields", [])]
    fields.sort(key=lambda f: (f.get("sheet") or "", f.get("column_index") or 0))
    return {
        "rules_version": RULES_VERSION,
        "guideline_digest": spec.get("guideline_digest") or spec.get("guideline_revision"),
        "reference_sha256": spec.get("reference_sha256"),
        "p14_042": spec.get("p14"),
        "fields": fields,
        "column_map": spec.get("column_map", []),
        "adjacent_record_key": spec.get("adjacent_record_key"),
        "duplicate_policy": spec.get("duplicate_policy") or "skip",
        "conditional_fields": spec.get("conditional_fields", []),
        "prefixes": spec.get("prefixes", []),
    }


def _pad_width(fmt: Any) -> int | None:
    if isinstance(fmt, str) and re.fullmatch(r"0+", fmt.strip()):
        return len(fmt.strip())
    return None


def _evidence_text(evidence: Any) -> str:
    if isinstance(evidence, list):
        text = " ".join(str(item) for item in evidence if item is not None)
    elif isinstance(evidence, str):
        text = evidence
    else:
        return ""
    return _fold(text)


def _fold(value: str) -> str:
    import unicodedata
    text = unicodedata.normalize("NFKD", str(value).replace("\u2019", "'"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text.strip()).casefold()


def check_type(kind: str, value: Any) -> str | None:
    if value is None:
        return None
    if kind in ("string", "text", "date", "identifier"):
        return None if isinstance(value, str) else "type_mismatch"
    if kind == "integer":
        return None if isinstance(value, int) and not isinstance(value, bool) else "type_mismatch"
    if kind == "number":
        return None if isinstance(value, (int, float)) and not isinstance(value, bool) else "type_mismatch"
    if kind == "boolean":
        return None if isinstance(value, bool) else "type_mismatch"
    return None


def check_format(fmt: Any, value: Any) -> str | None:
    if value is None or not isinstance(fmt, str) or not fmt.strip():
        return None
    key = fmt.strip().casefold()
    if key in DATE_FORMATS:
        pattern, _ = DATE_FORMATS[key]
        return None if isinstance(value, str) and pattern.fullmatch(value) else "format_mismatch"
    if key in ("digits", "numeric", "int", "integer"):
        return None if isinstance(value, str) and value.isdigit() else "format_mismatch"
    if key in ("alpha", "letters"):
        return None if isinstance(value, str) and value.isalpha() else "format_mismatch"
    if key == "uppercase":
        return None if isinstance(value, str) and value == value.upper() else "format_mismatch"
    if key == "lowercase":
        return None if isinstance(value, str) and value == value.lower() else "format_mismatch"
    if re.fullmatch(r"0+", fmt.strip()):
        return None if isinstance(value, str) and value.isdigit() else "format_mismatch"
    # Free-text formats from a guideline are descriptive, not a strict regex.
    return None


def check_zero_pad(width: Any, value: Any) -> str | None:
    if value is None or width is None:
        return None
    try:
        width = int(width)
    except (TypeError, ValueError):
        return None
    if width <= 0 or not isinstance(value, str):
        return None
    if value.isdigit() and len(value) != width:
        return "zero_pad_mismatch"
    return None


def check_allowed(allowed: Any, value: Any) -> str | None:
    if value is None or not allowed:
        return None
    return None if value in allowed or str(value) in [str(item) for item in allowed] else "not_allowed"


def check_range(value: Any, minimum: Any, maximum: Any, kind: str) -> str | None:
    if value is None:
        return None
    if minimum is None and maximum is None:
        return None
    if kind in ("integer", "number"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = value
    else:
        number = len(value) if isinstance(value, str) else None
    if number is None:
        return None
    try:
        low = float(minimum) if minimum is not None else None
        high = float(maximum) if maximum is not None else None
    except (TypeError, ValueError):
        return None
    if low is not None and number < low:
        return "out_of_range"
    if high is not None and number > high:
        return "out_of_range"
    return None


def check_regex(pattern: Any, value: Any) -> str | None:
    if value is None or not pattern or not isinstance(pattern, str):
        return None
    try:
        if re.fullmatch(pattern, str(value)) is None:
            return "regex_mismatch"
    except re.error:
        return None
    return None


def check_evidence(value: Any, evidence: Any) -> str | None:
    """Only enforced when the model supplied evidence excerpts."""
    if value is None:
        return None
    text = _evidence_text(evidence)
    if not text:
        return None
    if isinstance(value, (dict, list)):
        return None
    plain = _fold(str(value))
    if not plain:
        return None
    if plain in text:
        return None
    # Allow separators to differ (e.g. "007" vs "N° 007" evidence).
    compact = re.sub(r"[^\w]", "", plain)
    if compact and compact in re.sub(r"[^\w]", "", text):
        return None
    return "not_in_evidence"


def check_example_mask(value: Any, shapes: list[str], evidence: Any = None) -> str | None:
    """Reject a value equal to the example mask unless it appears in evidence."""
    if value is None or not isinstance(value, str):
        return None
    if value not in shapes:
        return None
    return None if check_evidence(value, evidence) is None and _evidence_text(evidence) else "example_mask_value"


def validate_value(rule: dict[str, Any], value: Any, evidence: Any = None,
                   shapes: list[str] | None = None) -> tuple[Any, str | None]:
    """Run every field rule in a fixed order. Pure function."""
    if value is None:
        return None, None
    kind = rule.get("type", "string")
    for reason in (
        check_type(kind, value),
        check_format(rule.get("format"), value),
        check_zero_pad(rule.get("zero_pad_width"), value),
        check_allowed(rule.get("allowed_values"), value),
        check_range(value, rule.get("min"), rule.get("max"), kind),
        check_regex(rule.get("regex"), value),
        check_example_mask(value, shapes or [], evidence),
        check_evidence(value, evidence),
    ):
        if reason:
            return None, reason
    return value, None


def continuation_matches(previous: dict[str, Any] | None, current: dict[str, Any], key: str | None) -> bool:
    """True only when a continuation may merge into the previous record."""
    if not key or previous is None:
        return False
    old = previous.get(key)
    new = current.get(key)
    if old is None or new is None:
        return True
    if not isinstance(old, str) or not isinstance(new, str):
        return False
    return old.strip() != "" and old.strip() == new.strip()


def duplicate_action(policy: str, already_seen: bool) -> str:
    """Return 'keep', 'skip' or 'classify' for a byte-identical source file."""
    if not already_seen:
        return "keep"
    return "classify" if policy == "classify" else "skip"


def enforce_record(record: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    """Enforce every compiled field rule on a model record. Mutates record.

    Rejected values become None with a machine-readable reason in
    record["_unresolved_reasons"]; the raw value is kept in
    record["_raw_values"] for review only. Returns the list of new reasons.
    """
    reasons: list[str] = []
    raw: dict[str, Any] = record.setdefault("_raw_values", {}) if record.get("_raw_values") else {}
    if spec.get("p14"):
        # Project-specific compiled rules run first (scope, batch restriction, subtype/event normalization).
        from . import p14_042
        p14_reasons = p14_042.enforce_record(record, spec)
        nonblocking = {"batch_restricted", "out_of_scope", "non_data_record", "maiden_marker_missing"}
        for item in p14_reasons:
            reasons.append(item)
            code = item.split(":", 1)[1] if ":" in item else item
            if code in nonblocking:
                continue
            existing = record.get("_unresolved_reason") or ""
            note = f"P14_042 rule: {item}."
            if note not in existing:
                record["_unresolved_reason"] = (existing + " " + note).strip()
        if p14_reasons:
            record["_unresolved_reasons"] = list(dict.fromkeys([*(record.get("_unresolved_reasons") or []), *p14_reasons]))
    evidence = record.get("_evidence")
    example_shapes: dict[str, list[str]] = {}
    for example in spec.get("examples", []) or []:
        for address, shape in (example.get("shape") or {}).items():
            example_shapes.setdefault(address, []).append(shape)
    table = {f["field_id"]: f for f in build_rule_table(spec)["fields"]}
    for field in spec.get("fields", []):
        binding = field.get("binding")
        if binding in ("@filename", "@page", "@blank"):
            continue
        rule = table.get(field.get("field_id") or field["name"])
        if not rule:
            continue
        name = field["name"]
        value = record.get(name)
        shapes = example_shapes.get(field.get("address", ""), [])
        # P14_042 normalized codes/classifications are derived from source words and are not
        # literal substrings of the quoted evidence; the P14 rules already validated them.
        p14_codes = {"DocType", "RecordType", "HeaderLanguage", "Notes", "SelfGender", "SpouseGender",
                     "FatherIsDeceased", "MotherIsDeceased", "SpouseIsDeceased",
                     "FatherInLawIsDeceased", "MotherInLawIsDeceased"}
        field_id = field.get("field_id") or field["name"]
        p14_date = bool(spec.get("p14")) and field_id.endswith(("Day", "Month", "Year"))
        field_evidence = None if field_id in p14_codes or p14_date else evidence
        normalized, reason = validate_value({**rule, "name": name}, value, field_evidence, shapes)
        if not reason and p14_date and normalized is not None:
            from . import p14_042
            raw_value = (record.get("_raw_values") or {}).get(field_id)
            if not p14_042.evidence_contains_date(field_id, normalized, evidence, raw_value):
                reason = "not_in_evidence"
        if reason == "not_in_evidence" and spec.get("p14") and value is not None and str(value).strip().isdigit():
            from . import p14_042
            if p14_042.evidence_contains_number(value, evidence):
                normalized, reason = value, None
        if reason:
            record[name] = None
            if value is not None:
                raw[name] = value
            reasons.append(f"{name}:{reason}")
            issue = {
                "type_mismatch": f"Wrong type for {name}.",
                "format_mismatch": f"Format does not match the guideline for {name}.",
                "zero_pad_mismatch": f"Check leading zeros for {name}.",
                "not_allowed": f"Value is not allowed for {name}.",
                "out_of_range": f"Value is out of range for {name}.",
                "regex_mismatch": f"Value does not match the required pattern for {name}.",
                "not_in_evidence": f"Value for {name} is not in the quoted evidence.",
                "example_mask_value": f"Possible copied example mask for {name}.",
            }.get(reason, f"Invalid value for {name}.")
            existing = record.get("_unresolved_reason") or ""
            record["_unresolved_reason"] = (existing + " " + issue).strip()
        elif normalized != value:
            record[name] = normalized
    if raw or record.get("_raw_values"):
        record["_raw_values"] = {**raw, **(record.get("_raw_values") or {})}
    else:
        record.pop("_raw_values", None)
    if reasons:
        existing = record.get("_unresolved_reasons") or []
        record["_unresolved_reasons"] = list(dict.fromkeys([*existing, *reasons]))
    return reasons
