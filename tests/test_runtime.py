import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from openai.types.chat import ChatCompletionMessage
from pydantic import BaseModel, ConfigDict

from opspilot.harness.agent import AgentSpec, AgentState, AgentTask
from opspilot.harness.llm.models import LLMResponse, TokenUsage
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.tools import Tool, ToolRegistry


class InspectArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service: str


def reply(content=None, calls=None, reason="stop", usage=True):
    return LLMResponse(
        ChatCompletionMessage(role="assistant", content=content, tool_calls=calls),
        TokenUsage(10, 5, 15) if usage else None,
        reason,
    )


def tool_call(name="inspect_service", arguments='{"service":"checkout"}', id="call_1"):
    return {"id": id, "type": "function", "function": {"name": name, "arguments": arguments}}


@pytest.fixture
def setup():
    handler = AsyncMock(return_value={"service": "checkout", "status": "unavailable"})
    registry = ToolRegistry()
    registry.register(Tool("inspect_service", "检查服务", InspectArgs, handler))
    spec = AgentSpec(name="diagnostician", system_prompt="根据观测诊断", tools=("inspect_service",))
    return registry, handler, spec


async def test_diagnosis_loop(setup):
    registry, handler, spec = setup
    llm = AsyncMock()
    llm.chat.side_effect = [reply(calls=[tool_call()], reason="tool_calls"), reply("服务不可用")]
    result = await AgentRuntime(llm, registry).run(spec, AgentTask(description="排查 checkout"))
    assert result.state == AgentState.COMPLETED
    assert result.answer == "服务不可用"
    assert result.steps == 2
    assert result.usage.total_tokens == 30 and result.usage_complete
    handler.assert_awaited_once()
    assert handler.call_args.args[0].service == "checkout"
    sent = llm.chat.call_args.kwargs["messages"]
    assert sent[-1]["role"] == "tool" and sent[-1]["tool_call_id"] == "call_1"
    assert json.loads(sent[-1]["content"])["data"]["status"] == "unavailable"
    assert [e.kind for e in result.events] == [
        "run_started",
        "llm_requested",
        "llm_responded",
        "tool_requested",
        "tool_finished",
        "llm_requested",
        "llm_responded",
        "run_finished",
    ]
    assert {e.run_id for e in result.events} == {result.run_id}


@pytest.mark.parametrize(
    "call,error",
    [
        (tool_call(name="shell"), "tool_not_allowed"),
        (tool_call(arguments="not-json"), "invalid_arguments"),
        (tool_call(arguments='{"service":1}'), "invalid_arguments"),
        (tool_call(arguments='{"service":"x","extra":1}'), "invalid_arguments"),
    ],
)
async def test_reject_tool_before_execution(setup, call, error):
    registry, handler, spec = setup
    llm = AsyncMock()
    llm.chat.side_effect = [reply(calls=[call], reason="tool_calls"), reply("需要其他证据")]
    result = await AgentRuntime(llm, registry).run(spec, AgentTask(description="排查"))
    handler.assert_not_awaited()
    assert json.loads(result.messages[3]["content"])["error"] == error
    assert result.state == AgentState.COMPLETED


async def test_registered_but_not_authorized(setup):
    registry, handler, _ = setup
    result = await registry.execute("inspect_service", '{"service":"x"}', (), 1)
    assert result["error"] == "tool_not_allowed"
    handler.assert_not_awaited()


async def test_tool_failure_is_returned_to_model(setup):
    registry, handler, spec = setup
    handler.side_effect = RuntimeError("sensitive-provider-detail")
    llm = AsyncMock()
    llm.chat.side_effect = [reply(calls=[tool_call()], reason="tool_calls"), reply("工具失败")]
    result = await AgentRuntime(llm, registry).run(spec, AgentTask(description="排查"))
    assert json.loads(result.messages[3]["content"])["error"] == "tool_execution_failed"
    assert "sensitive-provider-detail" not in repr(result)


