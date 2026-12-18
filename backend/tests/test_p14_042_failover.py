"""P14_042 failover across NVIDIA -> Gemini -> Groq without losing records (synthetic, no cloud calls)."""
import asyncio
import io
import json

from openpyxl import load_workbook

from app.provider import ProviderError
from p14_helpers import (RecordingProvider, full_record, header_map_from_export, image, make_p14_batch)


async def test_p14_failover_at_record_80_keeps_all_100_records_and_marks_partial(tmp_path):
    models = ["nvidia:vision", "gemini:vision", "groq:vision"]

    async def handler(model, data, mime, spec, per_model_calls):
        from PIL import Image
        if model == "nvidia:vision" and per_model_calls > 80:
            raise ProviderError("NVIDIA rate limit / quota hit (HTTP 429)", status_code=429,
                                quota_exhausted=False, retry_after=60)
        with Image.open(io.BytesIO(data)) as im:
            n = im.getpixel((0, 0))[0]
        record = full_record(spec, {
            "RecordType": "Birth", "DocType": "Birth", "SelfGivenName": "Ada", "SelfSurname": "Lovelace",
            "SelfBirthDay": "10", "SelfBirthMonth": "12", "SelfBirthYear": "1815", "SelfGender": "F",
            "EntryNumber": f"{n:04d}",
            "_evidence": [f"Ada Lovelace, sexe F, le 10 12 1815, no {n:04d}"],
        })
        return {"text": json.dumps({"records": [record]}),
                "usage": {"prompt_tokens": 3, "completion_tokens": 2}}

    provider = RecordingProvider(models=models, handler=handler)
    service, batch_id, _ = await make_p14_batch(
        tmp_path, provider=provider, models=models, worker_concurrency=1, initial_concurrency=1,
        max_concurrency=16,
        model_field_accuracy={"nvidia:vision": 0.99, "gemini:vision": 0.6, "groq:vision": 0.1})
    try:
        for n in range(1, 101):
            await service.add_upload(batch_id, image(n, f"scan{n:03d}.png"))
        await asyncio.wait_for(service.queue.join(), 90)
        status = await service.batch_status(batch_id)
        assert status["counts"]["complete"] == 100, status["counts"]
        assert status["counts"]["unresolved"] == 0
        # Provider A (NVIDIA) hit the limit; Gemini and Groq took over the remaining images.
        # 80 successful NVIDIA calls, the 81st call got 429, and Gemini/Groq handled the remaining 20 records.
        assert provider.per_model["nvidia:vision"] == 81
        assert provider.per_model["gemini:vision"] + provider.per_model["groq:vision"] == 20
        quota = status["quota"]
        failed = [event for event in quota["events"] if event["provider"] == "nvidia"]
        assert failed and all(event["kind"] in ("rate_limited", "quota_exhausted", "busy") for event in failed)
        assert "gemini" in quota["remaining_eligible_providers"]
        assert {"nvidia"} <= {e["provider"] for e in quota["events"]}
        # All 100 records are exported in natural filename order with leading zeros and no gaps.
        exported = load_workbook(io.BytesIO(await service.export_workbook(batch_id)))
        ws = exported["Sheet1"]
        headers, header_list = header_map_from_export(ws)
        rows = list(ws.iter_rows(min_row=2, values_only=True))
        assert len(rows) == 100
        assert [row[header_list.index("ImageName")] for row in rows] == [f"scan{n:03d}.png" for n in range(1, 101)]
        assert [row[header_list.index("Entry Number")] for row in rows] == [f"{n:04d}" for n in range(1, 101)]
        # Header Language is keyed (fr from the French evidence); restricted Mother Maiden Name/Doctype stay blank.
        for row in rows:
            assert row[header_list.index("Header Language")] == "fr"
            assert row[header_list.index("Mother Maiden Name")] is None
            assert row[header_list.index("Doctype")] is None
        partial = load_workbook(io.BytesIO(await service.export_workbook(batch_id, partial=True)))
        assert "Sheet1" in partial.sheetnames and "__meta" in partial.sheetnames
        meta = {row[0]: row[1] for row in partial["__meta"].values}
        assert meta["partial"] is True and meta["rows"] == 100
        assert [partial["Sheet1"].cell(1, c).value for c in range(1, 93)] == header_list
    finally:
        await service.close()
