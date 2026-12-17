"""Contract between the backend batch status and the quota modal / banner."""
import asyncio

import httpx
import pytest

from app import main
from app.provider import ProviderError

from test_quota_exhaustion_policy import LimitedProvider, make_batch


async def test_batch_status_exposes_quota_contract_and_resume_requires_acknowledgement(tmp_path, monkeypatch):
    provider = LimitedProvider(limit=0, quota=True, pool=["first:vision"])
    service, batch_id = await make_batch(tmp_path, provider, "pause", models=["first:vision"], images=3)
    monkeypatch.setattr(main, "batch_service", service)
    try:
        await service.resume_batch(batch_id)
        await asyncio.wait_for(service.queue.join(), 15)
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(f"/api/batches/{batch_id}")
            assert response.status_code == 200
            body = response.json()
            quota = body["quota"]
            assert set(quota) == {"active", "events", "next_resume_at", "policy", "remaining_eligible_providers", "providers"}
            assert quota["active"] is True
            assert quota["policy"] == "pause"
            provider_events = [e for e in quota["events"] if e["provider"] == "first"]
            assert provider_events
            assert provider_events[0]["model"] == "first:vision"
            assert provider_events[0]["kind"] in ("quota_exhausted", "rate_limited", "billing")
            assert "detail" in provider_events[0]
            assert any(e["kind"] == "all_providers_unavailable" for e in quota["events"])
            assert body["status"] == "paused_quota"
            assert body["counts"]["complete"] == 0 and body["counts"]["queued"] + body["counts"]["unresolved"] == 3
            # A provider cooling down is not listed as remaining.
            assert quota["remaining_eligible_providers"] == []
            # The quota list endpoint returns the same events.
            listed = await client.get(f"/api/batches/{batch_id}/quota")
            assert listed.status_code == 200 and listed.json()["events"] == quota["events"]
            # Resume without acknowledgement is rejected while no provider is available.
            rejected = await client.post(f"/api/batches/{batch_id}/resume")
            assert rejected.status_code == 409
            # Configured providers endpoint lists names only, never key values.
            configured = await client.get("/api/providers/configured")
            assert configured.status_code == 200
            assert "names" in configured.json()
    finally:
        await service.close()