async def test_tool_timeout(setup):
    registry, handler, _ = setup

    async def block(args):
        await asyncio.Event().wait()

    handler.side_effect = block
    result = await registry.execute(
        "inspect_service", '{"service":"x"}', ("inspect_service",), 0.01
    )
    assert result["error"] == "tool_timeout"


async def test_max_steps(setup):
    registry, handler, spec = setup
    llm = AsyncMock()
    llm.chat.return_value = reply(calls=[tool_call()], reason="tool_calls")
    result = await AgentRuntime(llm, registry).run(
        spec.model_copy(update={"max_steps": 2}),
        AgentTask(description="排查"),
    )
    assert result.state == AgentState.EXHAUSTED
    assert result.error == "max_steps_reached"
    assert llm.chat.await_count == handler.await_count == 2


async def test_tasks_are_isolated_and_usage_can_be_unknown(setup):
    registry, _, spec = setup
    llm = AsyncMock()
    llm.chat.return_value = reply("完成", usage=False)
    runtime = AgentRuntime(llm, registry)
    first = await runtime.run(spec, AgentTask(description="任务一", context="仅任务一可见"))
    second = await runtime.run(spec, AgentTask(description="任务二"))
    assert first.run_id != second.run_id
    assert "仅任务一可见" not in repr(second.messages)
    assert not second.usage_complete and second.usage.total_tokens == 0
    assert first.events is not second.events


async def test_llm_failure_and_truncation(setup):
    registry, _, spec = setup
    llm = AsyncMock()
    llm.chat.side_effect = RuntimeError("secret")
    runtime = AgentRuntime(llm, registry)
    result = await runtime.run(spec, AgentTask(description="排查"))
    assert result.state == AgentState.FAILED and result.error == "llm_request_failed"
    assert "secret" not in repr(result)
    llm.chat.side_effect = None
    llm.chat.return_value = reply("不完整结论", reason="length")
    result = await runtime.run(spec, AgentTask(description="排查"))
    assert result.state == AgentState.FAILED and result.answer is None


async def test_cancellation_propagates_and_records_event(setup):
    registry, handler, spec = setup
    started = asyncio.Event()

    async def block(args):
        started.set()
        await asyncio.Event().wait()

    handler.side_effect = block
    llm = AsyncMock()
    llm.chat.return_value = reply(calls=[tool_call()], reason="tool_calls")
    runtime = AgentRuntime(llm, registry)
    task = asyncio.create_task(runtime.run(spec, AgentTask(description="排查")))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime.events[-1].data["state"] == "cancelled"


async def test_multiple_calls_and_no_tools(setup):
    registry, handler, spec = setup
    llm = AsyncMock()
    llm.chat.side_effect = [
        reply(calls=[tool_call(id="a"), tool_call(id="b")], reason="tool_calls"),
        reply("完成"),
    ]
    result = await AgentRuntime(llm, registry).run(spec, AgentTask(description="排查"))
    assert handler.await_count == 2
    assert [m["tool_call_id"] for m in result.messages if m["role"] == "tool"] == ["a", "b"]
    llm.chat.side_effect = None
    llm.chat.return_value = reply("完成")
    await AgentRuntime(llm, registry).run(
        spec.model_copy(update={"tools": ()}),
        AgentTask(description="排查"),
    )
    assert llm.chat.call_args.kwargs["tools"] is None


async def test_dynamic_tool_visibility_is_enforced_at_execution(setup):
    registry, handler, spec = setup
    llm = AsyncMock()
    llm.chat.side_effect = [
        reply(calls=[tool_call()], reason="tool_calls"),
        reply("Cannot call hidden tool"),
    ]
    result = await AgentRuntime(llm, registry, tools_provider=lambda: ()).run(
        spec, AgentTask(description="t")
    )
    handler.assert_not_awaited()
    assert result.messages[3]["role"] == "tool"
    assert json.loads(result.messages[3]["content"])["error"] == "tool_not_allowed"
    assert llm.chat.call_args.kwargs["tools"] is None
