"""One busy provider: another takes over. Busyness and 429 cooldowns are respected."""
import asyncio
import io
import json

from openpyxl import Workbook
from PIL import Image
from starlette.datastructures import UploadFile

from app import projects
from app.batches import BatchService
from app.config import Quota, Settings
from app.provider import ProviderError


def file(name, raw):
    return UploadFile(io.BytesIO(raw), filename=name)


def image(n):
    data = io.BytesIO()
    Image.new("RGB", (32, 32), (n, 1, 3)).save(data, "PNG")
    return file(f"scan{n}.png", data.getvalue())


class BusyProvider:
    """a always returns 429; b is healthy but has a small daily window; c is slow but healthy."""

    def __init__(self):
        self.models = ["a:vision", "b:vision", "c:vision"]
        self.calls = {m: 0 for m in self.models}
        self.successes = {m: 0 for m in self.models}

    def configured_providers(self):
        return ["a", "b", "c"]

    def verified_models(self):
        return list(self.models)

    async def extract_spec(self, model, data, mime, spec):
        self.calls[model] += 1
        if model == "a:vision":
            raise ProviderError("model busy / overloaded, try again later", status_code=429, retry_after=30)
        if model == "c:vision":
            await asyncio.sleep(0.15)  # slow provider
        with Image.open(io.BytesIO(data)) as im:
            n = im.getpixel((0, 0))[0]
        self.successes[model] += 1
        row = {"id": f"{n:03}", "name": "Ada", "location": "Lyon"}
        return {"text": json.dumps({"records": [row]}), "usage": {"prompt_tokens": 3, "completion_tokens": 2}}


async def make_service(tmp_path, provider):
    roomy = Quota(rpm=500, tpm=10000000, rpd=10000, tpd=100000000, concurrency=8)
    b_limit = Quota(rpm=500, tpm=10000000, rpd=3, tpd=100000000, concurrency=8)  # window allows 2 calls
    settings = Settings(_env_file=None, storage_dir=tmp_path, database_path=tmp_path / "test.db",
                        min_free_disk_gb=1, worker_concurrency=1, initial_concurrency=1, max_concurrency=16,
                        requests_per_minute=500, max_retries=0, quota_exhaustion_policy="failover",
                        max_failover_attempts=3, batch_worker_poll_seconds=.1,
                        model_field_accuracy={"a:vision": 0.99, "b:vision": 0.98, "c:vision": 0.01},
                        quota_limits={"a": roomy, "b": b_limit, "c": roomy})
    service = BatchService(settings, provider)
    await service.initialize()
    wb = Workbook()
    wb.active.append(["ImageName", "id", "name", "location"])
    wb.active.append(["example.png", "007", "Example", "Example City"])
    wb.active["B2"].number_format = "000"
    data = io.BytesIO(); wb.save(data)
    guide = {"fields": [{"name": "id"}, {"name": "name"}, {"name": "location"}],
             "rules": ["Use the columns in the reference workbook."]}
    project = await projects.prepare(service, "Busy", file("g.json", json.dumps(guide).encode()),
                                     file("ref.xlsx", data.getvalue()))
    await projects.approve(service, project["project_id"],
                           projects.Approval(version=project["version"], reviewed=True, mappings=project["mappings"]))
    batch_id = (await projects.launch(service, project["project_id"], projects.Launch(
        version=project["version"], external_authorized=True, free_usage_confirmed=True,
        models=provider.models, budget=100)))["batch_id"]
    return service, batch_id


async def test_busy_provider_is_skipped_and_healthy_providers_complete_all_documents(tmp_path):
    provider = BusyProvider()
    service, batch_id = await make_service(tmp_path, provider)
    try:
        for n in range(1, 7):
            await service.add_upload(batch_id, image(n))
        await asyncio.wait_for(service.queue.join(), 30)
        status = await service.batch_status(batch_id)
        assert status["counts"]["complete"] == 6
        assert status["status"] == "complete"
        # A was tried once, got 429, and was skipped while its cooldown is active.
        assert provider.calls["a:vision"] == 1
        assert provider.successes["a:vision"] == 0
        # B took calls until its local daily window was full, then C took the rest.
        assert provider.calls["b:vision"] == 2
        assert provider.calls["c:vision"] == 4
        assert provider.successes["b:vision"] == 2 and provider.successes["c:vision"] == 4
        async with service._db() as db:
            cooldown = await db.execute_fetchall("SELECT until,reason FROM cooldowns WHERE provider='a'")
        assert cooldown and cooldown[0][0] > 0 and "rate_limited" in cooldown[0][1]
        # The next image still skips A (cooldown active) and B (window full): C takes it.
        await service.add_upload(batch_id, image(7))
        await asyncio.wait_for(service.queue.join(), 15)
        assert provider.calls["a:vision"] == 1
        assert provider.calls["b:vision"] == 2
        assert provider.calls["c:vision"] == 5
        assert (await service.batch_status(batch_id))["counts"]["complete"] == 7
    finally:
        await service.close()
