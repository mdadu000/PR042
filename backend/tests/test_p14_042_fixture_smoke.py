"""Opt-in smoke test on the repo P14_042 fixtures (RUN_PROJECT_FIXTURE_TESTS=1).

No image is sent to any provider during compilation; this test makes zero provider calls."""
import os

import pytest

from app import p14_042, projects
from app.batches import BatchService
from p14_helpers import RecordingProvider, approve_p14, headers_from_fixture, make_settings, prepare_p14


@pytest.mark.skipif(os.environ.get("RUN_PROJECT_FIXTURE_TESTS") != "1",
                    reason="Set RUN_PROJECT_FIXTURE_TESTS=1 to run project fixture tests.")
async def test_p14_042_fixture_smoke_compiles_local_spec_with_92_columns(tmp_path):
    provider = RecordingProvider()
    service = BatchService(make_settings(tmp_path), provider)
    await service.initialize()
    try:
        project = await prepare_p14(service)
        headers = headers_from_fixture()
        assert [c["header"] for c in project["template"]["columns"]] == headers
        assert len(headers) == 92
        assert project["p14"]["project"] == "P14_042"
        assert project["p14"]["series"] == "63448"
        assert project["p14"]["restricted_batch_prefixes"]
        # Batch-restriction and scope rules load as executable data.
        assert p14_042.is_batch_restricted_eligible("63448.IDX.016") is True
        assert p14_042.is_batch_restricted_eligible("63448.IDX.017") is False
        assert project["p14"]["scope_counts"] == {"B": 40, "M": 81, "D": 53, "XM": 76, "XN": 76, "O": 1}
        assert p14_042.eligible_fields("B") and len(p14_042.eligible_fields("B")) == 40
        assert len(project["guide"]["exclusion_lists"][0]["values"]) == 1869
        assert provider.calls == 0
        await approve_p14(service, project, series_id="63448.IDX.016")
        assert provider.calls == 0
        spec = projects.extraction_spec(await projects.profile(service, project["project_id"], project["version"]))
        assert [f["header"] for f in spec["fields"]] == headers
        assert spec["p14"]["batch_restricted_eligible"] is True
        prompt = projects.inference_spec(spec, "scan_1.jpg")
        assert "Baptism is recorded as Event Type Birth" in "\n".join(prompt["rules"])
        # Reference images in projects/P14_042/reference_images are for manual review only; none are sent.
        assert provider.calls == 0
    finally:
        await service.close()
