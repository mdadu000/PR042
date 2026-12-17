"""P14_042 export: original workbook template preserved, restricted/out-of-scope fields blank,
natural filename + reading order, accents and leading zeros intact."""
import csv
import io
import json

from openpyxl import load_workbook

from p14_helpers import (REFERENCE, RecordingProvider, blank_value, full_record, header_map_from_export,
                         headers_from_fixture, image, make_p14_batch)


def _integration_handler(records_by_pixel):
    async def handler(model, data, mime, spec, call_number):
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            n = im.getpixel((0, 0))[0]
        records = [full_record(spec, values) for values in records_by_pixel[n]]
        return {"text": json.dumps({"records": records}),
                "usage": {"prompt_tokens": 3, "completion_tokens": 2}}
    return handler


async def test_p14_export_preserves_workbook_and_blanks_restricted_and_out_of_scope(tmp_path):
    provider = RecordingProvider(models=["nvidia:vision"])
    service, batch_id, _ = await make_p14_batch(tmp_path, provider=provider, series_id="63448.IDX.099")
    try:
        edith = {
            "RecordType": "Birth", "DocType": "Birth", "SelfGivenName": "Édith", "SelfSurname": "Dupont",
            "SelfBirthDay": "03", "SelfBirthMonth": "05", "SelfBirthYear": "1842", "SelfGender": "F",
            "EntryNumber": "0007", "FatherGivenName": "Jean", "MotherSurname": "Martin",
            "MotherMaidenName": "Martin", "HeaderLanguage": "fr", "Notes": "ID",
            "SpouseGivenName": "Paul",  # out of scope for a Birth record
            "_evidence": ["Acte de naissance de Édith Dupont, sexe F, le 03 05 1842, no 0007, père Jean Martin"],
        }
        ada = {
            "RecordType": "Birth", "DocType": "Birth", "SelfGivenName": "Ada", "SelfSurname": "Lovelace",
            "SelfBirthDay": "10", "SelfBirthMonth": "12", "SelfBirthYear": "1815", "SelfGender": "F",
            "EntryNumber": "0042", "FatherGivenName": "George",
            "_evidence": ["Acte de naissance de Ada Lovelace, sexe F, le 10 12 1815, no 0042, père George"],
        }
        grace = {
            "RecordType": "Birth", "DocType": "Birth", "SelfGivenName": "Grace", "SelfSurname": "Hopper",
            "SelfBirthDay": "09", "SelfBirthMonth": "12", "SelfBirthYear": "1906", "SelfGender": "F",
            "EntryNumber": "0043", "FatherGivenName": "Walter",
            "_evidence": ["Acte de naissance de Grace Hopper, sexe F, le 09 12 1906, no 0043, père Walter"],
        }
        # Upload order is scan10 first, scan2 second. Expected export order: scan2, then scan10 (reading order).
        provider.handler = _integration_handler({1: [ada, grace], 2: [edith]})
        await service.add_upload(batch_id, image(1, "scan10.png"))
        await service.add_upload(batch_id, image(2, "scan2.png"))
        import asyncio
        await asyncio.wait_for(service.queue.join(), 30)
        status = await service.batch_status(batch_id)
        # scan10 (Ada, Grace) is complete; scan2 (Édith) is unresolved because the model populated
        # batch-restricted and out-of-scope fields. Both documents still export with blanks.
        assert status["counts"]["complete"] == 1 and status["counts"]["unresolved"] == 1

        exported_bytes = await service.export_workbook(batch_id)
        exported = load_workbook(io.BytesIO(exported_bytes))
        source = load_workbook(REFERENCE)
        ws, src = exported["Sheet1"], source["Sheet1"]
        headers, header_list = header_map_from_export(ws)
        assert header_list == headers_from_fixture()
        assert len(header_list) == 92
        # Header row, styles, widths and freeze pane preserved.
        for col in range(1, 93):
            assert ws.cell(1, col).value == src.cell(1, col).value
            assert ws.cell(1, col).font.bold == src.cell(1, col).font.bold
            assert ws.cell(1, col).fill.fgColor.rgb == src.cell(1, col).fill.fgColor.rgb
        assert ws.freeze_panes == src.freeze_panes
        assert ws.column_dimensions["A"].width == src.column_dimensions["A"].width
        rows = list(ws.iter_rows(min_row=2, values_only=True))
        assert len(rows) == 3
        assert [row[header_list.index("ImageName")] for row in rows] == ["scan2.png", "scan10.png", "scan10.png"]
        # Reading order within scan10 preserved (Ada then Grace).
        assert [rows[1][header_list.index("Given Name")], rows[2][header_list.index("Given Name")]] == ["Ada", "Grace"]
        # Ineligible batch-restricted fields are blank everywhere.
        for row in rows:
            for restricted in ("Mother Maiden Name", "Header Language", "Doctype"):
                assert blank_value(row[header_list.index(restricted)]), restricted
        # Out-of-scope Spouse Given Name is blank for the Birth record.
        assert blank_value(rows[0][header_list.index("Spouse Given Name")])
        # Accents, leading zeros and in-scope fields preserved.
        assert rows[0][header_list.index("Given Name")] == "Édith"
        assert rows[0][header_list.index("Entry Number")] == "0007"
        assert rows[0][header_list.index("Birth Year")] == "1842"
        assert rows[0][header_list.index("Mother Surname")] == "Martin"
        assert rows[0][header_list.index("Gender")] == "F"
        assert rows[0][header_list.index("DocType")] == "Birth"
        assert rows[0][header_list.index("Father Given Name")] == "Jean"
        # No raw rejected values or extra/internal debug columns leak into the workbook.
        assert "_raw_values" not in str([list(r) for r in rows])
        assert len(header_list) == 92
        # Partial export is marked without disturbing Sheet1 layout.
        partial = load_workbook(io.BytesIO(await service.export_workbook(batch_id, partial=True)))
        assert partial.sheetnames == ["Sheet1", "__meta"] or "Sheet1" in partial.sheetnames and "__meta" in partial.sheetnames
        meta = {row[0]: row[1] for row in partial["__meta"].values}
        assert meta["partial"] is True and meta["rows"] == 2
        assert [partial["Sheet1"].cell(1, c).value for c in range(1, 93)] == headers_from_fixture()
        # Issues CSV carries the reason codes and raw model values; the workbook columns stay blank.
        issues = list(csv.DictReader(io.StringIO((await service.issue_csv(batch_id)).decode("utf-8-sig"))))
        reasons = {row["Reason code"] for row in issues}
        assert {"batch_restricted", "out_of_scope"} <= reasons
        raw_cells = [row for row in issues if row["Raw model value"]]
        assert any(row["Raw model value"] == "Martin" for row in raw_cells)
        assert "Édith" in (await service.issue_csv(batch_id)).decode("utf-8-sig")
    finally:
        await service.close()
