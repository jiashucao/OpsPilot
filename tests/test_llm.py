import json
from unittest.mock import AsyncMock, Mock

import pytest
from openai import APITimeoutError
from openai.types.chat import ChatCompletion

from opspilot.config import Settings
from opspilot.harness.llm import LLMClient, LLMResponseError


@pytest.fixture
def settings():
    # 显式覆盖配置，不读取用户真实 .env 或使用真实凭据。
    return Settings(
        _env_file=None,
        llm_api_key="mock-key",
        llm_model="mock-model",
        llm_base_url="https://mock.invalid/v1",
        llm_timeout=3,
        llm_max_retries=0,
    )


@pytest.fixture
def completion():
    return {
        "id": "mock-completion",
        "object": "chat.completion",
        "created": 0,
        "model": "mock-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "诊断完成"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
    }


@pytest.fixture
async def client(settings):
    async with LLMClient(settings) as instance:
        yield instance


def mock_create(monkeypatch, client, completion):
    raw = Mock(headers={})
    raw.parse.return_value = ChatCompletion.model_validate(completion)
    create = AsyncMock(return_value=raw)
    monkeypatch.setattr(client.client.chat.completions.with_raw_response, "create", create)
    return create


async def test_chat_and_usage(monkeypatch, client, completion):
    create = mock_create(monkeypatch, client, completion)
    messages = [{"role": "user", "content": "排查服务异常"}]
    result = await client.chat(messages)
    assert result.message.content == "诊断完成"
    assert result.finish_reason == "stop"
    assert (result.usage.input_tokens, result.usage.output_tokens, result.usage.total_tokens) == (
        12,
        8,
        20,
    )
    assert create.await_count == 1
    assert create.call_args.kwargs["model"] == "mock-model"
    assert create.call_args.kwargs["messages"] == messages


async def test_function_call_and_tool_result_roundtrip(monkeypatch, client, completion):
    completion["choices"][0].update(
        message={
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "inspect_service", "arguments": '{"service":"checkout"}'},
                }
            ],
        },
        finish_reason="tool_calls",
    )
    create = mock_create(monkeypatch, client, completion)
    tools = [
        {
            "type": "function",
            "function": {
                "name": "inspect_service",
                "parameters": {
                    "type": "object",
                    "properties": {"service": {"type": "string"}},
                    "required": ["service"],
                },
            },
        }
    ]
    messages = [{"role": "user", "content": "诊断 checkout"}]
    result = await client.chat(messages, tools)
    call = result.message.tool_calls[0]
    assert result.message.content is None
    assert result.finish_reason == "tool_calls"
    assert call.id == "call_1"
    assert call.function.name == "inspect_service"
    assert json.loads(call.function.arguments) == {"service": "checkout"}
    assert create.call_args.kwargs["tools"] == tools
    messages.extend(
        [
            result.message.model_dump(exclude_none=True),
            {"role": "tool", "tool_call_id": call.id, "content": "服务正常"},
        ]
    )
    await client.chat(messages, tools)
    assert create.call_args.kwargs["messages"][-1]["tool_call_id"] == "call_1"


@pytest.mark.parametrize(
    "usage", [None, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}]
)
async def test_missing_and_zero_usage(monkeypatch, client, completion, usage):
    completion["usage"] = usage
    mock_create(monkeypatch, client, completion)
    result = await client.chat([{"role": "user", "content": "test"}], tools=[])
    if usage is None:
        assert result.usage is None
    else:
        assert result.usage.total_tokens == 0


async def test_empty_choices(monkeypatch, client, completion):
    completion["choices"] = []
    mock_create(monkeypatch, client, completion)
    with pytest.raises(LLMResponseError, match="no choices"):
        await client.chat([{"role": "user", "content": "test"}])


async def test_empty_messages(client):
    with pytest.raises(ValueError, match="messages"):
        await client.chat([])


async def test_sdk_failure_propagates(monkeypatch, client):
    error = APITimeoutError(request=Mock(headers={}))
    create = AsyncMock(side_effect=error)
    monkeypatch.setattr(client.client.chat.completions.with_raw_response, "create", create)
    with pytest.raises(APITimeoutError):
        await client.chat([{"role": "user", "content": "test"}])
    assert create.await_count == 1  # 适配层不叠加 SDK 重试。


async def test_settings_forwarded_and_context_closes(settings):
    async with LLMClient(settings) as client:
        assert client.client.timeout == 3
        assert client.client.max_retries == 0
        assert str(client.client.base_url) == "https://mock.invalid/v1/"
    assert client.client.is_closed()


async def test_output_limit_forwarded_to_provider(settings, completion, monkeypatch):
    settings = settings.model_copy(update={"llm_max_output_tokens": 8192})
    async with LLMClient(settings) as instance:
        create = mock_create(monkeypatch, instance, completion)
        await instance.chat([{"role": "user", "content": "test"}])
        assert create.call_args.kwargs["extra_body"] == {"max_tokens": 8192}


async def test_actual_langchain_http_payload_and_malformed_tool_roundtrip(settings, completion):
    import httpx

    requests = []

    def serve(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=completion)

    completion["choices"][0].update(
        message={
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "invalid",
                    "type": "function",
                    "function": {"name": "inspect_service", "arguments": "not-json"},
                }
            ],
        },
        finish_reason="tool_calls",
    )
    settings = settings.model_copy(update={"llm_max_output_tokens": 256})
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(serve)) as http,
        LLMClient(settings, http_client=http) as instance,
    ):
        result = await instance.chat([{"role": "user", "content": "test"}])
        assert result.message.tool_calls[0].function.arguments == "not-json"
        await instance.chat(
            [
                {"role": "user", "content": "test"},
                result.message.model_dump(exclude_none=True),
                {"role": "tool", "tool_call_id": "invalid", "content": "invalid_arguments"},
            ]
        )
    assert len(requests) == 2
    assert requests[0]["max_tokens"] == 256
    assert "max_completion_tokens" not in requests[0]
    assert requests[1]["messages"][1]["tool_calls"][0]["function"]["arguments"] == "not-json"
