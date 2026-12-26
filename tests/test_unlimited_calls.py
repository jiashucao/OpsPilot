import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from opspilot.config import Settings
from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.budget import Budget, BudgetedModel
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime
from opspilot.orchestration.master import Master
from opspilot.orchestration.scheduler import Scheduler
from opspilot.orchestration.service import RunConfig


def test_default_diagnosis_has_no_count_or_token_caps():
    config = RunConfig()
    assert config.timeout is None
    from opspilot.cli import parser

    assert parser().parse_args(["run"]).timeout is None
    for field in [
        "max_model_calls",
        "max_tool_calls",
        "max_tokens",
        "worker_max_tokens",
        "max_steps",
    ]:
        assert getattr(config, field) is None
    assert AgentSpec(name="test", system_prompt="s").max_steps is None
    assert Settings(_env_file=None, llm_api_key="mock", llm_model="mock").llm_max_retries == 0
    master = Master(BudgetedModel(AsyncMock(), Budget()), MockEnvironment(), None, feedback=True)
    assert master.budget_state()["model_calls_remaining"] is None
    assert master.budget_state()["tool_calls_remaining"] is None


async def test_more_than_40_model_calls_and_100_tool_calls_no_implicit_duplicates():
    client = AsyncMock()
    count = 0

    async def chat(**kwargs):
        nonlocal count
        count += 1
        if count > 60:
            return response("done")
        result = response(name="query_metrics", arguments={"service": "checkout"})
        tool = result.message.tool_calls[0]
        result.message.tool_calls = [
            tool.model_copy(update={"id": f"{count}-a"}),
            tool.model_copy(update={"id": f"{count}-b"}),
        ]
        return result

    client.chat.side_effect = chat
    registry = MockEnvironment().registry()
    registry.cache_enabled = True
    budget = Budget()
    registry.budget = budget
    result = await AgentRuntime(BudgetedModel(client, budget), registry).run(
        AgentSpec(name="test", system_prompt="s", tools=("query_metrics",)),
        AgentTask(description="Explicitly repeat static observation then finish"),
    )
    assert result.state == "completed" and result.steps == 61
    assert client.chat.await_count == budget.model_calls == 61
    assert budget.tool_calls == 120
    assert registry.executed_calls == 1 and registry.cache_hits == 119
    assert budget.tokens == 61 * 15


async def test_unlimited_loop_still_obeys_timeout_without_network_yields():
    client = AsyncMock()
    client.chat.return_value = response(name="query_metrics", arguments={"service": "checkout"})
    registry = MockEnvironment().registry()
    registry.cache_enabled = True
    runtime = AgentRuntime(BudgetedModel(client, Budget()), registry)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            runtime.run(
                AgentSpec(name="test", system_prompt="s", tools=("query_metrics",)),
                AgentTask(description="keep observing"),
            ),
            timeout=0.03,
        )
    assert runtime.events[-1].data["state"] == "cancelled"


async def test_repeated_wait_does_not_restart_worker():
    client = AsyncMock()
    client.chat.return_value = response("done")
    scheduler = Scheduler(client, MockEnvironment().registry(), None)
    scheduler.spawn(AgentSpec(name="worker", system_prompt="s"), AgentTask(description="one"))
    first = (await scheduler.wait([]))["worker"]
    second = (await scheduler.wait([]))["worker"]
    assert first["run_id"] == second["run_id"] and client.chat.await_count == 1
    scheduler.assign("worker", AgentTask(description="two"))
    third = (await scheduler.wait([]))["worker"]
    assert third["run_id"] != first["run_id"] and client.chat.await_count == 2
    await scheduler.close()


async def test_master_cannot_reintroduce_step_cap_in_unlimited_mode():
    client = AsyncMock()
    client.chat.return_value = response(
        json.dumps(
            {
                "task_completion": "completed",
                "hypothesis_status": "INCONCLUSIVE",
                "summary": "No evidence",
                "actual_vs_expected": "not observed",
                "evidence": [],
                "gaps": ["Need tools"],
            }
        )
    )
    master = Master(BudgetedModel(client, Budget()), MockEnvironment(), None, feedback=True)
    result = await master.registry.execute(
        "spawn_agent",
        json.dumps(
            {
                "name": "worker",
                "expert_id": "workload_config",
                "task": "t",
                "max_steps": 1,
            }
        ),
        master.registry.names(),
        1,
    )
    assert result["ok"]
    assert master.scheduler.workers["worker"].spec.max_steps is None
    await master.scheduler.wait([])
    await master.scheduler.close()


@pytest.mark.parametrize("timeout,worker_timeout,expected", [(900, 300, 300), (20, 300, 20)])
async def test_worker_timeout_can_be_extended_but_stays_within_session(
    tmp_path, monkeypatch, timeout, worker_timeout, expected
):
    import opspilot.orchestration.service as module
    from opspilot.harness.mock_model import MockModel

    original = module.Master
    observed = []

    class CaptureMaster(original):
        def __init__(self, *args, **kwargs):
            observed.append(kwargs["worker_timeout"])
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(module, "Master", CaptureMaster)
    row = await module.DiagnosisService(tmp_path / "runs.sqlite3").run(
        MockModel(), MockEnvironment(), RunConfig(timeout=timeout, worker_timeout=worker_timeout)
    )
    assert row["status"] == "completed" and observed == [expected]
