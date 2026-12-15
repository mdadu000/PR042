"""Measure local upload + decode + SQLite ingestion with provider calls disabled."""
from __future__ import annotations

import asyncio
import io
import json
import tempfile
import time
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import aiosqlite
from PIL import Image, ImageDraw, ImageFont
from starlette.datastructures import UploadFile

from backend.app.batches import BatchService, SCHEMA_SQL
from backend.app.config import Settings
from backend.app.provider import NVIDIAProvider

SIZES = (10, 100, 500, 1000)


def image_bytes(index: int) -> bytes:
    image = Image.new("RGB", (360, 170), "#f6f1e5")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    draw.text((18, 22), "SYNTHETIC INTAKE BENCHMARK", fill="#25231f", font=font)
    draw.text((18, 58), f"Fixture {index:04d}", fill="#25231f", font=font)
    draw.text((18, 91), "Name: Test Record   Date: 14 mars 1890", fill="#25231f", font=font)
    stream = io.BytesIO()
    image.save(stream, format="PNG", optimize=True)
    return stream.getvalue()


def spec_payload() -> dict:
    return {"fields": [{"name": "name", "type": "string", "required": True, "description": "Name"}],
            "rules": ["Synthetic test only"], "multiple_records_per_image": False,
            "nested_and_repeating": False, "missing_value": None, "language_policy": "Preserve the source language."}


async def run_size(size: int) -> dict:
    with tempfile.TemporaryDirectory(prefix=f"hdailite-{size}-") as directory:
        root = Path(directory)
        settings = Settings(_env_file=None, storage_dir=root / "storage", database_path=root / "storage" / "bench.sqlite3",
                            max_batch_files=1000, max_batch_mb=64, worker_concurrency=1)
        provider = NVIDIAProvider(settings)  # No network requests are issued by construction.
        service = BatchService(settings, provider)
        await service.initialize()
        service.provider_ready.clear()  # Leave upload queue queued so workers never call provider.extract_spec.
        try:
            spec_id = "synthetic-bulk-spec"
            async with aiosqlite.connect(settings.database_path) as db:
                await db.executescript(SCHEMA_SQL)
                await db.execute("INSERT INTO guideline_cache(id,checksum,spec_json,source_name) VALUES(?,?,?,?)",
                                 (spec_id, "synthetic-bulk-checksum", json.dumps(spec_payload()), "synthetic-guidelines.txt"))
                await db.commit()
            start = time.perf_counter()
            batch = await service.initialize_batch(spec_id, external_authorized=True)
            total_bytes = 0
            for index in range(size):
                payload = image_bytes(index)
                total_bytes += len(payload)
                upload = UploadFile(filename=f"synthetic-{index:04d}.png", file=io.BytesIO(payload))
                result = await service.add_upload(batch["batch_id"], upload)
                if result["status"] != "queued":
                    raise RuntimeError(f"Unexpected upload status: {result['status']}")
            elapsed = time.perf_counter() - start
            async with aiosqlite.connect(settings.database_path) as db:
                async with db.execute("SELECT COUNT(*) FROM documents WHERE batch_id=?", (batch["batch_id"],)) as cursor:
                    count = (await cursor.fetchone())[0]
            if count != size:
                raise AssertionError(f"Expected {size} ingested images, found {count}")
            return {"files": size, "elapsed_seconds": round(elapsed, 3),
                    "images_per_second": round(size / elapsed, 2), "uploaded_bytes": total_bytes,
                    "provider_calls": 0, "completed_api_inference": 0, "queued_count": service.queue.qsize()}
        finally:
            await service.close()
            await provider.close()


async def main() -> None:
    results = {"benchmark": "local synthetic file validation and SQLite ingestion",
               "measured_at_local": time.strftime("%Y-%m-%d %H:%M:%S"),
               "notice": "No model inference; worker gate held closed. Throughput excludes client disk selection and model latency.",
               "runs": []}
    for size in SIZES:
        row = await run_size(size)
        results["runs"].append(row)
        print(f"{size:4d} files  {row['elapsed_seconds']:8.3f}s  {row['images_per_second']:8.2f} images/s  provider calls: 0")
    output = ROOT / "benchmarks" / "results" / "bulk_ingestion.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {output.relative_to(ROOT)}")


if __name__ == "__main__":
    asyncio.run(main())
