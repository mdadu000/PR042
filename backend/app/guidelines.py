"""Bounded local XLSX guideline inspection with streamed XML and media extraction."""
from __future__ import annotations

import posixpath
import shutil
import zipfile
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from defusedxml import ElementTree as SafeET
from PIL import Image, UnidentifiedImageError


NS_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
NS_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
NS_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
NS_DRAW = "{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}"
NS_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


@dataclass
class VisualExample:
    path: Path
    filename: str
    sheet: str
    row: int | None
    context: str
    size_bytes: int
    checksum: str = ""
    mime: str = "image/png"
    placements: list[dict[str, Any]] | None = None


@dataclass
class GuidelineInspection:
    sections: list[str]
    visual_examples: list[VisualExample]
    sheet_names: list[str]
    warnings: list[str]
    text_characters: int
    rows_read: int
    formatting_notes: list[str]
    nonempty_cells: int = 0
    raw_cell_text_characters: int = 0
    visual_placements: int = 0
    unique_media_discovered: int = 0
    images_reused: int = 0
    images_excluded: list[dict[str, str]] | None = None
    unresolved_visuals: list[str] | None = None
    sheets_with_text: list[str] | None = None
    exclusion_lists: list[dict[str, Any]] | None = None
    cell_rows: dict | None = None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _resolve(base: str, target: str) -> str:
    if target.startswith("/"):
        result = posixpath.normpath(target.lstrip("/"))
    else:
        result = posixpath.normpath(posixpath.join(base, target))
    if result == ".." or result.startswith("../") or result.startswith("/"):
        raise ValueError("Workbook contains an unsafe relationship path.")
    return result


def _pruned_ends(stream, target_tags: set[str]):
    """Yield selected end elements and detach them immediately from their parent."""
    stack=[]
    for event, element in SafeET.iterparse(stream, events=("start", "end")):
        if event == "start":
            stack.append(element)
            continue
        if element.tag in target_tags:
            yield element
            if len(stack)>1:
                try: stack[-2].remove(element)
                except ValueError: pass
            element.clear()
        if stack: stack.pop()


def _relationships(archive: zipfile.ZipFile, path: str) -> dict[str, str]:
    try:
        info=archive.getinfo(path)
        if info.file_size>32*1024*1024: raise ValueError("Workbook relationship metadata is too large.")
        with archive.open(path) as stream:
            result={}
            for item in _pruned_ends(stream,{f"{NS_PKG_REL}Relationship"}):
                if item.get("TargetMode")=="External": continue
                rid,target=item.get("Id"),item.get("Target")
                if rid and target: result[rid]=target
            return result
    except KeyError:
        return {}


