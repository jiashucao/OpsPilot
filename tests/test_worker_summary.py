from unittest.mock import AsyncMock

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime
from opspilot.orchestration.scheduler import Scheduler


async def test_worker_summarizes_instead_of_more_queries_near_local_limit():
    model = AsyncMock()
    first = response(name="query_metrics", arguments={"service": "checkout"})
    first.usage.total_tokens = 9
    model.chat.side_effect = [
        first,
        response("Observed CPU=12%; pool=20/20; cause of exhaustion unknown"),
    ]
    spec = AgentSpec(
        name="worker",
        system_prompt="s",
        tools=("query_metrics",),
        max_tokens=10,
        summarize_at_fraction=0.75,
    )
    result = await AgentRuntime(model, MockEnvironment().registry()).run(
        spec, AgentTask(description="diagnose")
    )
    assert result.state == "completed"
    assert model.chat.call_args.kwargs["tools"] is None
    assert "预算收敛" in model.chat.call_args.kwargs["messages"][-1]["content"]
    assert result.events[-3].kind == "llm_requested"
    assert result.events[-3].data["phase"] == "summary"


async def test_exhausted_worker_keeps_partial_observations_for_master():
    model = AsyncMock()
    first = response(name="query_metrics", arguments={"service": "checkout"})
    first.usage.total_tokens = 15
    model.chat.return_value = first
    scheduler = Scheduler(model, MockEnvironment().registry(), None)
    scheduler.spawn(
        AgentSpec(name="worker", system_prompt="s", tools=("query_metrics",), max_tokens=10),
        AgentTask(description="t"),
    )
    rows = await scheduler.wait([])
    result = rows["worker"]
    assert result["state"] == "exhausted" and result["answer"] is None
    assert result["partial_evidence"][0]["tool"] == "query_metrics"
    assert "cpu_percent" in result["partial_evidence"][0]["excerpt"]
    await scheduler.close()
