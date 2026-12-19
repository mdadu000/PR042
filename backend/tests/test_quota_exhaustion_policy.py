"""100 images with a provider limit: every QUOTA_EXHAUSTION_POLICY must keep work safe."""
import asyncio
import io
import json
import time

import pytest
from openpyxl import Workbook, load_workbook
from PIL import Image
from starlette.datastructures import UploadFile

from app import projects
from app.batches import BatchService
from app.config import Quota, Settings
from app.provider import ProviderError


def file(name, raw):
    return UploadFile(io.BytesIO(raw), filename=name)


def workbook(wb):
    data = io.BytesIO()
    wb.save(data)
    return data.getvalue()


def image(n):
    data = io.BytesIO()
    Image.new("RGB", (32, 32), (n, 1, 3)).save(data, "PNG")
    return file(f"scan{n}.png", data.getvalue())


def reply(n):
    return {"text": json.dumps({"records": [{"id": f"{n:03}", "name": "Ada", "location": "Lyon"}]}),
            "usage": {"prompt_tokens": 3, "completion_tokens": 2}}


class LimitedProvider:
    """Succeeds for the first `limit` calls of a limited model, then raises HTTP 429."""

    def __init__(self, limited="first:vision", limit=80, quota=True, retry_after=5.0, pool=None):
        self.limited, self.limit, self.quota = limited, limit, quota
        self.retry_after = retry_after
        self.pool = pool or [limited]
        self.calls = {model: 0 for model in self.pool}
        self.successes = {model: 0 for model in self.pool}

    def verified_models(self):
        return list(self.pool)

    async def extract_spec(self, model, data, mime, spec):
        self.calls[model] = self.calls.get(model, 0) + 1
        if model == self.limited and self.calls[model] > self.limit:
            raise ProviderError("rate limit reached", status_code=429, quota_exhausted=self.quota,
                                retry_after=self.retry_after)
        with Image.open(io.BytesIO(data)) as im:
            n = im.getpixel((0, 0))[0]
        self.successes[model] = self.successes.get(model, 0) + 1
        return reply(n)


async def make_batch(tmp_path, provider, policy, models=None, images=100):
    roomy = Quota(rpm=500, tpm=10000000, rpd=10000, tpd=100000000, concurrency=8)
    settings = Settings(_env_file=None, storage_dir=tmp_path, database_path=tmp_path / "test.db",
                        min_free_disk_gb=1, worker_concurrency=4, initial_concurrency=2, max_retries=0,
                        requests_per_minute=500, max_concurrency=16,
                        quota_limits={"first": roomy, "second": roomy},
                        quota_exhaustion_policy=policy, batch_worker_poll_seconds=.1)
    service = BatchService(settings, provider)
    await service.initialize()
    wb = Workbook()
    wb.active.append(["ImageName", "id", "name", "location"])
    wb.active.append(["example.png", "007", "Example", "Example City"])
    wb.active["B2"].number_format = "000"
    rules = {"fields": [{"name": "id"}, {"name": "name"}, {"name": "location"}]}
    project = await projects.prepare(service, "Quota", file("g.json", json.dumps(rules).encode()),
                                     file("ref.xlsx", workbook(wb)))
    await projects.approve(service, project["project_id"],
                           projects.Approval(version=project["version"], reviewed=True, mappings=project["mappings"],
                                             adjacent_record_key="id"))
    batch_id = (await projects.launch(service, project["project_id"], projects.Launch(
        version=project["version"], external_authorized=True, free_usage_confirmed=True,
        models=models or ["first:vision"], budget=1000)))["batch_id"]
    await service.pause(batch_id)
    for n in range(1, images + 1):
        await service.add_upload(batch_id, image(n))
    return service, batch_id


