import asyncio
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.budget import Budget, BudgetedModel
from opspilot.harness.mock_model import MockModel
from opspilot.harness.tools import Tool, ToolRegistry, ToolRejected
from opspilot.orchestration.policy import DelegationPolicy
from opspilot.orchestration.scheduler import Scheduler
from opspilot.orchestration.service import DiagnosisService, RunConfig


def scheduler(**policy):
    registry = MockEnvironment().registry()
    registry.cache_enabled = True
    return Scheduler(MockModel(), registry, None, policy=DelegationPolicy(**policy))


def spec(name, tools=("query_metrics",)):
    return AgentSpec(name=name, system_prompt="Observe", tools=tools)


def task():
    return AgentTask(description="Collect evidence")


async def test_initial_two_and_one_followup_task_per_round():
    s = scheduler(
        initial_agents=2, additions_per_round=1, prefer_reuse=False, stop_without_new_evidence=False
    )
    try:
        s.spawn(spec("a"), task())
        s.spawn(spec("b"), task())
        with pytest.raises(ToolRejected, match="round_dispatch_limit"):
            s.spawn(spec("c"), task())
        await s.wait([])
        s.spawn(
            spec("c"), task(), evidence_gap="Need logs", reuse_reason="Need separate capability"
        )
        with pytest.raises(ToolRejected, match="round_dispatch_limit"):
            s.assign("a", task(), evidence_gap="Another question")
    finally:
        await s.close()


async def test_gap_and_reuse_enforced_without_spending_round_slots():
    s = scheduler()
    try:
        s.spawn(spec("a", ("query_metrics", "query_logs")), task())
        await s.wait([])
        with pytest.raises(ToolRejected, match="evidence_gap_required"):
            s.assign("a", task())
        with pytest.raises(ToolRejected, match="reuse_available_agent"):
            s.spawn(spec("b"), task(), evidence_gap="Need more")
        with pytest.raises(ToolRejected, match="reuse_available_agent"):
            s.spawn(spec("b"), task(), evidence_gap="Need more", reuse_reason="Prefer new role")
        assert s.created == 1 and s.round_index == 0
        s.assign("a", task(), evidence_gap="Inspect missing logs")
        assert s.round_index == 1
        await s.wait([])
        assert not s.last_round_gained and s.convergence_reason() is None
        repeated = AgentTask(
            description="Repeat",
            evidence_request={
                "checks": [{"tool": "query_metrics", "arguments": {"service": "checkout"}}]
            },
        )
        with pytest.raises(ToolRejected, match="repeated_evidence_plan"):
            s.assign("a", repeated, evidence_gap="Repeat")
        fresh = AgentTask(
            description="New target",
            evidence_request={
                "checks": [{"tool": "query_logs", "arguments": {"service": "database"}}]
            },
        )
        s.assign("a", fresh, evidence_gap="New target remains investigable")
    finally:
        await s.close()


async def test_distinct_capability_allows_new_agent():
    s = scheduler()
    try:
        s.spawn(spec("metrics"), task())
        await s.wait([])
        s.spawn(
            spec("logs", ("query_logs",)),
            task(),
            evidence_gap="Missing log observation",
            reuse_reason="Existing role lacks query_logs",
        )
        assert s.created == 2
        await s.wait([])
        assert s.last_round_gained
    finally:
        await s.close()


async def test_replanning_limit_and_disable():
    s = scheduler(max_replanning_rounds=1, stop_without_new_evidence=False)
    try:
        s.spawn(spec("a"), task())
        await s.wait([])
        s.assign("a", task(), evidence_gap="Follow up")
        await s.wait([])
        with pytest.raises(ToolRejected, match="replanning_limit"):
            s.assign("a", task(), evidence_gap="Third round")
    finally:
        await s.close()
    s = scheduler(enabled=False)
    try:
        for name in ["a", "b", "c"]:
            s.spawn(spec(name), task())
        assert s.created == 3
    finally:
        await s.close()


async def test_low_budget_rejects_both_new_and_reassigned_work():
    budget = Budget(max_tokens=100)
    s = Scheduler(
        BudgetedModel(MockModel(), budget),
        MockEnvironment().registry(),
        None,
        policy=DelegationPolicy(),
    )
    try:
        s.spawn(spec("a"), task())
        await s.wait([])
        budget.tokens = 75
        with pytest.raises(ToolRejected, match="report_budget_reserve"):
            s.spawn(spec("b"), task(), evidence_gap="Gap", reuse_reason="Reason")
        with pytest.raises(ToolRejected, match="report_budget_reserve"):
            s.assign("a", task(), evidence_gap="Gap")
    finally:
        await s.close()


