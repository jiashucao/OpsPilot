import json
from unittest.mock import AsyncMock

import pytest

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec, AgentState, AgentTask
from opspilot.harness.context import compact
from opspilot.harness.mock_model import MockModel, response
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.tools import Tool, ToolRegistry
from opspilot.orchestration.master import Empty, Master
from opspilot.persistence.events import SQLiteEventStore


async def test_old_turns_removed_state_retained_and_archive_complete(tmp_path):
    registry = ToolRegistry()

    async def observe(args):
        return "OBSERVATION_" + "x" * 4000

    registry.register(Tool("observe", "observation", Empty, observe))
    model = AsyncMock()
    model.chat.side_effect = [response(name="observe"), response(name="observe"), response("done")]
    store = SQLiteEventStore(tmp_path / "events.sqlite3")
    runtime = AgentRuntime(
        model,
        registry,
        store,
        context_provider=lambda: {
            "hypothesis": "CPU rejected; investigate connection pool",
            "run_id": "source-run",
        },
    )
    result = await runtime.run(
        AgentSpec(name="master", system_prompt="system", tools=("observe",)),
        AgentTask(description="task"),
    )
    sent = model.chat.call_args.kwargs["messages"]
    assert len([m for m in sent if m["role"] == "tool"]) == 1
    assert "CPU rejected" in str(sent) and "source-run" in str(sent)
    assert len([m for m in result.messages if m["role"] == "tool"]) == 2
    stored = store.get_events(result.run_id)
    assert len([e for e in stored if e.kind == "tool_finished"]) == 2
    assert len([e for e in stored if e.kind == "llm_responded"]) == 3
    assert "OBSERVATION_" in str(stored)


async def test_field_errors_are_actionable_and_do_not_echo_input():
    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    result = await master.registry.execute(
        "assign_task",
        json.dumps({"agent_id": "a", "task": "t", "tools": ["secret-input-value"]}),
        master.registry.names(),
        1,
    )
    assert result["error"] == "invalid_arguments"
    assert {"field": "tools", "type": "extra_forbidden"} in result["details"]
    assert "secret-input-value" not in str(result)
    assert "tools" not in result["allowed_fields"]


async def test_terminal_tool_does_not_request_an_extra_model_call():
    registry = ToolRegistry()

    async def finish(args):
        return {"accepted": True}

    registry.register(Tool("finish", "finish", Empty, finish, terminal=True))
    model = AsyncMock()
    model.chat.return_value = response(name="finish")
    result = await AgentRuntime(model, registry).run(
        AgentSpec(name="a", system_prompt="s", tools=("finish",)), AgentTask(description="task")
    )
    assert result.state == AgentState.COMPLETED
    assert model.chat.await_count == 1


async def test_terminal_rejection_allows_correction():
    registry = ToolRegistry()
    handler = AsyncMock(side_effect=[ValueError("not ready"), {"accepted": True}])
    registry.register(Tool("finish", "finish", Empty, handler, terminal=True))
    model = AsyncMock()
    model.chat.side_effect = [response(name="finish"), response(name="finish")]
    result = await AgentRuntime(model, registry).run(
        AgentSpec(name="a", system_prompt="s", tools=("finish",)), AgentTask(description="task")
    )
    assert result.state == AgentState.COMPLETED and model.chat.await_count == 2


async def test_archived_observation_read_is_bounded_and_session_scoped():
    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    master.scheduler.observations["known"] = {"result": {"answer": "LONG_EVIDENCE_" * 1000}}
    result = await master.registry.execute(
        "read_observation", '{"run_id":"known","limit":200}', master.registry.names(), 1
    )
    assert result["ok"] and len(result["data"]["excerpt"]) == 200
    assert result["data"]["next_offset"] == 200
    foreign = await master.registry.execute(
        "read_observation", '{"run_id":"foreign"}', master.registry.names(), 1
    )
    assert not foreign["ok"]


async def test_working_state_bounded_but_observations_remain_complete():
    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    master.scheduler.spawn(
        AgentSpec(name="a", system_prompt="x" * 10000, tools=("query_metrics",)),
        AgentTask(description="x" * 10000),
    )
    await master.scheduler.wait([])
    result = master.scheduler.workers["a"].result
    result["answer"] = "long-secret-observation" * 10000
    state = master.working_state()
    # 与运行时实际字符预算一致，避免把中文的JSON转义长度当上下文长度。
    assert len(json.dumps(state, ensure_ascii=False)) < 4000
    assert "system_prompt" not in str(state)
    assert len(result["answer"]) > 100000
    await master.scheduler.close()


def test_window_never_splits_parallel_tool_calls():
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "task"},
        {"role": "assistant", "tool_calls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "a", "content": "one"},
        {"role": "tool", "tool_call_id": "b", "content": "two"},
    ]
    sent = compact(messages, 10000, state={"hypothesis": "h"}, recent_blocks=1)
    assert [m["tool_call_id"] for m in sent if m["role"] == "tool"] == ["a", "b"]


@pytest.mark.parametrize(
    "sid", ["a615514dbfff41da8e86be8f38ae1bcc", "94fd1226cdd2491e8fa6f507addf4673"]
)
def test_saved_real_history_replay_uses_less_message_space(sid):
    from pathlib import Path

    if not Path("results/opspilot.sqlite3").is_file():
        pytest.skip("Real trace archive not present; never call API from tests")
    from scripts.replay_context import measure

    row = measure("results/opspilot.sqlite3", sid)
    if not row["requests"]:
        pytest.skip("Real trace session absent")
    assert row["overflow_requests"] == 0
    assert row["after_chars"] < row["before_chars"]


async def test_observation_search_keeps_matching_error_without_paging_tables():
    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    master.scheduler.observations["r"] = {
        "result": {"answer": "summary"},
        "evidence": [
            {"name": "GetResources", "result": {"data": "healthy\n" * 5000}},
            {
                "name": "DescribeResource",
                "result": {"data": "Events:\nFailedCreate: invalid service account\nNo Pod"},
            },
        ],
    }
    reply = await master.registry.execute(
        "read_observation",
        json.dumps({"run_id": "r", "query": "FailedCreate", "limit": 2000}),
        master.registry.names(),
        1,
    )
    assert reply["ok"]
    assert "invalid service account" in reply["data"]["excerpt"]
    assert "healthy" not in reply["data"]["excerpt"]
    assert reply["data"]["next_offset"] is None
    index = await master.registry.execute(
        "read_observation", '{"run_id":"r"}', master.registry.names(), 1
    )
    assert "evidence_index" in index["data"]["excerpt"]
