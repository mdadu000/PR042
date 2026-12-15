"""Create an XLSX of fixture ground truth, never an AI inference result."""
import json
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

ROOT = Path(__file__).resolve().parent
manifest = json.loads((ROOT / "fixtures" / "manifest.json").read_text(encoding="utf-8"))
workbook = Workbook()
sheet = workbook.active
sheet.title = "Fixture Ground Truth"
sheet.append(["Case", "Record ID", "Name", "Date as written", "Location", "AI status"])
for cell in sheet[1]:
    cell.font = Font(bold=True, color="FFFFFF")
    cell.fill = PatternFill("solid", fgColor="112D29")
for case in manifest["cases"]:
    for record in case["records"]:
        sheet.append([case["id"], record["record_id"], record["name"], record["date"], record["location"], "Ground truth fixture only; not AI output"])
for column, width in {"A": 25, "B": 16, "C": 26, "D": 25, "E": 18, "F": 48}.items():
    sheet.column_dimensions[column].width = width
sheet.freeze_panes = "A2"
sheet.auto_filter.ref = sheet.dimensions
for row in sheet.iter_rows(min_row=2):
    for cell in row:
        cell.alignment = Alignment(vertical="top", wrap_text=True)
workbook.save(ROOT / "results" / "synthetic_ground_truth.xlsx")
