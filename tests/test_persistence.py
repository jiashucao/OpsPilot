import asyncio
import sqlite3
from unittest.mock import AsyncMock

import pytest
from openai.types.chat import ChatCompletionMessage

from opspilot.harness.agent import AgentEvent, AgentSpec, AgentTask
from opspilot.harness.llm.models import LLMResponse, TokenUsage
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.tools import ToolRegistry
from opspilot.persistence.events import SQLiteEventStore


def test_reopen_order_and_run_isolation(tmp_path):
    path = tmp_path / "nested" / "events.sqlite3"
    store = SQLiteEventStore(path)
    events = [
        AgentEvent("run-a", "诊断", "tool_finished", 1, {"证据": [1, True, None]}),
        AgentEvent("run-b", "other", "run_started", 0),
        AgentEvent("run-a", "诊断", "run_finished", 1, {"state": "completed"}),
    ]
    for event in events:
        store.append(event)
    reopened = SQLiteEventStore(path)
    assert reopened.get_events("run-a") == [events[0], events[2]]
    assert reopened.get_events("run-b") == [events[1]]
    assert reopened.get_events("unknown") == []
    assert reopened.get_events("' OR 1=1 --") == []
    assert reopened.list_runs() == ["run-a", "run-b"]


@pytest.mark.parametrize("outcome", ["completed", "failed", "exhausted"])
async def test_runtime_events_persisted(tmp_path, outcome):
    path = tmp_path / "events.sqlite3"
    llm = AsyncMock()
    if outcome == "failed":
        llm.chat.side_effect = RuntimeError("private")
    elif outcome == "exhausted":
        llm.chat.return_value = LLMResponse(
            ChatCompletionMessage(
                role="assistant",
                tool_calls=[
                    {
                        "id": "c",
                        "type": "function",
                        "function": {"name": "unknown", "arguments": "{}"},
                    }
                ],
            ),
            TokenUsage(1, 1, 2),
            "tool_calls",
        )
    else:
        llm.chat.return_value = LLMResponse(
            ChatCompletionMessage(role="assistant", content="完成"), TokenUsage(1, 1, 2), "stop"
        )
    runtime = AgentRuntime(llm, ToolRegistry(), SQLiteEventStore(path))
    result = await runtime.run(
        AgentSpec(name="a", system_prompt="诊断", max_steps=1), AgentTask(description="故障")
    )
    saved = SQLiteEventStore(path).get_events(result.run_id)
    assert saved == result.events
    assert saved[-1].data["state"] == outcome


async def test_cancel_is_committed(tmp_path):
    path = tmp_path / "events.sqlite3"
    started = asyncio.Event()

    async def block(**kwargs):
        started.set()
        await asyncio.Event().wait()

    llm = AsyncMock()
    llm.chat.side_effect = block
    runtime = AgentRuntime(llm, ToolRegistry(), SQLiteEventStore(path))
    task = asyncio.create_task(
        runtime.run(AgentSpec(name="a", system_prompt="诊断"), AgentTask(description="故障"))
    )
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    reopened = SQLiteEventStore(path)
    saved = reopened.get_events(reopened.list_runs()[0])
    assert saved == runtime.events
    assert saved[-1].data["state"] == "cancelled"


async def test_storage_failure_stops_before_model():
    store = AsyncMock()
    # append 是同步协议，此处模拟磁盘写入失败。
    from unittest.mock import Mock

    store.append = Mock(side_effect=sqlite3.OperationalError("disk full"))
    llm = AsyncMock()
    runtime = AgentRuntime(llm, ToolRegistry(), store)
    with pytest.raises(sqlite3.OperationalError):
        await runtime.run(AgentSpec(name="a", system_prompt="诊断"), AgentTask(description="故障"))
    llm.chat.assert_not_awaited()
    assert runtime.events[0].kind == "run_started"


async def test_storage_failure_during_cancellation_preserves_cancel():
    from unittest.mock import Mock

    started = asyncio.Event()

    async def block(**kwargs):
        started.set()
        await asyncio.Event().wait()

    store = Mock()
    store.append.side_effect = [None, None, sqlite3.OperationalError("disk full")]
    llm = AsyncMock()
    llm.chat.side_effect = block
    runtime = AgentRuntime(llm, ToolRegistry(), store)
    task = asyncio.create_task(
        runtime.run(AgentSpec(name="a", system_prompt="诊断"), AgentTask(description="故障"))
    )
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime.events[-1].data["state"] == "cancelled"
