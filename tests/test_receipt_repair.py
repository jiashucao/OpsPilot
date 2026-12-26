import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime


def receipt():
    return {
        "task_completion": "completed",
        "hypothesis_status": "CONTRADICTED",
        "summary": "CPU=12%",
        "actual_vs_expected": "Expected high CPU, observed12%",
        "evidence": ["query_metrics CPU=12%"],
        "gaps": [],
    }


async def test_repair_keeps_run_and_does_not_reexecute_tools_even_if_model_requests_them():
    client = AsyncMock()
    broken = json.dumps(receipt())[:-1]
    client.chat.side_effect = [
        response(name="query_metrics", arguments={"service": "checkout"}),
        response(broken),
        response(name="query_metrics", arguments={"service": "checkout"}),
        response(json.dumps(receipt())),
    ]
    registry = MockEnvironment().registry()
    runtime = AgentRuntime(client, registry)
    result = await runtime.run(
        AgentSpec(
            name="worker", system_prompt="s", tools=("query_metrics",), output_format="task_json"
        ),
        AgentTask(description="Check CPU"),
    )
    assert result.state == "completed" and json.loads(result.answer) == {
        **receipt(),
        "critical_findings": [],
        "decision_gaps": [],
    }
    assert registry.executed_calls == 1 and client.chat.await_count == 4
    assert len([e for e in result.events if e.kind == "run_started"]) == 1
    assert len([e for e in result.events if e.kind == "tool_requested"]) == 1
    requests = [e for e in result.events if e.kind == "llm_requested"]
    assert [e.data["phase"] for e in requests] == [
        "execution",
        "execution",
        "receipt_repair",
        "receipt_repair",
    ]
    for call in client.chat.call_args_list[2:]:
        assert call.kwargs["tools"] is None
        assert broken in json.loads(call.kwargs["messages"][-1]["content"])["original_response"]
    assert result.usage.total_tokens == 60


async def test_repair_failure_preserves_original_observation_and_safe_error():
    client = AsyncMock()
    client.chat.side_effect = [
        response(name="query_metrics", arguments={"service": "checkout"}),
        response("bad JSON"),
        RuntimeError("do-not-record-secret"),
    ]
    result = await AgentRuntime(client, MockEnvironment().registry()).run(
        AgentSpec(
            name="worker", system_prompt="s", tools=("query_metrics",), output_format="task_json"
        ),
        AgentTask(description="Check CPU"),
    )
    assert result.error == "receipt_repair_failed"
    assert len([e for e in result.events if e.kind == "tool_finished"]) == 1
    assert "do-not-record-secret" not in str(result.events)


async def test_receipt_repair_remains_cancellable():
    client = AsyncMock()

    async def pending(*args, **kwargs):
        if client.chat.await_count == 1:
            return response("bad JSON")
        await asyncio.Event().wait()

    client.chat.side_effect = pending
    runtime = AgentRuntime(client, MockEnvironment().registry())
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            runtime.run(
                AgentSpec(name="worker", system_prompt="s", output_format="task_json"),
                AgentTask(description="Check CPU"),
            ),
            timeout=0.02,
        )
    assert runtime.events[-1].data["state"] == "cancelled"


async def test_schema_repair_only_changes_invalid_fields_not_valid_evidence():
    original = {**receipt(), "task_completion": "partially_done"}
    proposed = {
        **receipt(),
        "task_completion": "partial",
        "summary": "invented replacement",
        "evidence": ["invented evidence"],
        "actual_vs_expected": "new claim",
    }
    client = AsyncMock()
    client.chat.side_effect = [response(json.dumps(original)), response(json.dumps(proposed))]
    result = await AgentRuntime(client, MockEnvironment().registry()).run(
        AgentSpec(name="worker", system_prompt="s", output_format="task_json"),
        AgentTask(description="test"),
    )
    assert result.state == "completed"
    actual = json.loads(result.answer)
    assert actual == {
        **original,
        "task_completion": "partial",
        "critical_findings": [],
        "decision_gaps": [],
    }