def inspect_xlsx_guideline(path: Path, work_dir: Path, settings, progress=None) -> GuidelineInspection:
    """Read all instruction text locally; reject packages outside explicit resource bounds."""
    work_dir.mkdir(parents=True, exist_ok=True)
    max_total = settings.max_guideline_uncompressed_mb * 1024 * 1024
    max_xml = settings.max_guideline_xml_mb * 1024 * 1024
    max_image = settings.max_guideline_image_mb * 1024 * 1024
    max_image_total = settings.max_guideline_image_total_mb * 1024 * 1024
    warnings: list[str] = []
    sections: list[str] = []
    cell_rows = {}
    images: list[VisualExample] = []
    sheet_names: list[str] = []
    formatting_notes: list[str] = []
    text_chars = 0
    raw_cell_text_characters=0
    nonempty_cells=0
    rows_read = 0
    visual_placements=0
    images_reused=0
    excluded_visuals=[]
    unresolved_visuals=[]
    sheets_with_text=set()
    exclusion_lists=[]
    exclusion_text_chars=0
    media_by_path: dict[str,VisualExample]={}
    media_by_checksum: dict[str,VisualExample]={}
    unique_media_bytes=0

    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise ValueError("Guideline is not a valid XLSX ZIP package.") from None

    with archive:
        entries = archive.infolist()
        if len(entries) > 50_000:
            raise ValueError("Workbook has too many archive entries; it was rejected before extraction.")
        total_uncompressed = 0
        by_name = {}
        for info in entries:
            name = info.filename.replace("\\", "/")
            mode=(info.external_attr >> 16) & 0o170000
            if name.startswith("/") or "../" in f"/{name}" or info.flag_bits & 1 or mode==0o120000:
                raise ValueError("Workbook contains an unsafe or encrypted archive entry.")
            if info.is_dir():
                continue
            total_uncompressed += info.file_size
            if total_uncompressed > max_total:
                raise ValueError(f"Workbook expands beyond the configured {settings.max_guideline_uncompressed_mb} MB archive safety limit.")
            if info.file_size and info.file_size / max(info.compress_size, 1) > 200:
                raise ValueError("Workbook contains an archive entry with an unsafe compression ratio.")
            if name.lower().endswith((".xml", ".rels")) and info.file_size > max_xml:
                raise ValueError("Workbook contains an XML part larger than the configured safe limit.")
            if name in by_name:
                raise ValueError("Workbook contains duplicate archive paths.")
            by_name[name] = info
        if any("comment" in name.lower() or name.lower().startswith("xl/threadedcomments/") for name in by_name):
            warnings.append("Check comment placement and threaded replies in the original workbook. Only standard comment text is extracted.")
        if any(name.lower().startswith("xl/drawings/") and name.lower().endswith(".xml") for name in by_name):
            warnings.append("Check arrows and shape placement in the original workbook. Drawing text is read separately from the underlying images.")
        if any(name.lower().startswith("customxml/") for name in by_name):
            warnings.append("Custom XML package parts are present but are not interpreted as guideline instructions.")

        workbook_path = "xl/workbook.xml"
        if workbook_path not in by_name:
            raise ValueError("XLSX package is missing workbook.xml.")
        workbook_rels = _relationships(archive, "xl/_rels/workbook.xml.rels")
        sheet_parts: list[tuple[str, str]] = []
        with archive.open(workbook_path) as stream:
            for element in _pruned_ends(stream,{f"{NS_MAIN}sheet"}):
                name = element.get("name", "Sheet")
                rid = element.get(f"{NS_REL}id")
                target = workbook_rels.get(rid or "")
                if target:
                    part = _resolve("xl", target)
                    if part not in by_name:
                        raise ValueError("Workbook references a missing worksheet part.")
                    sheet_parts.append((name, part))
        if not sheet_parts:
            raise ValueError("Workbook contains no readable worksheets.")
        sheet_names = [name for name, _ in sheet_parts]
        if len(sheet_parts)>settings.max_guideline_sheets:
            raise ValueError(f"Workbook has {len(sheet_parts)} worksheets; configured safe limit is {settings.max_guideline_sheets}.")
        if progress: progress("reading",15,f"Found {len(sheet_parts)} worksheets; reading worksheet structure.")

        strings: list[str] = []
        shared_path = "xl/sharedStrings.xml"
        if shared_path in by_name:
            string_chars = 0
            with archive.open(shared_path) as stream:
                for element in _pruned_ends(stream,{f"{NS_MAIN}si"}):
                    value = "".join(child.text or "" for child in element.iter(f"{NS_MAIN}t"))
                    string_chars += len(value)
                    if string_chars > settings.max_guideline_text_chars:
                        raise ValueError("Shared workbook text exceeds the configured guideline text limit; nothing was silently truncated.")
                    strings.append(value)
                    if len(strings) > 2_000_000:
                        raise ValueError("Workbook has more than two million shared text entries.")

        # Find image anchors and table/formatting metadata before streaming worksheet rows.
        image_refs: dict[str, list[dict[str, Any]]] = {}
        table_refs: dict[str, list[str]] = {}
        annotations = {}
        note_chars = 0
        for name, sheet_part in sheet_parts:
            folder, basename = posixpath.split(sheet_part)
            rel_path = posixpath.join(folder, "_rels", basename + ".rels")
            rels = _relationships(archive, rel_path)
            notes = annotations[sheet_part] = []
            for rel in rels.values():
                comment_path=_resolve(folder,rel)
                if not re.search(r"/comments?\d*\.xml$|/comments/comment\d+\.xml$",comment_path,re.I):
                    continue
                if comment_path not in by_name:
                    continue
                with archive.open(comment_path) as stream:
                    for note in _pruned_ends(stream,{f"{NS_MAIN}comment"}):
                        addr = note.get("ref","")
                        value = "".join(t.text or "" for t in note.iter(f"{NS_MAIN}t")).strip()
                        if value:
                            note_chars+=len(value)
                            if note_chars>settings.max_guideline_text_chars:
                                raise ValueError("Workbook annotation text exceeds the guideline limit.")
                            notes.append((int(re.sub(r"\D","",addr) or 0), "Comment "+addr, value))
            drawing_ids: list[str] = []
            table_ids: list[str] = []
            with archive.open(sheet_part) as stream:
                for element in _pruned_ends(stream,{f"{NS_MAIN}drawing",f"{NS_MAIN}tablePart"}):
                    if element.tag == f"{NS_MAIN}drawing":
                        rid = element.get(f"{NS_REL}id")
                        if rid: drawing_ids.append(rid)
                    elif element.tag == f"{NS_MAIN}tablePart":
                        rid = element.get(f"{NS_REL}id")
                        if rid: table_ids.append(rid)
            refs: list[dict[str, Any]] = []
            for rid in drawing_ids:
                drawing = _resolve(folder, rels[rid])
                draw_rels = _relationships(archive, posixpath.join(posixpath.dirname(drawing), "_rels", posixpath.basename(drawing) + ".rels"))
                if drawing not in by_name:
                    continue
                if by_name[drawing].file_size>32*1024*1024:
                    warnings.append(f"Drawing metadata on worksheet '{name}' exceeds its safe size and was skipped.")
                    continue
                try:
                    anchors=[]
                    with archive.open(drawing) as stream:
                        for anchor in _pruned_ends(stream,{f"{NS_DRAW}twoCellAnchor",f"{NS_DRAW}oneCellAnchor",f"{NS_DRAW}absoluteAnchor"}):
                            start=anchor.find(f"{NS_DRAW}from/{NS_DRAW}row")
                            row=int(start.text)+1 if start is not None and start.text else None
                            for paragraph in anchor.iter(f"{NS_A}p"):
                                value="".join(part.text or "" for part in paragraph.iter(f"{NS_A}t")).strip()
                                if value:
                                    note_chars+=len(value)
                                    if note_chars>settings.max_guideline_text_chars:
                                        raise ValueError("Workbook annotation text exceeds the guideline limit.")
                                    notes.append((row or 0,"Drawing text",value))
                            for blip in anchor.iter(f"{NS_A}blip"):
                                image_rid=blip.get(f"{NS_REL}embed"); target=draw_rels.get(image_rid or "")
                                if target:
                                    col = anchor.findtext(f"{NS_DRAW}from/{NS_DRAW}col")
                                    refs.append({"path":_resolve(posixpath.dirname(drawing),target),"row":row,
                                                 "column":int(col)+1 if col is not None else None})
                except ValueError as exc:
                    if note_chars>settings.max_guideline_text_chars: raise
                    warnings.append(f"Invalid drawing anchor on worksheet '{name}'.")
                except Exception:
                    warnings.append(f"A drawing on worksheet '{name}' could not be read.")
                    continue
            visual_placements+=len(refs)
            if visual_placements>settings.max_guideline_visual_placements:
                raise ValueError(f"Workbook has more than {settings.max_guideline_visual_placements} visual placements; no placements were silently dropped.")
            image_refs[sheet_part] = refs
            for rid in table_ids:
                table_path = _resolve(folder, rels[rid])
                if table_path in by_name:
                    table_refs.setdefault(sheet_part, []).append(table_path)

        visual_placements=sum(len(refs) for refs in image_refs.values())
        unique_media_discovered=len({ref["path"] for refs in image_refs.values() for ref in refs})
        if visual_placements>settings.max_guideline_visual_placements:
            raise ValueError(f"Workbook has {visual_placements} visual placements; configured limit is {settings.max_guideline_visual_placements}.")
        if progress: progress("reading",15,f"Visual references discovered: {unique_media_discovered} unique media paths across {visual_placements} placements.")

        # Summarize workbook styles/number formats without loading a Workbook object.
        style_formats=[]
        if "xl/styles.xml" in by_name:
            if by_name["xl/styles.xml"].file_size>32*1024*1024:
                raise ValueError("Workbook styles metadata exceeds its 32 MB safety bound.")
            custom_formats: dict[str, str] = {}
            counts={"xf":0,"font":0,"fill":0,"border":0}
            used_formats=set()
            style_formats=[]
            with archive.open("xl/styles.xml") as stream:
                targets={f"{NS_MAIN}numFmt",f"{NS_MAIN}cellXfs",f"{NS_MAIN}font",f"{NS_MAIN}fill",f"{NS_MAIN}border"}
                for element in _pruned_ends(stream,targets):
                    if element.tag == f"{NS_MAIN}numFmt":
                        custom_formats[element.get("numFmtId", "")] = element.get("formatCode", "")
                    elif element.tag == f"{NS_MAIN}cellXfs":
                        style_formats=[custom_formats.get(xf.get("numFmtId","0"),"") for xf in element]
                        counts["xf"]=len(element)
                        used_formats.update(xf.get("numFmtId","0") for xf in element if xf.get("numFmtId","0")!="0")
                    else: counts[_local(element.tag)]+=1
            for kind,count in counts.items():
                formatting_notes.append(f"Workbook style entries ({kind}): {count}.")
            descriptions=[custom_formats.get(key,f"built-in format {key}") for key in sorted(used_formats)]
            if descriptions: formatting_notes.append("Workbook number formats: "+"; ".join(descriptions[:100]))

        nearby_by_sheet={}
        excluded_text_cells=set()
        for sheet_index,(sheet_name, sheet_part) in enumerate(sheet_parts,1):
            refs = image_refs.get(sheet_part, [])
            anchor_rows = [ref["row"] for ref in refs if ref["row"]]
            nearby: dict[int, list[str]] = {}
            run_lines: list[str] = []
            run_size = 0
            conditional_notes: list[str] = []
            styled_cells = 0
            normalized_sheet=re.sub(r"[^a-z0-9]","",sheet_name.casefold())
            named_exclusion=any(cue in normalized_sheet for cue in ("donotkey","exclusion","excludedfiles","ignorelist"))
            exclusion_col=None;exclusion_header_row=None;exclusion_values=[];exclusion_column_label=""
            exclusion_row_data=[]
            row_tags={f"{NS_MAIN}row",f"{NS_MAIN}conditionalFormatting"}
            with archive.open(sheet_part) as stream:
                for element in _pruned_ends(stream,row_tags):
                    if element.tag == f"{NS_MAIN}row":
                        rows_read += 1
                        if rows_read > 2_000_000:
                            raise ValueError("Workbook has more than two million rows; split it into smaller guideline workbooks.")
                        try: row_index = int(element.get("r", "0"))
                        except ValueError: row_index = 0
                        cells: list[str] = []
                        row_cells: dict[str,tuple[str,str,bool]]={}
                        for cell in element.findall(f"{NS_MAIN}c"):
                            address = cell.get("r", "")
                            column=re.match(r"[A-Z]+",address).group(0) if re.match(r"[A-Z]+",address) else address
                            style = cell.get("s")
                            if style and style != "0": styled_cells += 1
                            value = cell.find(f"{NS_MAIN}v")
                            formula = cell.find(f"{NS_MAIN}f")
                            if cell.get("t") == "s" and value is not None and value.text:
                                try: cell_text = strings[int(value.text)]
                                except (ValueError, IndexError): cell_text = ""
                            elif cell.get("t") == "inlineStr":
                                cell_text = "".join(item.text or "" for item in cell.iter(f"{NS_MAIN}t"))
                            else:
                                cell_text = value.text if value is not None and value.text else (formula.text if formula is not None else "")
                            is_formula=formula is not None
                            if cell_text and style and style.isdigit() and int(style)<len(style_formats):
                                fmt=style_formats[int(style)]
                                if re.fullmatch(r"0+",fmt) and re.fullmatch(r"\d+(?:\.0+)?",cell_text):
                                    digits=cell_text.split(".",1)[0];cell_text=digits.zfill(len(fmt))
                            if cell_text:
                                nonempty_cells+=1
                                raw_cell_text_characters+=len(cell_text)
                                cells.append(f"{address}={cell_text}")
                                row_cells[column]=(cell_text,style or "",is_formula)
                        if named_exclusion: exclusion_row_data.append((row_index,row_cells))
                        if not named_exclusion and exclusion_col is None and row_cells:
                            header_matches=[(col,val[0]) for col,val in row_cells.items() if len(val[0])<=120 and re.search(r"excluded? (?:file(?:name)?s?|prefixes)|filename prefixes|do.?not.?key list|ignore list",val[0],re.I)]
                            if header_matches and row_index<=10:
                                exclusion_col,exclusion_column_label=header_matches[0]
                                exclusion_header_row=row_index
                            elif named_exclusion:
                                exclusion_col=next(iter(row_cells));exclusion_column_label="filename prefix list"
                                exclusion_header_row=row_index
                        is_exclusion_data=not named_exclusion and exclusion_col is not None and exclusion_header_row is not None and row_index>exclusion_header_row
                        if is_exclusion_data and exclusion_col in row_cells:
                            value,style,formula_flag=row_cells[exclusion_col]
                            if not formula_flag:
                                exclusion_text_chars+=len(value)
                                if exclusion_text_chars>settings.max_guideline_text_chars:
                                    raise ValueError("Structured exclusion values exceed the configured safe text budget.")
                                if value.strip(): exclusion_values.append(value.strip())
                        if cells:
                            if not is_exclusion_data:
                                cell_rows.setdefault(sheet_name, []).append((row_index, row_cells))
                            sheets_with_text.add(sheet_name)
                            row_text = f"Worksheet: {sheet_name}; row {row_index}: " + " | ".join(cells)
                            if len(row_text) > settings.max_guideline_text_chars:
                                raise ValueError("A single worksheet row exceeds the configured text limit.")
                            text_chars += len(row_text)
                            if text_chars > settings.max_guideline_text_chars:
                                raise ValueError("Extracted workbook instructions exceed the configured text limit; no content was silently truncated.")
                            if not is_exclusion_data:
                                run_lines.append(row_text)
                                run_size += len(row_text)
                                if run_size >= 10_000:
                                    sections.append("\n".join(run_lines)); run_lines=[]; run_size=0
                            for anchor_row in anchor_rows:
                                if abs(row_index-anchor_row) <= 3 and not is_exclusion_data:
                                    nearby.setdefault(anchor_row, []).append(row_text)
                    elif element.tag == f"{NS_MAIN}conditionalFormatting":
                        sqref = element.get("sqref", "")
                        for rule in element:
                            formulas=[f.text for f in rule.findall(f"{NS_MAIN}formula") if f.text]
                            conditional_notes.append(f"Conditional rule on {sqref}: type={rule.get('type')} operator={rule.get('operator')} formulas={formulas}.")
            if annotations[sheet_part] and named_exclusion:
                warnings.append(f"Exclusion sheet annotations on '{sheet_name}' remain local.")
            elif annotations[sheet_part]:
                for number,kind,value in annotations[sheet_part]:
                    note=f"Worksheet: {sheet_name}; row {number}: {kind}={value}"
                    run_lines.append(note)
                    for anchor_row in anchor_rows:
                        if abs(number-anchor_row)<=3:
                            nearby.setdefault(anchor_row,[]).append(note)
            if run_lines:
                sections.append("\n".join(run_lines))
            if styled_cells:
                formatting_notes.append(f"Worksheet '{sheet_name}' contains {styled_cells} styled non-default cells.")
            if exclusion_values:
                exclusion_lists.append({"name":sheet_name,"worksheet":sheet_name,"column":exclusion_column_label,
                                        "values":list(dict.fromkeys(exclusion_values)),"match_mode":"filename_prefix" if named_exclusion or re.search(r"filename|file.?name|prefix",exclusion_column_label,re.I) else "exact",
                                        "leading_zero_policy":"exact"})
                sections.append(f"Worksheet '{sheet_name}' contains a structured exclusion list with {len(set(exclusion_values))} entries in column {exclusion_column_label}; entries are extracted locally and excluded before inference.")
            if named_exclusion and exclusion_row_data:
                column_values={}
                for row_number,row_values in exclusion_row_data:
                    for col,value in row_values.items(): column_values.setdefault(col,[]).append((row_number,value))
                list_column=max(column_values,key=lambda col:len(column_values[col]))
                header_rows=[n for n,row_values in exclusion_row_data if n<=10 and any(re.search(r"file.?name|filename|prefix|exclude|do.?not.?key|ignore",value[0],re.I) for value in row_values.values())]
                header_row=max(header_rows,default=0)
                selected=[(n,value) for n,value in column_values[list_column] if n>header_row and not value[2]]
                values=[value[0].strip() for _,value in selected if value[0].strip()]
                exclusion_text_chars+=sum(map(len,values))
                if exclusion_text_chars>settings.max_guideline_text_chars:
                    raise ValueError("Structured exclusion values exceed the configured safe text budget.")
                if values:
                    exclusion_lists.append({"name":sheet_name,"worksheet":sheet_name,"column":list_column,
                        "values":list(dict.fromkeys(values)),"match_mode":"filename_prefix","leading_zero_policy":"exact"})
                    excluded_text_cells.update((sheet_name,n,list_column) for n,_ in selected)
                    sections.append(f"Worksheet '{sheet_name}' contains a structured filename-prefix exclusion list with {len(set(values))} entries in column {list_column}; entries are extracted locally and applied before inference.")
            formatting_notes.extend(conditional_notes)
            nearby_by_sheet[sheet_part]=nearby
            if progress and (sheet_index==len(sheet_parts) or sheet_index%2==0):
                progress("reading",15+int(20*sheet_index/len(sheet_parts)),f"Read {sheet_index} of {len(sheet_parts)} worksheets; {rows_read} worksheet rows scanned.")
            for table_path in table_refs.get(sheet_part, []):
                try:
                    with archive.open(table_path) as stream:
                        root = SafeET.parse(stream).getroot()
                    cols=[col.get("name", "") for col in root.findall(f"{NS_MAIN}tableColumns/{NS_MAIN}tableColumn")]
                    formatting_notes.append(f"Table '{root.get('displayName',root.get('name',''))}' on '{sheet_name}' range {root.get('ref','')}; columns: {', '.join(cols)}.")
                except Exception:
                    warnings.append(f"A table definition on worksheet '{sheet_name}' could not be read.")
        exclusion_columns_by_row={}
        for sheet,row,column in excluded_text_cells:
            exclusion_columns_by_row.setdefault((sheet,row),[]).append(column)
        def redact_exclusion_cells(line):
            match=re.match(r"Worksheet: (.*?); row (\d+):",line)
            if not match:return line
            sheet,row=match.group(1),int(match.group(2))
            for column in exclusion_columns_by_row.get((sheet,row),[]):
                line=re.sub(rf"(?<![A-Z0-9]){re.escape(column)}{row}=([^|]*)",f"{column}{row}=[stored locally as an exclusion-list value]",line)
            return line
        sections=["\n".join(redact_exclusion_cells(line) for line in section.splitlines()) for section in sections]

        processed_visuals=0
        for sheet_name,sheet_part in sheet_parts:
            refs=image_refs.get(sheet_part,[])
            nearby=nearby_by_sheet.get(sheet_part,{})
            for index, ref in enumerate(refs, start=1):
                processed_visuals+=1
                if progress and (processed_visuals%5==0 or processed_visuals==visual_placements):
                    progress("visuals",35+int(25*processed_visuals/max(1,visual_placements)),f"Extracting media for placement {processed_visuals} of {visual_placements}; {len(images)} unique image(s) decoded and {images_reused} placements reused.")
                media_path = ref["path"]
                info = by_name.get(media_path)
                if info is None:
                    warnings.append(f"An embedded visual on worksheet '{sheet_name}' references a missing media file.")
                    continue
                row=ref["row"]
                context="\n".join(redact_exclusion_cells(line) for line in nearby.get(row,[])) if row else ""
                if not context: context=f"Visual example {index} on worksheet '{sheet_name}'; no nearby cell text was available."
                placement={"sheet":sheet_name,"row":row,"context":context,"column":ref["column"],
                           "media":media_path}
                if media_path in media_by_path:
                    visual=media_by_path[media_path]
                    if visual.placements is None: visual.placements=[]
                    visual.placements.append(placement);images_reused+=1
                    continue
                suffix = Path(media_path).suffix.lower()
                mime = {".png":"image/png", ".jpg":"image/jpeg", ".jpeg":"image/jpeg", ".webp":"image/webp"}.get(suffix)
                if mime is None:
                    warnings.append(f"Unsupported embedded visual format on worksheet '{sheet_name}': {suffix or 'unknown'}.")
                    excluded_visuals.append({"media":Path(media_path).name,"reason":f"Unsupported image format: {suffix or 'unknown'}"})
                    continue
                if info.file_size > max_image:
                    raise ValueError(f"Embedded image {Path(media_path).name} exceeds the configured {settings.max_guideline_image_mb} MB per-image limit.")
                dest = work_dir / f"media-{len(media_by_path)+1:04d}{suffix}"
                if shutil.disk_usage(work_dir).free < settings.min_free_disk_gb*1024**3+info.file_size:
                    raise ValueError("Visual extraction stopped to preserve the configured free-disk reserve.")
                digest=hashlib.sha256()
                with archive.open(media_path) as source, dest.open("wb") as target:
                    while chunk:=source.read(1024*1024):
                        target.write(chunk);digest.update(chunk)
                checksum=digest.hexdigest()
                if checksum in media_by_checksum:
                    dest.unlink(missing_ok=True)
                    visual=media_by_checksum[checksum]
                    if visual.placements is None: visual.placements=[]
                    visual.placements.append(placement)
                    media_by_path[media_path]=visual
                    images_reused+=1
                    continue
                if len(media_by_checksum)>=settings.max_guideline_images:
                    dest.unlink(missing_ok=True)
                    raise ValueError(f"Workbook contains more than {settings.max_guideline_images} unique embedded images; no image data was silently dropped.")
                if unique_media_bytes+info.file_size>max_image_total:
                    dest.unlink(missing_ok=True)
                    raise ValueError(f"Unique embedded media exceeds the configured {settings.max_guideline_image_total_mb} MB aggregate limit.")
                try:
                    with Image.open(dest) as image:
                        if image.width>settings.image_max_dimension or image.height>settings.image_max_dimension:
                            dest.unlink(missing_ok=True)
                            raise ValueError("An embedded guideline image exceeds the configured dimension limit.")
                        if image.width * image.height > settings.image_max_pixels:
                            dest.unlink(missing_ok=True)
                            raise ValueError("An embedded guideline image exceeds the configured pixel safety limit.")
                        image.verify()
                except (UnidentifiedImageError, OSError):
                    dest.unlink(missing_ok=True)
                    warnings.append(f"An invalid embedded visual on worksheet '{sheet_name}' was not processed.")
                    excluded_visuals.append({"media":Path(media_path).name,"reason":"Invalid or undecodable image data"})
                    continue
                visual=VisualExample(dest,Path(media_path).name,sheet_name,row,context,info.file_size,checksum,mime,[placement])
                images.append(visual);media_by_path[media_path]=visual;media_by_checksum[checksum]=visual
                unique_media_bytes+=info.file_size

    return GuidelineInspection(sections,images,sheet_names,warnings,text_chars,rows_read,formatting_notes,
                               nonempty_cells,raw_cell_text_characters,
                               visual_placements,len({ref["path"] for refs in image_refs.values() for ref in refs}),
                images_reused,excluded_visuals,unresolved_visuals,sorted(sheets_with_text),exclusion_lists,cell_rows)
