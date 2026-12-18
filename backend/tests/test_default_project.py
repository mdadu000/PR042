import io
import json

from PIL import Image

from app import projects
from app.batches import BatchService
from p14_helpers import RecordingProvider, headers_from_fixture, image, make_settings


async def test_built_in_default_profile_needs_no_upload_and_launches_p14(tmp_path):
    service = BatchService(make_settings(tmp_path), RecordingProvider())
    await service.initialize()
    try:
        project = await projects.ensure_default(service)
        assert project["name"] == "P14_042" and project["status"] == "approved"
        assert len(project["template"]["columns"]) == 92
        assert [c["header"] for c in project["template"]["columns"]] == headers_from_fixture()
        assert all(project["mappings"].values())
        rows = await projects.profiles(service)
        assert len(rows) == 1 and rows[0]["built_in"] is True
        assert await projects.ensure_default(service) is not None
        assert len(await projects.profiles(service)) == 1
        batch_id = (await projects.launch(
            service, project["project_id"],
            projects.Launch(version=project["version"], external_authorized=True,
                             free_usage_confirmed=True, models=["nvidia:vision"], budget=10,
                             do_not_key_exception=True)))["batch_id"]
        async with service._db() as db:
            spec = json.loads((await db.execute_fetchall(
                "SELECT spec_json FROM batch_specs WHERE batch_id=?", (batch_id,)))[0][0])
        assert len(spec["fields"]) == 92
        assert spec["profile"] == project["project_id"]
        assert spec["p14"]["series_id"] == "63448"
        assert spec["p14"]["do_not_key_exception"] is True
        await service.add_upload(batch_id, image(1, "004278669_00001.jpg"))
        import asyncio
        await asyncio.wait_for(service.queue.join(), 10)
        assert (await service.batch_status(batch_id))["counts"]["complete"] == 1
    finally:
        await service.close()


def test_image_preparation_uses_fast_stripped_jpeg_for_scans(tmp_path):
    settings = make_settings(tmp_path)
    service = BatchService(settings, RecordingProvider())
    source = tmp_path / "scan.png"
    exif = Image.Exif()
    exif[0x0112] = 1
    Image.new("RGB", (640, 480), (30, 120, 200)).save(source, "PNG", exif=exif)
    raw, mime = service._image_bytes(source)
    assert mime == "image/jpeg"
    with Image.open(io.BytesIO(raw)) as prepared:
        assert prepared.format == "JPEG"
        assert prepared.size == (640, 480)
        assert "exif" not in prepared.info
    tiny = tmp_path / "synthetic.png"
    Image.new("RGB", (64, 64), (1, 2, 3)).save(tiny, "PNG")
    raw, mime = service._image_bytes(tiny)
    assert mime == "image/png"
    with Image.open(io.BytesIO(raw)) as prepared:
        assert prepared.getpixel((0, 0)) == (1, 2, 3)