async def test_static_concurrent_queries_share_one_execution_and_keep_origin():
    class Args(BaseModel):
        service: str

    handler = AsyncMock()

    async def observe(args):
        await asyncio.sleep(0.01)
        return {"value": [1, 2]}

    handler.side_effect = observe
    registry = ToolRegistry()
    registry.cache_enabled = True
    registry.register(Tool("read", "read", Args, handler))
    first, second = await asyncio.gather(
        registry.execute(
            "read", '{"service":"checkout"}', ("read",), 1, source={"run_id": "first"}
        ),
        registry.execute(
            "read", '{"service":"checkout"}', ("read",), 1, source={"run_id": "second"}
        ),
    )
    assert handler.await_count == 1 and registry.cache_hits == 1
    assert not first["cache"]["hit"] and second["cache"]["hit"]
    assert second["cache"]["source"] == {"run_id": "first"}
    assert not second["cache"]["independent_evidence"]
    second["data"]["value"].append(3)
    third = await registry.execute("read", '{"service":"checkout"}', ("read",), 1)
    assert third["data"]["value"] == [1, 2]
    denied = await registry.execute("read", '{"service":"checkout"}', (), 1)
    assert denied["error"] == "tool_not_allowed"


async def test_failed_and_live_queries_not_cached():
    class Args(BaseModel):
        pass

    handler = AsyncMock(side_effect=[ValueError("failed"), {"ok": 1}, {"ok": 2}])
    registry = ToolRegistry()
    registry.cache_enabled = True
    registry.register(Tool("read", "read", Args, handler))
    assert not (await registry.execute("read", "{}", ("read",), 1))["ok"]
    assert (await registry.execute("read", "{}", ("read",), 1))["data"] == {"ok": 1}
    registry.cache_enabled = False
    assert (await registry.execute("read", "{}", ("read",), 1))["data"] == {"ok": 2}
    assert handler.await_count == 3


async def test_static_reuse_shared_by_all_experiment_modes(tmp_path):
    service = DiagnosisService(tmp_path / "db.sqlite3")
    row = await service.run(MockModel(), MockEnvironment(), RunConfig(mode="fixed"))
    assert row["status"] == "completed"
    assert row["metrics"]["diagnostic_executed_calls"] == 2
    # 两个可用专家各查一类工具，汇总Agent重查时复用这两个观测。
    assert row["metrics"]["diagnostic_cache_hits"] == 2
    assert row["metrics"]["tool_calls"] == 4
    assert {a["expert_id"] for a in row["task_attempts"]} == {"workload_config", "application_logs"}


async def test_cancelling_cache_waiter_preserves_original_execution():
    class Args(BaseModel):
        pass

    started = asyncio.Event()
    release = asyncio.Event()

    async def observe(args):
        started.set()
        await release.wait()
        return "complete"

    registry = ToolRegistry()
    registry.cache_enabled = True
    registry.register(Tool("read", "read", Args, observe))
    first = asyncio.create_task(registry.execute("read", "{}", ("read",), 1))
    await started.wait()
    waiter = asyncio.create_task(registry.execute("read", "{}", ("read",), 1))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    release.set()
    assert (await first)["ok"]
    assert (await registry.execute("read", "{}", ("read",), 1))["cache"]["hit"]
    assert registry.executed_calls == 1


async def test_master_shared_view_deduplicates_cached_observations():
    from opspilot.orchestration.master import Master

    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    for name in ["a", "b"]:
        master.scheduler.spawn(spec(name), task())
    await master.scheduler.wait([])
    raw_count = len(master.scheduler.evidence)
    state = master.working_state()
    assert raw_count == 2
    assert len(state["evidence"]) == 1
    assert state["evidence"][0]["static_snapshot"]
    assert state["evidence"][0]["source"]["run_id"]
    await master.scheduler.close()


async def test_report_phase_keeps_feedback_closure_and_hides_expansion():
    from opspilot.orchestration.master import Master

    budget = Budget(max_tokens=100)
    master = Master(BudgetedModel(MockModel(), budget), MockEnvironment(), None, feedback=True)
    assert "read_observation" in master.available_tools()
    budget.tokens = 75
    assert set(master.available_tools()) == {
        "wait_agents",
        "submit_feedback",
        "close_feedback",
        "cancel_task",
        "terminate_agent",
    }
    assert "read_observation" not in master.working_state()["available_tools"]
