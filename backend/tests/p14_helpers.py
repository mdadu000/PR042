"""Shared helpers for P14_042 / Series 63448 tests (synthetic fixtures only)."""
import io
import json
from pathlib import Path

from openpyxl import Workbook
from PIL import Image
from starlette.datastructures import UploadFile

from app import p14_042, projects
from app.batches import BatchService
from app.config import Quota, Settings

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "projects" / "P14_042"
GUIDELINES = [FIX / "guidelines" / "P14_042_Consolidated_Extraction_Guidelines.pdf",
              FIX / "guidelines" / "Keywords.pdf"]
REFERENCE = FIX / "reference" / "excelformat.xlsx"
HEADERS_FIXTURE = ROOT / "backend" / "tests" / "fixtures" / "p14_042_headers.json"
CANONICAL_FIXTURE = ROOT / "backend" / "tests" / "fixtures" / "p14_042_canonical.json"


def file(name, raw):
    return UploadFile(io.BytesIO(raw), filename=name)


def path_file(path):
    path = Path(path)
    return file(path.name, path.read_bytes())


def file_payload(path):
    path = Path(path)
    return file(path.name, path.read_bytes())


def image(n, name=None):
    data = io.BytesIO()
    Image.new("RGB", (32, 32), ((n - 1) % 250 + 1, 2, 3)).save(data, "PNG")
    return file(name or f"scan{n}.png", data.getvalue())


def workbook_bytes(wb):
    data = io.BytesIO()
    wb.save(data)
    return data.getvalue()


def headers_from_fixture():
    return json.loads(HEADERS_FIXTURE.read_text(encoding="utf-8"))


def make_settings(tmp_path, **overrides):
    roomy = Quota(rpm=5000, tpm=100000000, rpd=100000, tpd=1000000000, concurrency=16)
    base = dict(_env_file=None, storage_dir=tmp_path, database_path=tmp_path / "test.db",
                min_free_disk_gb=1, worker_concurrency=2, initial_concurrency=2, max_concurrency=16,
                requests_per_minute=5000, gemini_requests_per_minute=5000, groq_requests_per_minute=5000,
                max_retries=0, quota_exhaustion_policy="failover",
                max_quota_wait_seconds=3600, max_failover_attempts=3, batch_worker_poll_seconds=.05,
                quota_limits={name: roomy for name in ("nvidia", "gemini", "groq", "first", "second")})
    base.update(overrides)
    return Settings(**base)


class RecordingProvider:
    """No cloud calls. Counts extract_spec calls."""

    def __init__(self, models=("nvidia:vision",), handler=None):
        self.models = list(models)
        self.calls = 0
        self.per_model = {m: 0 for m in self.models}
        self.handler = handler

    def configured_providers(self):
        return list(dict.fromkeys(m.split(":", 1)[0] for m in self.models))

    def verified_models(self):
        return list(self.models)

    async def extract_spec(self, model, data, mime, spec):
        self.calls += 1
        self.per_model[model] = self.per_model.get(model, 0) + 1
        if self.handler:
            return await self.handler(model, data, mime, spec, self.per_model[model])
        with Image.open(io.BytesIO(data)) as im:
            n = im.getpixel((0, 0))[0]
        record = full_record(spec, {
            "RecordType": "Birth", "DocType": "Birth", "SelfGivenName": "Ada", "SelfSurname": "Lovelace",
            "SelfBirthDay": "10", "SelfBirthMonth": "12", "SelfBirthYear": "1815",
            "EntryNumber": f"{n:04d}"})
        return {"text": json.dumps({"records": [record]}),
                "usage": {"prompt_tokens": 3, "completion_tokens": 2}}


def full_record(spec, values):
    """The extraction contract returns every schema field, with null for blanks."""
    record = {f["name"]: None for f in spec.get("fields", []) if isinstance(f, dict) and f.get("name")}
    record.update(values)
    return record


async def prepare_p14(service, reference=None, guidelines=None, name="P14_042"):
    guidelines = guidelines or [path_file(p) for p in GUIDELINES]
    reference = reference or file("excelformat.xlsx", REFERENCE.read_bytes())
    return await projects.prepare(service, name, guidelines[0], reference, guideline_files=guidelines)


async def approve_p14(service, project, series_id="63448.IDX.016", client_exception_confirmed=False, **extra):
    await projects.approve(service, project["project_id"], projects.Approval(
        version=project["version"], reviewed=True, mappings=project["mappings"],
        series_id=series_id, client_exception_confirmed=client_exception_confirmed, **extra))
    return await projects.profile(service, project["project_id"], project["version"])


async def launch_p14(service, project, models=None, budget=1000, series_id="", document_type="",
                     client_exception_confirmed=False):
    return (await projects.launch(service, project["project_id"], projects.Launch(
        version=project["version"], external_authorized=True, free_usage_confirmed=True,
        models=models or ["nvidia:vision"], budget=budget, series_id=series_id,
        document_type=document_type, client_exception_confirmed=client_exception_confirmed)))["batch_id"]


async def make_p14_batch(tmp_path, provider=None, series_id="63448.IDX.016", models=None, **setting_overrides):
    provider = provider or RecordingProvider(models or ["nvidia:vision"])
    settings = make_settings(tmp_path, **setting_overrides)
    service = BatchService(settings, provider)
    await service.initialize()
    project = await prepare_p14(service)
    await approve_p14(service, project, series_id=series_id)
    batch_id = await launch_p14(service, project, models=models or ["nvidia:vision"])
    return service, batch_id, project


def header_map_from_export(ws):
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    return {header: index + 1 for index, header in enumerate(headers)}, headers


def blank_value(value):
    return value is None or value == ""
