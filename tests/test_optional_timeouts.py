"""不限时默认值、显式超时和取消；不发真实请求，不等待历史时限。"""

import asyncio

import httpx
import pytest
from pydantic import ValidationError

from opspilot import cli
from opspilot.config import Settings
from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec
from opspilot.harness.llm.client import LLMClient
from opspilot.harness.mock_model import MockModel
from opspilot.harness.timeouts import shorter_timeout
from opspilot.orchestration.service import DiagnosisService, RunConfig


@pytest.mark.parametrize("value", [None, 0, "0", "none", "off"])
def test_all_limits_accept_unlimited(value):
    config = RunConfig(timeout=value, worker_timeout=value, tool_timeout=value)
    assert config.timeout is config.worker_timeout is config.tool_timeout is None
    assert AgentSpec(name="w", system_prompt="s", tool_timeout=value).tool_timeout is None
    settings = Settings(_env_file=None, llm_api_key="mock", llm_model="mock", llm_timeout=value)
    assert settings.llm_timeout is None


@pytest.mark.parametrize("value", [-1, "nan", "inf", True, "bad"])
def test_invalid_timeouts_are_rejected(value):
    with pytest.raises(ValidationError):
        RunConfig(timeout=value)


@pytest.mark.parametrize("value", ["0", "none", "120"])
def test_cli_exposes_each_limit(value):
    args = cli.parser().parse_args(
        [
            "run",
            "--timeout",
            value,
            "--worker-timeout",
            value,
            "--request-timeout",
            value,
            "--tool-timeout",
            value,
        ]
    )
    expected = 120 if value == "120" else None
    assert (
        args.timeout == args.worker_timeout == args.request_timeout == args.tool_timeout == expected
    )


@pytest.mark.parametrize("mode", ["single", "fixed", "dynamic", "feedback"])
async def test_default_core_has_no_hidden_deadline(tmp_path, monkeypatch, mode):
    recorded = []
    original = asyncio.timeout

    def capture(seconds):
        recorded.append(seconds)
        return original(seconds)

    monkeypatch.setattr(asyncio, "timeout", capture)
    row = await DiagnosisService(tmp_path / "mock.sqlite3").run(
        MockModel(),
        MockEnvironment(),
        RunConfig(mode=mode),
    )
    assert row["status"] == "completed"
    assert recorded and all(v is None for v in recorded)
    assert row["config"]["timeout"] is None and row["config"]["worker_timeout"] is None


async def test_sdk_has_no_default_fallback_deadline():
    captured = []

    def serve(request):
        captured.append(request.extensions["timeout"])
        return httpx.Response(
            200,
            json={
                "id": "mock",
                "object": "chat.completion",
                "created": 0,
                "model": "mock",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    settings = Settings(
        _env_file=None,
        llm_api_key="mock",
        llm_model="mock",
        llm_base_url="https://mock.invalid/v1",
        llm_timeout=None,
    )
    async with LLMClient(settings) as owned:
        assert owned.client.timeout is None
        assert owned.client._client.timeout.read is None
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(serve)) as http,
        LLMClient(settings, http_client=http) as model,
    ):
        assert model.client.timeout is None
        assert (await model.chat([{"role": "user", "content": "test"}])).message.content == "ok"
    assert captured and all(v is None for v in captured[0].values())


@pytest.mark.parametrize("request_timeout", [None, "180"])
async def test_cli_overrides_old_request_setting_without_network(
    tmp_path, monkeypatch, request_timeout
):
    from opspilot import config

    old = Settings(_env_file=None, llm_api_key="mock", llm_model="mock", llm_timeout=60)
    seen = []

    class OfflineClient(MockModel):
        def __init__(self, settings):
            seen.append(settings.llm_timeout)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr(config, "Settings", lambda: old)
    monkeypatch.setattr(cli, "LLMClient", OfflineClient)
    args = ["--db", str(tmp_path / "cli.sqlite3"), "run", "--real"]
    if request_timeout:
        args += ["--request-timeout", request_timeout]
    row = await cli.async_main(cli.parser().parse_args(args))
    assert row["status"] == "completed"
    assert seen == [None if request_timeout is None else 180]


async def test_unlimited_service_is_still_cancellable(tmp_path):
    reached = asyncio.Event()

    class WaitingModel:
        async def chat(self, **kwargs):
            reached.set()
            await asyncio.Event().wait()

    service = DiagnosisService(tmp_path / "cancel.sqlite3")
    task = asyncio.create_task(service.run(WaitingModel(), MockEnvironment(), session_id="cancel"))
    await asyncio.wait_for(reached.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = service.sessions.get("cancel")
    assert row["status"] == "cancelled" and row["error"] == "cancelled"


async def test_explicit_total_timeout_still_stops_run(tmp_path):
    class WaitingModel:
        async def chat(self, **kwargs):
            await asyncio.Event().wait()

    row = await DiagnosisService(tmp_path / "timed.sqlite3").run(
        WaitingModel(),
        MockEnvironment(),
        RunConfig(timeout=0.01),
    )
    assert row["status"] == "failed" and row["error"] == "diagnosis_timeout"


def test_optional_worker_deadline_is_composed_correctly():
    assert shorter_timeout(None, None) is None
    assert shorter_timeout(None, 90) == 90
    assert shorter_timeout(600, None) == 600
    assert shorter_timeout(600, 90) == 90
