"""新图执行器的长循环、并发隔离与 LangChain 端到端离线验证。"""

import asyncio
from unittest.mock import AsyncMock, Mock

from langgraph.graph.state import CompiledStateGraph
from openai.types.chat import ChatCompletion

from opspilot.config import Settings
from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.llm.client import LLMClient
from opspilot.harness.mock_model import MockModel, response
from opspilot.harness.runtime import AgentRuntime
from opspilot.orchestration.service import DiagnosisService, RunConfig


async def test_graph_exceeds_default_recursion_limit_without_hidden_agent_cap():
    class LongModel:
        async def chat(self, messages, tools=None):
            count = sum(m["role"] == "tool" for m in messages)
            return (
                response(name="query_metrics", arguments={"service": "checkout"})
                if count < 35
                else response("done")
            )

    runtime = AgentRuntime(LongModel(), MockEnvironment().registry())
    assert isinstance(runtime.graph, CompiledStateGraph)
    result = await runtime.run(
        AgentSpec(name="long", system_prompt="test", tools=("query_metrics",)),
        AgentTask(description="test"),
    )
    assert result.state == "completed" and result.steps == 36
    assert result.usage.total_tokens == 36 * 15
    path = result.events[-1].data["graph_path"]
    assert path[:3] == ["prepare", "model", "tools"]
    assert path[-1] == "receipt" and path.count("tools") == 35
    assert {e.data["graph_node"] for e in result.events} == {"start", "model", "tools", "receipt"}


async def test_shared_compiled_graph_keeps_concurrent_runs_isolated():
    class EchoModel:
        async def chat(self, messages, tools=None):
            await asyncio.sleep(0)
            return response(messages[-1]["content"])

    runtime = AgentRuntime(EchoModel(), MockEnvironment().registry())
    first, second = await asyncio.gather(
        *(
            runtime.run(AgentSpec(name=name, system_prompt="test"), AgentTask(description=name))
            for name in ("first-private-task", "second-private-task")
        )
    )
    assert first.answer == "first-private-task" and second.answer == "second-private-task"
    assert first.run_id != second.run_id
    assert "first-private-task" not in str(second.messages)
    assert {e.run_id for e in first.events} == {first.run_id}
    assert {e.run_id for e in second.events} == {second.run_id}


async def test_langchain_model_and_tools_drive_dynamic_feedback_graph_offline(
    tmp_path, monkeypatch
):
    scripted = MockModel()

    async def complete(**kwargs):
        result = await scripted.chat(kwargs["messages"], kwargs.get("tools"))
        raw = Mock(headers={})
        raw.parse.return_value = ChatCompletion.model_validate(
            {
                "id": "offline",
                "object": "chat.completion",
                "created": 0,
                "model": "mock",
                "choices": [
                    {
                        "index": 0,
                        "message": result.message.model_dump(exclude_none=True),
                        "finish_reason": result.finish_reason,
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }
        )
        return raw

    settings = Settings(
        _env_file=None,
        llm_api_key="offline-key",
        llm_model="mock",
        llm_base_url="https://mock.invalid/v1",
        llm_max_retries=0,
    )
    async with LLMClient(settings) as model:
        transport = AsyncMock(side_effect=complete)
        monkeypatch.setattr(model.client.chat.completions.with_raw_response, "create", transport)
        service = DiagnosisService(tmp_path / "sessions.sqlite3")
        run = await service.run(model, MockEnvironment(), RunConfig(mode="feedback"))
    assert run["status"] == "completed" and run["report"]["component"] == "checkout"
    assert run["feedback"] and run["metrics"]["agents_created"] == 2
    assert run["metrics"]["model_calls"] == transport.await_count
    assert run["metrics"]["tokens"] == transport.await_count * 15
    assert run["metrics"]["usage_complete"]
    events = service.events.session_events(run["id"])
    assert all(
        e["data"]["runtime"] == "langchain-langgraph" for e in events if e["kind"] == "run_started"
    )
    assert len([e for e in events if e["kind"] == "skills_loaded"]) == 2
