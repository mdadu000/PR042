import pytest

pytest.skip("Legacy cloud guideline workflow removed in the guidelines-first redesign.", allow_module_level=True)

"""Exercise guideline generation and recovery without using a cloud provider."""
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openpyxl import Workbook

from app import main
from app.ai_engine import AIEngine
from app.batches import BatchService, GuidelineResponseError, _parse_guideline_response
from app.config import Settings
from app.provider import NVIDIAProvider, ProviderError


def settings_for(tmp_path, **options):
    return Settings(_env_file=None, storage_dir=tmp_path, database_path=tmp_path/"test.db",
                    min_free_disk_gb=1, **options)


async def test_qwen_guideline_budget_and_compact_retry(tmp_path, monkeypatch):
    settings = settings_for(tmp_path, nvidia_api_key="synthetic", max_completion_tokens=7250)
    nvidia = NVIDIAProvider(settings)
    engine = AIEngine(settings, nvidia)
    service = BatchService(settings, engine)

    def reply(content, reason, tokens):
        return SimpleNamespace(model=settings.nvidia_primary_model,
            choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=reason)],
            usage=SimpleNamespace(model_dump=lambda: {"prompt_tokens": 226, "completion_tokens": tokens}))

    complete = AsyncMock(side_effect=[
        reply(None, "length", 7250),
        reply('```json\n{"fields":[{"name":"Nom"}]}\n```', "stop", 24),
        reply('{"fields":[]}', "stop", 7),
    ])
    monkeypatch.setattr(nvidia.client.chat.completions, "create", complete)
    await service.initialize()
    try:
        source = tmp_path/"instructions.txt"
        source.write_text("Extract Nom.")
        _, spec, _ = await service.interpret_guidelines_path(source, source.name)
        assert spec["fields"][0]["name"] == "Nom"
        assert (await service.interpret_guidelines_path(source, source.name))[2]
        assert complete.await_count == 2
        first, retry = [call.kwargs for call in complete.await_args_list]
        for request in (first, retry):
            assert request["model"] == "qwen/qwen4-35b-a3b"
            assert request["max_tokens"] == 7250
            assert request["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}
            assert request["response_format"]["type"] == "json_schema"
            assert request["messages"][0]["content"][0]["text"].endswith("Extract Nom.")
        assert "compact form" in retry["messages"][0]["content"][0]["text"]
        async with service._db() as db:
            usage = await db.execute_fetchall("SELECT completion_tokens FROM usage ORDER BY id")
            assert [row[0] for row in usage] == [7250, 24]
        await nvidia.interpret_guidelines(settings.nvidia_fallback_model, "Example.")
        assert not complete.await_args.kwargs.get("extra_body")
    finally:
        await service.close()
        await engine.close()


@pytest.mark.parametrize("result, message", [
    ({"text": '{"fields":[]}', "finish_reason": "length"}, "output limit"),
    ({"text": "", "finish_reason": "MAX_TOKENS"}, "output limit"),
    ({"text": " "}, "no answer"),
    ({"text": '<think>{"fields":[{"name":"private"}]}</think>'}, "no answer"),
    ({"text": '{"fields":[{"name":"private"}]'}, "invalid JSON"),
    ({"text": '{"fields":[]} {"fields":[]}'}, "invalid JSON"),
    ({"text": '{"fields":[{"name":"private"},{"name":"private"}]}'}, "schema"),
    ({"text": '{"rules":["private"]}'}, "schema"),
])
def test_invalid_sections_are_rejected_without_echoing_content(result, message):
    with pytest.raises(GuidelineResponseError, match=message) as error:
        _parse_guideline_response(result, "text section 1")
    assert "private" not in str(error.value)
    assert "section section" not in str(error.value)


async def test_no_automatic_retry_when_disabled_or_filtered(tmp_path):
    provider = AsyncMock()
    provider.interpret_guidelines.side_effect = [
        {"text": "invalid"}, {"text": "", "finish_reason": "content_filter"},
    ]
    service = BatchService(settings_for(tmp_path, max_retries=0), provider)
    with pytest.raises(GuidelineResponseError):
        await service._interpret_section("model", "text", None, "text section 1")
    service.settings.max_retries = 2
    with pytest.raises(ProviderError):
        await service._interpret_section("model", "text", None, "text section 1")
    assert provider.interpret_guidelines.await_count == 2


async def test_xlsx_job_pauses_and_resumes_only_the_failed_section(tmp_path, monkeypatch):
    settings = settings_for(tmp_path)
    (tmp_path/"tmp_uploads").mkdir()
    workbook = Workbook()
    workbook.active["A1"] = "General instructions"
    workbook.create_sheet("Fields")["A1"] = "Extract Nom."
    source = io.BytesIO()
    workbook.save(source)
    provider = SimpleNamespace(interpret_guidelines=AsyncMock(side_effect=[
        {"text": '{"fields":[], "rules":["Preserve spelling"], "language_policy":""}'},
        {"text": '{"fields":[', "finish_reason": "length"},
        {"text": "private", "finish_reason": "length"},
        {"text": '{"fields":[{"name":"Nom"}], "language_policy":""}'},
        {"text": '{"fields":[], "language_policy":""}'},  # workbook formatting notes
    ]))
    service = BatchService(settings, provider)
    monkeypatch.setattr(main, "settings", settings)
    monkeypatch.setattr(main, "batch_service", service)
    monkeypatch.setattr(main, "guideline_jobs", {})
    monkeypatch.setattr(main, "guideline_retry_functions", {})
    await service.initialize()
    try:
        source.seek(0)
        upload = main.UploadFile(file=source, filename="guide.xlsx")
        job_id = (await main.interpret_guidelines(upload, True))["job_id"]
        await main.guideline_tasks[job_id]
        paused = await main.guideline_job(job_id)
        assert paused["status"] == "paused" and not paused["quota_exhausted"]
        assert "output limit on text section 2" in paused["error"]
        assert "private" not in json.dumps(paused)
        async with service._db() as db:
            assert len(await db.execute_fetchall("SELECT * FROM guideline_sections")) == 1
            assert not await db.execute_fetchall("SELECT * FROM guideline_cache")
        await main.retry_guideline_job(job_id)
        await main.guideline_tasks[job_id]
        ready = await main.guideline_job(job_id)
        assert ready["status"] == "ready" and ready["error"] is None
        assert ready["spec"]["coverage"]["worksheets_interpreted"] == 2
        assert ready["spec"]["rules"] == ["Preserve spelling"]
        assert ready["spec"]["fields"][0]["name"] == "Nom"
        calls = provider.interpret_guidelines.await_args_list
        assert len(calls) == 5
        assert calls[1].args == calls[2].args == calls[3].args
        assert "Workbook tables" in calls[4].args[1]
    finally:
        await service.close()
