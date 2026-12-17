"""Model output may only contain fields from the approved local specification."""
import asyncio

from test_projects import Fake, image, reply, service_at, start


async def test_unexpected_field_is_rejected_as_unresolved(tmp_path):
    fake = Fake(reply({"id": "001", "name": "Ada", "location": "Lyon", "invented": "not in spec"}))
    service = service_at(tmp_path, fake)
    await service.initialize()
    try:
        batch_id, _, _ = await start(service)
        await service.add_upload(batch_id, image(1))
        await asyncio.wait_for(service.queue.join(), 5)
        status = await service.batch_status(batch_id)
        assert status["counts"]["complete"] == 0
        assert status["counts"]["unresolved"] == 1
        rows = await service.results(batch_id)
        assert rows[0]["_unresolved_reason"] == "unexpected_field"
        assert "invented" not in rows[0]
        assert rows[0]["id"] is None  # whole record was rejected, never stored as values
    finally:
        await service.close()
