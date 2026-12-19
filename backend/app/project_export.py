"""Render a clean client workbook from the original, using positional addresses."""
import io
import json
from copy import copy
from datetime import datetime

from openpyxl import load_workbook
from openpyxl.styles import PatternFill
from openpyxl.styles.numbers import is_date_format
from openpyxl.utils import get_column_letter, range_boundaries

from .projects import sha


def render(path, spec, rows, sanitize):
    if sha(path) != spec["reference_sha256"]:
        raise ValueError("Reference checksum changed. Restore the saved original before exporting.")
    wb = load_workbook(path)
    sanitize(wb)
    fields = {f["address"]: f for f in spec["fields"]}
    for sheet in spec["sheets"]:
        ws = wb[sheet["name"]]
        header = sheet["header_row"]
        if [str(c.value) if c.value is not None else "" for c in ws[header]] != sheet["headers"]:
            raise ValueError("Output header changed.")
        # Clear all client examples including comments. Keep cell styles and the original file intact.
        last_column = max((i for i, h in enumerate(sheet["headers"], 1) if h.strip()), default=len(sheet["headers"]))
        for cell in list(ws._cells.values()):
            if cell.row > header and cell.column <= last_column and cell.__class__.__name__ == "Cell":
                if cell.data_type == "f":
                    continue  # keep template formulas (summary rows, fixed cells)
                cell.value = cell.comment = cell.hyperlink = None
        base_styles = {index: copy(ws.cell(header + 1, index)._style)
                       for index in range(1, len(sheet["headers"]) + 1)}
        for offset, (data, unresolved, source, page) in enumerate(rows,1):
            target = header+offset
            for index, label in enumerate(sheet["headers"],1):
                if not label.strip():
                    continue
                f = fields[f"{ws.title}!{get_column_letter(index)}"]
                binding = f["binding"]
                value = data.get(f["name"])
                if binding == "@filename":
                    value = source
                elif binding == "@page":
                    value = page
                elif binding == "@blank" or (binding in spec["conditional_fields"] and
                        not any((spec["series"] or source).startswith(prefix) for prefix in spec["prefixes"])):
                    value = None
                elif value is None and not data.get("_duplicate"):
                    value = f.get("missing_value",spec.get("missing_value"))
                cell = ws.cell(target,index)
                if target>header+1 and not cell.has_style:
                    cell._style = copy(base_styles[index])
                if isinstance(value,(dict,list)):
                    value = json.dumps(value,ensure_ascii=False)
                if isinstance(value,str) and is_date_format(cell.number_format):
                    try:
                        dt = datetime.strptime(value,"%Y-%m-%d")
                        if dt.year>=1900:
                            value=dt.date()
                    except ValueError:
                        pass
                cell.value=value
                if isinstance(value,str):
                    cell.data_type="s"
                if binding == "@filename":
                    cell.fill = PatternFill("solid", fgColor="FF0000") if unresolved else PatternFill(fill_type=None)
            if ws.row_dimensions[header+1].height and not ws.row_dimensions[target].height:
                ws.row_dimensions[target].height=ws.row_dimensions[header+1].height
        for obj in [*ws.tables.values(),ws.auto_filter]:
            if not obj.ref:
                continue
            a,b,c,_ = range_boundaries(obj.ref)
            if b==header:
                obj.ref=f"{get_column_letter(a)}{b}:{get_column_letter(c)}{header+max(len(rows),1)}"
                if getattr(obj,"autoFilter",None):
                    obj.autoFilter.ref=obj.ref
    buf=io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