@pytest.mark.parametrize("policy", ["pause", "wait", "failover"])
async def test_hundred_images_limit_at_eighty_keeps_work_safe(tmp_path, policy):
    models = ["first:vision", "second:vision"] if policy == "failover" else ["first:vision"]
    if policy == "failover":
        provider = LimitedProvider(limited="first:vision", limit=20, pool=models)
    elif policy == "wait":
        provider = LimitedProvider(limit=80, quota=False, retry_after=5.0, pool=models)
    else:
        provider = LimitedProvider(limit=80, quota=True, pool=models)
    service, batch_id = await make_batch(tmp_path, provider, policy, models=models)
    try:
        await service.resume_batch(batch_id)
        await asyncio.wait_for(service.queue.join(), 40)
        status = await service.batch_status(batch_id)
        async with service._db() as db:
            events = [dict(row) for row in await db.execute_fetchall(
                "SELECT batch_id,provider,model,kind,detail_json FROM quota_events WHERE batch_id=?", (batch_id,))]
            complete = (await db.execute_fetchall(
                "SELECT COUNT(*) FROM documents WHERE batch_id=? AND status='complete'", (batch_id,)))[0][0]
        assert events, "a quota event must be recorded"
        assert events[0]["batch_id"] == batch_id
        assert events[0]["model"] == "first:vision"
        assert status["quota"]["events"] and status["quota"]["policy"] == policy

        if policy == "failover":
            assert complete == 100
            assert provider.calls["second:vision"] > 0
            assert status["status"] == "complete"
            return

        # pause and wait: exactly 80 stored, 20 images stay queued or resumable (never complete, never lost).
        assert complete == 80
        assert status["counts"]["queued"] + status["counts"]["unresolved"] == 20
        assert status["counts"]["complete"] == 80
        assert status["quota"]["active"] is True
        if policy == "pause":
            assert status["status"] == "paused_quota"
            assert status["paused_reason"]
            # Draft export contains every uploaded image; unfinished image numbers are highlighted.
            data = await service.export_workbook(batch_id, partial=True)
            wb = load_workbook(io.BytesIO(data))
            assert "__meta" in wb.sheetnames
            meta = {row[0]: row[1] for row in wb["__meta"].values}
            assert meta["partial"] is True and meta["rows"] == 100
            sheet = wb["Sheet"]
            headers = [cell.value for cell in sheet[1]]
            values = list(sheet.iter_rows(min_row=2, values_only=True))
            assert len(values) == 100
            image_col = headers.index("ImageName") + 1
            assert [row[headers.index("ImageName")] for row in values] == [f"scan{n}.png" for n in range(1, 101)]
            highlighted = []
            for offset, row in enumerate(values, 2):
                name = row[headers.index("ImageName")]
                if sheet.cell(offset, image_col).fill.fill_type == "solid":
                    assert sheet.cell(offset, image_col).fill.fgColor.rgb[-6:] == "FF0000"
                    highlighted.append(name)
                n = int(name.removeprefix("scan").removesuffix(".png"))
                if name in highlighted:
                    assert row[headers.index("id")] is None and row[headers.index("name")] is None
                else:
                    assert row[headers.index("id")] == f"{n:03}" and row[headers.index("name")] == "Ada"
            assert len(highlighted) == 20
            complete_names = {row[headers.index("ImageName")] for row in values} - set(highlighted)
            assert len(complete_names) == 80
            # Resume after the limit resets: exactly the remaining 20 images are processed.
            provider.limit = 1000
            async with service._db() as db:
                await db.execute("UPDATE cooldowns SET until=0")
                await db.commit()
            await service.resume_batch(batch_id, acknowledge_quota=True)
        else:
            assert status["status"] == "waiting"
            provider.limit = 1000
            async with service._db() as db:
                await db.execute("UPDATE cooldowns SET until=0")
                await db.execute("UPDATE routing_wait SET until=0 WHERE batch_id=?", (batch_id,))
                await db.commit()
            await service.resume_provider()
        await asyncio.wait_for(service.queue.join(), 20)
        final = await service.batch_status(batch_id)
        assert final["counts"]["complete"] == 100
        rows = await service.results(batch_id)
        assert len(rows) == 100
        assert {row["id"] for row in rows} == {f"{n:03}" for n in range(1, 101)}
    finally:
        await service.close()
