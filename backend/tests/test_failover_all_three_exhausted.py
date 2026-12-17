"""All three configured providers exhausted: pause, name them, resume after cooldown."""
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


class ThreeProviders:
    models = ["nvidia:vision", "gemini:vision", "groq:vision"]

    def __init__(self):
        self.exhausted = True
        self.calls = {m: 0 for m in self.models}

    def configured_providers(self):
        return ["nvidia", "gemini", "groq"]

    def verified_models(self):
        return list(self.models)

    async def extract_spec(self, model, data, mime, spec):
        self.calls[model] += 1
        if self.exhausted:
            raise ProviderError("RESOURCE_EXHAUSTED: quota exhausted for this project",
                                status_code=429, quota_exhausted=True, retry_after=60)
        with Image.open(io.BytesIO(data)) as im:
            n = im.getpixel((0, 0))[0]
        row = {"id": f"{n:03}", "name": "Ada", "location": "Lyon"}
        return {"text": json.dumps({"records": [row]}), "usage": {"prompt_tokens": 3, "completion_tokens": 2}}


async def make_service(tmp_path, provider):
    roomy = Quota(rpm=500, tpm=10000000, rpd=10000, tpd=100000000, concurrency=8)
    settings = Settings(_env_file=None, storage_dir=tmp_path, database_path=tmp_path / "test.db",
                        min_free_disk_gb=1, worker_concurrency=1, initial_concurrency=1, max_concurrency=16,
                        requests_per_minute=500, max_retries=0, quota_exhaustion_policy="failover",
                        max_quota_wait_seconds=3600, max_failover_attempts=3,
                        batch_worker_poll_seconds=.1,
                        quota_limits={name: roomy for name in ("nvidia", "gemini", "groq")})
    service = BatchService(settings, provider)
    await service.initialize()
    wb = Workbook()
    wb.active.append(["ImageName", "id", "name", "location"])
    wb.active.append(["example.png", "007", "Example", "Example City"])
    wb.active["B2"].number_format = "000"
    data = io.BytesIO(); wb.save(data)
    guide = {"fields": [{"name": "id"}, {"name": "name"}, {"name": "location"}],
             "rules": ["Use the columns in the reference workbook."]}
    project = await projects.prepare(service, "Exhausted", file("g.json", json.dumps(guide).encode()),
                                     file("ref.xlsx", data.getvalue()))
    await projects.approve(service, project["project_id"],
                           projects.Approval(version=project["version"], reviewed=True, mappings=project["mappings"]))
    batch_id = (await projects.launch(service, project["project_id"], projects.Launch(
        version=project["version"], external_authorized=True, free_usage_confirmed=True,
        models=provider.models, budget=100)))["batch_id"]
    return service, batch_id


async def test_all_three_exhausted_pauses_with_provider_names_and_resumes(tmp_path):
    provider = ThreeProviders()
    service, batch_id = await make_service(tmp_path, provider)
    try:
        for n in range(1, 4):
            await service.add_upload(batch_id, image(n))
        await asyncio.wait_for(service.queue.join(), 30)
        status = await service.batch_status(batch_id)
        assert status["status"] == "paused_quota"
        assert status["counts"]["complete"] == 0
        assert status["counts"]["queued"] + status["counts"]["unresolved"] == 3
        quota = status["quota"]
        assert quota["remaining_eligible_providers"] == []
        assert quota["policy"] == "failover"
        kinds = {e["kind"] for e in quota["events"]}
        assert "all_providers_unavailable" in kinds
        # The popup data names each provider that hit the limit.
        failed_providers = {e["provider"] for e in quota["events"]
                            if e["kind"] in ("quota_exhausted", "rate_limited", "billing")}
        assert {"nvidia", "gemini", "groq"} <= failed_providers
        # Per-document failure list is JSON [{provider, model, reason}] and includes all_providers_unavailable.
        errors = [json.loads(d["error"]) for d in status["documents"] if d["status"] == "unresolved"]
        assert errors
        assert all(isinstance(items, list) for items in errors)
        assert any(item["reason"] == "all_providers_unavailable" for items in errors for item in items)
        first_failures = [item for items in errors for item in items if item["provider"] in ("nvidia", "gemini", "groq")]
        assert {item["provider"] for item in first_failures} == {"nvidia", "gemini", "groq"}
        assert all(item["reason"] == "quota_exhausted" and item["model"] for item in first_failures)
        # Provider state for the dashboard indicator.
        states = {p["provider"]: p["state"] for p in quota["providers"]}
        assert states == {"nvidia": "exhausted", "gemini": "exhausted", "groq": "exhausted"}

        # After the cooldown resets, resume processes every remaining image.
        provider.exhausted = False
        async with service._db() as db:
            await db.execute("UPDATE cooldowns SET until=0")
            await db.commit()
        await service.resume_batch(batch_id, acknowledge_quota=True)
        await asyncio.wait_for(service.queue.join(), 20)
        final = await service.batch_status(batch_id)
        assert final["counts"]["complete"] == 3
        assert final["status"] == "complete"
    finally:
        await service.close()
