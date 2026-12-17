"""Local project scoping, legacy checkpoint recovery and reference-driven compilation."""
import hashlib
import json
import re
import tempfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from defusedxml import ElementTree as ET
from openpyxl.utils import column_index_from_string, get_column_letter

from .documents import BOOKS, read_document
from .guidelines import inspect_xlsx_guideline, NS_MAIN
from .schemas import ExtractionSpec

VERSION = "reference-v1"
CODE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{1,6}\d{0,4}[_-](?=[A-Za-z0-9]*\d)[A-Za-z0-9]{2,8})(?=_\(|[^\w]|$)", re.I)
SERIES = re.compile(r"\(([\d_]+)\)")
PLACEHOLDER = re.compile(r"Worksheet: .*?; row \d+: [A-Z]+\d+=\[stored locally as an exclusion-list value\]")


def _constraint_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else number


def unique(items):
    return list(dict.fromkeys(i for i in items if i))


def norm(value):
    return re.sub(r"[\W_\u200b]+", "", value.casefold())


def chunks(sections):
    """Keep byte-for-byte compatibility with sections-v3, including long rows."""
    for section in sections:
        current, chars = [], 0
        for line in section.splitlines() or [section]:
            while len(line) > 8000:
                if current:
                    yield "\n".join(current)
                    current, chars = [], 0
                yield line[:8000]
                line = line[8000:]
            if chars + len(line) + 1 > 8000 and current:
                yield "\n".join(current)
                current, chars = [], 0
            chars += len(line) + int(bool(current))
            current.append(line)
        if current:
            yield "\n".join(current)


def split_text(text):
    mid = len(text)//2
    boundaries = [m.end() for m in re.finditer(r"\n|[.!?] +| ", text) if mid//2 < m.end() < mid+mid//2]
    lines = [p for p in boundaries if text[p-1] == "\n"]
    cut = min(lines or boundaries or [mid], key=lambda x: abs(x-mid))
    return text[:cut], text[cut:]


def text_key(text):
    return hashlib.sha256(("text:" + text).encode()).hexdigest()


def split_projects(text):
    blocks, common = {}, []
    active = common
    for line in text.splitlines():
        refs = CODE.findall(line) if re.match(r"^\s*#*\s*(?:project|specification)\b", line, re.I) else []
        if len(refs)>1:
            raise ValueError("Separate project headings are required for a text guideline.")
        if refs:
            active = blocks.setdefault(refs[0].upper(), [])
        else:
            active.append(line)
    return blocks, common


def inspect_source(path, name, settings):
    suffix = Path(name).suffix.lower()
    if suffix not in BOOKS:
        data=read_document(path,name,settings,settings.storage_dir/"projects"/VERSION/"media")
        blocks, common=split_projects(data["text"]) if not data["structured"] else ({},[])
        return {**data,"projects":list(blocks),"blocks":blocks,"common":common}
    with tempfile.TemporaryDirectory(dir=settings.storage_dir) as work:
        inspection = inspect_xlsx_guideline(path, Path(work), settings)
    # Read fill IDs for conditional keying rules, without loading embedded bitmaps into openpyxl.
    yellow = []
    with zipfile.ZipFile(path) as archive:
        if "xl/styles.xml" in archive.namelist():
            root = ET.fromstring(archive.read("xl/styles.xml"))
            fills = root.find(NS_MAIN+"fills")
            for n, xf in enumerate(root.findall(NS_MAIN+"cellXfs/"+NS_MAIN+"xf")):
                idx = int(xf.get("fillId", "0"))
                if fills is not None and idx < len(fills):
                    fg = fills[idx].find(".//"+NS_MAIN+"fgColor")
                    if fg is not None and (fg.get("rgb", "").upper().endswith("FFFF00") or fg.get("indexed") == "13"):
                        yellow.append(str(n))
    rows = inspection.cell_rows
    projects, series = [], defaultdict(list)
    for sheet, entries in rows.items():
        for number, cells in entries:
            for value, _, _ in cells.values():
                if number > 8 and not re.search(r"project|specification|instructions", value, re.I):
                    continue
                for code in CODE.findall(value):
                    if re.search(r"project|guideline|specification|instructions|series", value, re.I) or CODE.fullmatch(value):
                        projects.append(code.upper())
                        for group in SERIES.findall(value):
                            series[code.upper()].extend(group.split("_"))
        projects.extend(c.upper() for c in CODE.findall(sheet))
    for code in series:
        series[code] = unique(series[code])
    return {"rows": rows, "sections": inspection.sections, "projects": unique(projects),
            "series": series, "yellow": yellow, "formatting": inspection.formatting_notes,
            "warnings": inspection.warnings + (inspection.unresolved_visuals or []),
            "visuals": [{"sha256": v.checksum, **p} for v in inspection.visual_examples for p in v.placements],
            "exclusions": inspection.exclusion_lists or []}


def inspect_reference(wb):
    """Keep positional column identities even for repeated or case-only names."""
    sheets, columns, examples = [], [], []
    for ws in wb.worksheets:
        # Prefer a table or a row of labels over a merged title.
        table = next(iter(ws.tables.values()), None)
        candidates = list(ws.iter_rows(max_row=min(ws.max_row, 30)))
        start = next((i for i, row in enumerate(candidates, 1) if any(c.value is not None for c in row)), 1)
        if table:
            from openpyxl.utils.cell import range_boundaries
            start = range_boundaries(table.ref)[1]
        elif sum(c.value is not None for c in candidates[start-1]) == 1:
            start = next((i for i, row in enumerate(candidates, 1) if sum(c.data_type == 's' and c.value is not None for c in row) > 1), start)
        headers = [str(c.value) if c.value is not None else "" for c in ws[start]]
        named = [(n, h) for n, h in enumerate(headers, 1) if h.strip()]
        if not named:
            continue
        entry = {"name": ws.title, "headers": headers, "header_row": start, "data_start_row": start + 1,
                 "example_count": 0, "freeze": str(ws.freeze_panes) if ws.freeze_panes else None,
                 "column_widths": {k: d.width for k, d in ws.column_dimensions.items() if d.width},
                 "merged": [str(r) for r in ws.merged_cells.ranges], "tables": [t.ref for t in ws.tables.values()],
                 "formulas": [c.coordinate for row in ws.iter_rows(max_row=start) for c in row if c.data_type == "f"]}
        sheets.append(entry)
        items = []
        for n, h in named:
            sample = ws.cell(start+1, n)
            col = {"sheet": ws.title, "index": n, "header": h, "address": f"{ws.title}!{get_column_letter(n)}",
                   "letter": get_column_letter(n), "format": sample.number_format, "style": sample.style_id,
                   "types": [], "blanks": 0,
                   "markers": [], "zero_padded": bool(re.fullmatch("00+", sample.number_format)),
                   "group": re.sub(r"\s*\d+$", "", h).strip(), "repeated": headers.count(h)>1}
            columns.append(col)
            items.append(col)
        seen = set()
        for row in ws.iter_rows(min_row=start+1):
            if not any(c.value is not None for c in row):
                continue
            entry["example_count"] += 1
            example, kind = {}, ""
            for col in items:
                cell = row[col["index"]-1]
                value = cell.value
                if value is None:
                    col["blanks"] += 1
                    continue
                if cell.data_type not in col["types"]:
                    col["types"].append(cell.data_type)
                val = str(value)
                if val.casefold() in ("n/a", "unknown", "null", "-", "?", "blank"):
                    col["markers"] = unique([*col["markers"], val])
                if re.match(r"^0\d", val):
                    col["zero_padded"] = True
                if norm(col["header"]) in ("doctype", "documenttype", "eventtype") and not kind:
                    kind = val
                # Show the model shape, co-occurrence, casing and widths, never literal client evidence.
                example[col["address"]] = "".join("9" if c.isdigit() else "X" if c.isupper() else "x"
                                                   if c.isalpha() else c for c in val[:128])
            if kind not in seen and len(seen) < 100:
                examples.append({"kind": kind, "shape": example})
                seen.add(kind)
    if not columns:
        raise ValueError("Reference workbook needs at least one header.")
    if len(columns)>100:
        raise ValueError("Reference contains over 100 populated columns. Select a workbook with at most 100 output fields. No columns were discarded.")
    counts = Counter(c["header"] for c in columns)
    for c in columns:
        h = c["header"]
        c["key"] = h if counts[h] == 1 and not h.startswith("_") else c["address"]+" "+h
    return {"sheets": sheets, "columns": columns, "examples": examples}


def scoped_rows(source, selected):
    """Resolve per-column project headers and per-series sheets. Quarantine unknown ownership."""
    codes = source["projects"]
    series = source["series"]
    scoped, isolated, warnings = {}, [], []
    for sheet, entries in source["rows"].items():
        explicit = [c for c in codes if c in sheet.upper()]
        ids = set(re.findall(r"\d{4,}", sheet))
        owners = explicit or [c for c in codes if ids.intersection(series.get(c, []))]
        if len(codes) <= 1 or owners == [selected]:
            scoped[sheet] = entries
            isolated.append(sheet)
            continue
        if owners:
            continue
        anchors, labels = [], []
        for row, cells in entries:
            for col, (value, _, _) in cells.items():
                idx = column_index_from_string(col)
                if re.search(r"project\s*id\s*:?\s*$", value, re.I):
                    labels.append((row, idx))
                refs = [c for c in codes if c in [s.upper() for s in CODE.findall(value)]]
                if len(refs) == 1 and (row <= 8 or re.search(r"project|specification|instructions", value, re.I)):
                    anchors.append((row, idx, refs[0]))
        # A repeated Project ID table sometimes omits one ID. Only infer by elimination, flag for approval.
        if len(labels) == len(codes) and len({x for _, x in labels}) == len(labels):
            identified = {x: code for n, x in labels for r, j, code in anchors if r == n and x <= j <= x+1}
            missing = set(codes)-set(identified.values())
            if len(missing) == 1 and len(identified) == len(labels)-1:
                for _, x in labels:
                    if x not in identified:
                        identified[x] = next(iter(missing))
                        warnings.append(f"Confirm {sheet} from column {get_column_letter(x)} belongs to {identified[x]}. Its project ID is blank.")
            if len(identified) == len(codes):
                anchors = [(1, x, code) for x, code in identified.items()]
        if not anchors:
            continue
        kept = []
        for row, cells in entries:
            subset = {}
            for col, cell in cells.items():
                idx = column_index_from_string(col)
                eligible = [(r, x, c) for r, x, c in anchors if r <= row and x <= idx]
                if eligible and max(eligible)[2] == selected:
                    subset[col] = cell
            if subset:
                kept.append((row, subset))
        if kept:
            scoped[sheet] = kept
            if {code for _, _, code in anchors} == {selected} and anchors[0][0] == 1:
                isolated.append(sheet)
    return scoped, isolated, warnings


def checkpoint_parts(source, saved, isolated):
    """Only consume exact matching section content with unambiguous ownership."""
    eligible = set(isolated)
    indexed = {row[0]: row[1] for row in saved}
    def lookup(part, depth=0):
        key = text_key(part)
        if key in indexed:
            yield key, indexed[key]
        elif depth < 2 and len(part) >= 800:
            for half in split_text(part):
                yield from lookup(half, depth+1)
    for section in source["sections"]:
        match = re.match(r"Worksheet: (.*?); row \d+:|Worksheet '(.+?)' contains", section)
        if not match:
            continue
        sheet = match[1] or match[2]
        clean = "\n".join(l for l in section.splitlines() if not PLACEHOLDER.fullmatch(l.strip()))
        for part in chunks([clean] if clean else []):
            for key, raw in lookup(part):
                yield key, sheet, ExtractionSpec.model_validate_json(raw) if sheet in eligible else None


def compile_guide(source, selected, saved):
    if "documents" in source:
        parts = []
        for document in source["documents"]:
            local_projects = document.get("projects", [])
            local_selected = selected if selected in local_projects else (
                local_projects[0] if len(local_projects) == 1 else "")
            parts.append((document["name"], compile_guide(document["source"], local_selected,
                                                          document.get("saved", []))))
        return merge_guides(parts)
    defs, validations, classes, notes, refs = {}, {}, {}, [], []
    rules, warnings, visuals, exclusions, highlights, prefixes = [], [], [], [], [], []
    policies = {}
    def define(label, description="", **attrs):
        label = label.replace("\u200b", "").strip()
        if label:
            item = defs.setdefault(label, {"name": label})
            if description:
                item["description"] = description
            item.update(attrs)
    if "text" in source:
        data = source.get("structured") or {}
        warnings.extend(source.get("warnings",[]))
        if len(source["projects"])<=1:
            visuals = [{k:v for k,v in item.items() if k!="context"} for item in source.get("visuals",[])]
        elif source.get("visuals"):
            warnings.append("Check the original for visuals that could not be safely assigned to one project.")
        for field in data.get("fields", []):
            defs[field["name"]] = field
        schema = data.get("extraction_schema", data.get("schema", data))
        if not data.get("fields") and isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
            required = set(schema.get("required", []))
            for name, attrs in schema["properties"].items():
                if not isinstance(attrs, dict):
                    continue
                field_type = attrs.get("type", "string")
                if isinstance(field_type, list):
                    field_type = next((item for item in field_type if item != "null"), "string")
                defs[name] = {"name": name, "description": attrs.get("description", ""),
                              "type": field_type, "required": name in required}
        policies = {k:data[k] for k in ("language_policy","missing_value","adjacent_record_key",
                                        "allow_empty_records","dictionaries") if k in data}
        if data:
            rules = list(data.get("rules",[]))
            for exclusion in data.get("exclusion_lists",[]):
                if not isinstance(exclusion,dict) or not isinstance(exclusion.get("values"),list):
                    raise ValueError("Each exclusion list must contain an array of values.")
                exclusions.append(exclusion)
        else:
            blocks = source.get("blocks",{})
            lines = source.get("common",[])+blocks.get(selected,[]) if blocks else source["text"].splitlines()
            table = []
            current_class = None
            for raw in lines:
                line = re.sub(r"^#{1,6}\s+|^[-*?]\s+","",raw.strip()).strip()
                if not line:
                    table = []
                    continue
                parts = [v.strip().strip("*") for v in line.strip("|").split("|")]
                label = norm(parts[0])
                if len(parts)>1:
                    if all(re.fullmatch(r"[-: ]*",v) for v in parts):
                        continue
                    if label in ("fieldlabel","field","fieldname","column","header","attribute","name"):
                        table = parts
                        continue
                    if table:
                        attrs = {norm(k):v for k,v in zip(table,parts) if v}
                        description = " ".join(v if i==1 else f"{table[i]}: {v}" if i<len(table) else v
                                               for i,v in enumerate(parts[1:],1) if v)
                        options = {}
                        if norm(attrs.get("required","")) in ("yes","true","required","y","1"):
                            options["required"]=True
                        if attrs.get("format"):
                            options["format"]=attrs["format"]
                        if attrs.get("fieldname") and norm(table[0])=="fieldlabel":
                            options["alias"]=attrs["fieldname"]
                        for key, value in attrs.items():
                            if not value:
                                continue
                            if key in ("allowedvalues", "allowed", "allowedoptions"):
                                options["allowed_values"] = [x.strip() for x in re.split(r"[,;/|]", value) if x.strip()]
                            elif key in ("min", "minimum", "minvalue", "minlength", "minlen"):
                                options["min"] = _constraint_number(value)
                            elif key in ("max", "maximum", "maxvalue", "maxlength", "maxlen"):
                                options["max"] = _constraint_number(value)
                            elif key in ("regex", "pattern"):
                                options["regex"] = value
                            elif key in ("zeropad", "zeropadwidth", "padwidth", "width") and value.isdigit():
                                options["zero_pad_width"] = int(value)
                        define(parts[0],description,**options)
                        validations[parts[0]]=attrs
                        if current_class:
                            classes[current_class]["fields"].append(parts[0])
                        continue
                else:
                    table=[]
                pair = re.fullmatch(r"([^:]{1,90}):\s*(.+)",line)
                if pair:
                    field = pair[1].strip("* ")
                    value = pair[2].strip("* ")
                    if norm(field) in ("documenttype","recordtype","classification","doctype"):
                        current_class=value
                        classes.setdefault(value,{"description":value,"rules":[],"fields":[],"examples":[]})
                        continue
                    if norm(field) in ("excludefilenameprefixes","excludeprefixes","excludedfilenameprefixes"):
                        exclusions.append({"name":field,"match_mode":"filename_prefix","leading_zero_policy":"exact",
                                           "values":[x.strip() for x in re.split("[,;]",value) if x.strip()]})
                        continue
                    if norm(field) not in ("rules","rule","instructions","note","notes","example","examples"):
                        define(field,value)
                        if current_class:
                            classes[current_class]["fields"].append(field)
                if current_class:
                    classes[current_class]["rules"].append(line)
                else:
                    rules.append(line)
        if not any((rules,defs,classes,exclusions)):
            raise ValueError("No instructions in this section.")
    else:
        scoped, isolated, warnings = scoped_rows(source, selected)
        warnings.extend(source["warnings"])
        if not scoped:
            raise ValueError("No sections could be safely assigned to this specification.")
        for sheet, entries in scoped.items():
            table, header, doc = "", [], ""
            if entries and sheet in isolated:
                first = next(iter(entries[0][1].values()))[0].strip()
                if any(any(norm(v[0]) == "description" for v in cells.values()) for _, cells in entries[:5]):
                    doc = first
                    classes[doc] = {"sheet": sheet, "rules": [], "fields": [], "examples": []}
            for row, cells in entries:
                values = [v[0].strip() for v in cells.values() if v[0].strip()]
                if not values:
                    continue
                label = values[0].replace("\u200b", "").strip()
                if doc:
                    info = classes[doc]
                    if norm(label) == "description":
                        info["description"] = " ".join(values[1:])
                    elif norm(label) in ("fieldlabel", "fieldname"):
                        table = "audit"
                    elif "example" in label.casefold():
                        table = "example"
                    elif table == "audit":
                        info["fields"].append(label)
                    elif table == "example":
                        if not any(e["worksheet"]==sheet for e in source["exclusions"]):
                            info["examples"].append(values)
                    elif len(values)>1 and all(len(v)<40 for v in values):
                        info.setdefault("matrix", []).append(values)
                    elif len(" ".join(values)) > 25:
                        info["rules"].append(" ".join(values))
                    continue
                if norm(label) in ("fieldlabel", "field", "fieldname", "column", "header") and len(values)>1:
                    header = list(cells)
                    table = "validation" if norm(values[1]) == "fieldname" else "definitions"
                    continue
                if table and header[0] in cells and header[1] in cells:
                    text = cells[header[1]][0].strip()
                    if table == "validation":
                        define(label, alias=text)
                        validations[label] = {k: v[0] for k, v in cells.items()}
                        if any(v[1] in source["yellow"] for v in cells.values()):
                            highlights.append(label)
                    else:
                        define(label, text)
                elif table and len(values)==1 and re.match(r"^[\d]+\.[\w.]+$", label):
                    prefixes.append(label)
                elif not any(c in " ".join(values).upper() for c in source["projects"]):
                    if len(values) == 1 and table == "validation" and "highlight" in label.lower():
                        notes.append(label)
                    elif not table or len(" ".join(values))>25:
                        rules.append(" ".join(values))
        for key, sheet, result in checkpoint_parts(source, saved, isolated):
            refs.append({"key": key, "sheet": sheet, "applied": result is not None})
            if result is None:
                continue
            target = next((c for c in classes.values() if c["sheet"] == sheet), None)
            if target:
                target["rules"] = unique(target["rules"] + result.rules)
                target["interpreted_fields"] = [f.model_dump(exclude_none=True) for f in result.fields] + target.get("interpreted_fields", [])
            else:
                rules.extend(result.rules)
                for f in result.fields:
                    defs.setdefault(f.name, f.model_dump(exclude_none=True))
        for entry in source["exclusions"]:
            if entry["worksheet"] not in isolated:
                continue
            padded = any(re.search(r"zero.?padded|ignore leading zero", s, re.I) for s in entry["values"])
            exclusions.append({**entry, "leading_zero_policy":"strip" if padded else "exact",
                               "values":[s for s in entry["values"] if len(s.split()) < 8]})
        visuals = [{k:v for k,v in p.items() if k!="context"} for p in source["visuals"] if p["sheet"] in isolated]
        if visuals:
            warnings.append(f"{len(visuals)} embedded visual placements preserved. Check image-only instructions and arrows in the original.")
        if highlights and notes:
            warnings.append("Confirm conditional fields "+", ".join(highlights)+" and batch prefixes "+", ".join(prefixes)+".")
        if len(source["projects"])>1:
            warnings.append("Only scoped sections are active. Excluded or unassigned sheets: "+", ".join(k for k in source["rows"] if k not in scoped))
        if not defs and not classes and not rules and not exclusions and not visuals:
            raise ValueError("No extraction instructions found in the selected project.")
    return {"definitions": defs, "classification": classes, "validation": validations, "rules": unique(rules),
            "warnings": unique(warnings), "placements": visuals, "checkpoints": refs, "exclusion_lists": exclusions,
            "conditional_fields": highlights if notes else [], "prefixes": prefixes, "policies": policies}


def merge_guides(parts):
    """Combine independent guideline sources while retaining and flagging conflicts."""
    merged = {"definitions": {}, "classification": {}, "validation": {}, "rules": [],
              "warnings": [], "placements": [], "checkpoints": [], "exclusion_lists": [],
              "conditional_fields": [], "prefixes": [], "policies": {}}
    for name, part in parts:
        for label, definition in part["definitions"].items():
            old = merged["definitions"].get(label)
            if old and old != definition:
                merged["warnings"].append(f"Conflicting definitions for {label} in {name}; review both source documents.")
                descriptions = unique([old.get("description", ""), definition.get("description", "")])
                merged["definitions"][label] = {**old, **definition,
                    "description": "\n".join(descriptions)}
            else:
                merged["definitions"][label] = definition
        for label, classification in part["classification"].items():
            if label in merged["classification"]:
                old = merged["classification"][label]
                merged["classification"][label] = {
                    **old, **classification,
                    "rules": unique(old.get("rules", []) + classification.get("rules", [])),
                    "fields": unique(old.get("fields", []) + classification.get("fields", [])),
                }
            else:
                merged["classification"][label] = classification
        for label, validation in part["validation"].items():
            if label in merged["validation"] and merged["validation"][label] != validation:
                merged["warnings"].append(f"Conflicting validation rules for {label} in {name}; review both source documents.")
            merged["validation"].setdefault(label, validation)
        merged["rules"].extend(part["rules"])
        merged["warnings"].extend(f"{name}: {warning}" for warning in part["warnings"])
        merged["placements"].extend(part["placements"])
        merged["checkpoints"].extend({**checkpoint, "source": name} for checkpoint in part["checkpoints"])
        merged["exclusion_lists"].extend(part["exclusion_lists"])
        merged["conditional_fields"].extend(part["conditional_fields"])
        merged["prefixes"].extend(part["prefixes"])
        for key, value in part["policies"].items():
            if key in merged["policies"] and merged["policies"][key] != value:
                merged["warnings"].append(f"Conflicting {key} policies in {name}; review before approval.")
            else:
                merged["policies"][key] = value
    for key in ("rules", "warnings", "conditional_fields", "prefixes"):
        merged[key] = unique(merged[key])
    return merged


def suggest_columns(guide, reference):
    definitions = guide["definitions"]
    result = {}
    for col in reference["columns"]:
        h = col["header"]
        hits = [k for k, d in definitions.items() if h in (k, d.get("alias"), d.get("output_column"))]
        if not hits and not any(norm(h)==norm(other["header"]) and h!=other["header"] for other in reference["columns"]):
            hits = [k for k, d in definitions.items() if any(norm(h)==norm(v) for v in (k, d.get("alias"), d.get("output_column")) if v)]
        if norm(h) in ("imagename", "sourcefilename", "filename") and not hits:
            choice = "@filename"
        elif len(hits) == 1 and not col["repeated"]:
            choice = hits[0]
        else:
            choice = ""
        result[col["key"]] = choice
    return result
