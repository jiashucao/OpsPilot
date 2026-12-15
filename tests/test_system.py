import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from opspilot.api.app import create_app
from opspilot.environments.mock import MockEnvironment
from opspilot.evaluation.splits import DatasetSplits
from opspilot.evolution.engine import EvolutionEngine
from opspilot.evolution.replay import validate_candidate
from opspilot.evolution.skills import SkillLoader, SkillStore
from opspilot.feedback.controller import FeedbackStatus
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.mock_model import MockModel, response
from opspilot.orchestration.scheduler import Scheduler
from opspilot.orchestration.service import DiagnosisService, Mode, RunConfig
from tests.evolution_fixtures import missed_pool_source


@pytest.mark.parametrize("mode", list(Mode))
async def test_modes_persist_report_and_trace(tmp_path, mode):
    service = DiagnosisService(tmp_path / "db.sqlite3")
    result = await service.run(MockModel(), MockEnvironment(), RunConfig(mode=mode))
    assert result["status"] == "completed"
    assert result["report"]["component"] == "checkout"
    events = service.events.session_events(result["id"])
    assert events and {e["data"]["session_id"] for e in events} == {result["id"]}
    assert result["metrics"]["model_calls"] > 0
    assert bool(result.get("feedback")) == (mode in {Mode.FEEDBACK, Mode.EVOLVED})
    reopened = DiagnosisService(tmp_path / "db.sqlite3")
    assert reopened.sessions.get(result["id"])["report"] == result["report"]


async def test_budget_failure_and_timeout(tmp_path):
    service = DiagnosisService(tmp_path / "db.sqlite3")
    result = await service.run(MockModel(), MockEnvironment(), RunConfig(max_model_calls=1))
    assert result["status"] == "failed" and result["metrics"]["model_calls"] == 1
    slow = AsyncMock()

    async def block(**kwargs):
        await asyncio.Event().wait()

    slow.chat.side_effect = block
    result = await service.run(slow, MockEnvironment(), RunConfig(timeout=0.02))
    assert result["error"] == "diagnosis_timeout"


async def test_scheduler_concurrency_reuse_cancel():
    active = peak = 0

    async def chat(*args, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.02)
            return response("完成")
        finally:
            active -= 1

    model = AsyncMock()
    model.chat.side_effect = chat
    scheduler = Scheduler(model, MockEnvironment().registry(), None, concurrency=2, max_agents=3)
    for name in ["a", "b", "c"]:
        scheduler.spawn(AgentSpec(name=name, system_prompt="test"), AgentTask(description="task"))
    with pytest.raises(ValueError):
        scheduler.assign("a", AgentTask(description="busy"))
    await scheduler.wait([])
    assert scheduler.peak == peak == 2
    scheduler.assign("a", AgentTask(description="again"))
    await scheduler.cancel("a")
    assert scheduler.workers["a"].future.done()
    await scheduler.terminate("a")
    assert "a" not in scheduler.workers
    await scheduler.close()


async def test_feedback_rejects_before_observation():
    from opspilot.feedback.controller import FeedbackController

    scheduler = Scheduler(MockModel(), MockEnvironment().registry(), None)
    scheduler.spawn(AgentSpec(name="a", system_prompt="test"), AgentTask(description="t"))
    with pytest.raises(ValueError):
        FeedbackController().submit(scheduler.workers["a"], FeedbackStatus.SUPPORTED, "x", "y")
    await scheduler.close()


def markdown(body="Check observations", name="test-evidence"):
    return f"---\nname: {name}\ndescription: Evidence\nkind: diagnostic\n---\n{body}"


def test_skill_gate_and_rollback(tmp_path):
    store = SkillStore(tmp_path / "db.sqlite3")
    first = store.propose(markdown(), {"sessions": ["s"]})
    with pytest.raises(ValueError):
        store.rollback(first)
    assert store.decide(
        first,
        baseline_version=None,
        baseline_scores=[0],
        candidate_scores=[1],
        validation_ids=["v"],
    )
    second = store.propose(markdown("Changed"), {"sessions": ["s"]})
    assert not store.decide(
        second,
        baseline_version=first,
        baseline_scores=[1],
        candidate_scores=[0],
        validation_ids=["v"],
    )
    with pytest.raises(ValueError):
        store.rollback(second)
    store.rollback(first)
    assert store.active()[0]["id"] == first
    assert SkillLoader(tmp_path / "empty", store).load("test-evidence") == markdown()
    assert store.get(first)["markdown"] == markdown()


async def test_evolution_rejects_test_feedback_and_split_overlap(tmp_path):
    with pytest.raises(ValueError):
        DatasetSplits(accumulation=["a"], test=["a"])
    service = DiagnosisService(tmp_path / "db.sqlite3")
    run = await service.run(MockModel(), MockEnvironment(), RunConfig(split="test", case_id="x"))
    with pytest.raises(ValueError):
        await EvolutionEngine(service).propose(MockModel(), [run["id"]])
    accumulation = await missed_pool_source(service)
    candidates = await EvolutionEngine(service).propose(MockModel(), [accumulation["id"]])
    assert candidates and service.skills.active() == []
    record = lambda score: {
        "status": "completed",
        "score": score,
        "model_calls": 10,
        "problem_family": "connection_pool_exhaustion",
    }
    evaluator = AsyncMock(side_effect=[record(0), record(1), record(1), record(0)])
    result = await validate_candidate(
        EvolutionEngine(service),
        candidates[0],
        DatasetSplits(accumulation=["a"], validation=["v", "c"], test=["t"]),
        evaluator,
        confirmation_ids=["c"],
    )
    assert result["accepted"] and evaluator.await_count == 4


def test_api_sessions_events_and_real_disabled(tmp_path):
    with TestClient(create_app(tmp_path / "api.sqlite3")) as client:
        assert client.post("/api/sessions", json={"backend": "real"}).status_code == 403
        assert client.get("/api/sessions/missing").status_code == 404
        run = client.post("/api/sessions", json={}).json()["id"]
        import time

        for _ in range(100):
            row = client.get(f"/api/sessions/{run}").json()
            if row["status"] not in {"queued", "running"}:
                break
            time.sleep(0.01)
        assert row["status"] == "completed"
        events = client.get(f"/api/sessions/{run}/events").json()
        assert events
        with client.stream("GET", f"/api/sessions/{run}/stream") as stream:
            data = "".join(stream.iter_text())
        assert "event: trace" in data and "event: done" in data
        assert client.post("/api/skills/999/rollback").status_code == 422


@pytest.mark.skipif(
    not Path("/Users/jiashucao/code/Cloud-OpsBench").is_dir(), reason="Local benchmark absent"
)
@pytest.mark.parametrize(
    "case_id,namespace,tool_count",
    [
        ("boutique/admission/1", "boutique", 12),
        ("trainticket/startup/1", "train-ticket", 10),
    ],
)
async def test_official_adapter_observation_only(case_id, namespace, tool_count):
    from opspilot.environments.cloudops import CloudOpsEnvironment

    environment = CloudOpsEnvironment(
        "/Users/jiashucao/code/Cloud-OpsBench", case_id, "Service unreachable"
    )
    registry = environment.registry()
    assert len(registry.names()) == tool_count
    result = await registry.execute(
        "GetResources",
        json.dumps({"namespace": namespace, "resource_type": "pods"}),
        registry.names(),
        5,
    )
    assert result["ok"] and result["data"]
    assert "missing_service_account" not in environment.context


def test_dataset_membership_cannot_be_relabelled(tmp_path):
    service = DiagnosisService(tmp_path / "db.sqlite3")
    service.sessions.bind_splits({"test": ["case"]})
    with pytest.raises(ValueError):
        service.sessions.bind_splits({"accumulation": ["case"]})


def test_context_compaction_preserves_tool_pairs():
    from opspilot.harness.context import compact

    initial = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]
    rounds = [
        {"role": "assistant", "content": "x" * 1000},
        {"role": "tool", "tool_call_id": "old", "content": "old"},
        {"role": "assistant", "content": "new"},
        {"role": "tool", "tool_call_id": "new", "content": "new"},
    ]
    result = compact(initial + rounds, 400)
    assert result == initial + rounds[-2:]
    assert compact(initial + rounds, 10) is None


@pytest.mark.skipif(
    not Path("/Users/jiashucao/code/Cloud-OpsBench").is_dir(), reason="Local benchmark absent"
)
def test_official_process_evaluation():
    from opspilot.evaluation.cloudops import CloudOpsEvaluator

    evaluator = CloudOpsEvaluator("/Users/jiashucao/code/Cloud-OpsBench")
    score = evaluator.evaluate("boutique/admission/1", {}, [])
    assert score["joint_accuracy"] == 0
    assert score["process"]["milestone_count"] > 0
    assert score["process"]["total_tool_calls"] == 0


@pytest.mark.skipif(
    not Path("/Users/jiashucao/code/Cloud-OpsBench").is_dir(), reason="Local benchmark absent"
)
def test_expert_trajectory_scores_with_official_evaluator():
    from opspilot.environments.cloudops import official_module
    from opspilot.evaluation.cloudops import CloudOpsEvaluator

    root = Path("/Users/jiashucao/code/Cloud-OpsBench")
    io = official_module(root, "agents.cloudops_agent.evaluation_utils.io")
    steps = io.load_golden_trajectory(root / "golden-trajectory/boutique/admission/1/path1.json")
    events = []
    for index, step in enumerate(steps):
        call_id = str(index)
        events.extend(
            [
                {
                    "run_id": "expert",
                    "kind": "tool_requested",
                    "data": {
                        "call_id": call_id,
                        "name": step.tool_call.tool_name,
                        "arguments": json.dumps(dict(step.tool_call.arguments)),
                    },
                },
                {
                    "run_id": "expert",
                    "kind": "tool_finished",
                    "data": {"call_id": call_id, "result": {"ok": True, "data": step.observation}},
                },
            ]
        )
    result = CloudOpsEvaluator(root).evaluate("boutique/admission/1", {}, events)
    assert result["process"]["milestone_coverage_score"] > 0


async def test_mcp_schema_and_pagination():
    from mcp import types

    from opspilot.harness.mcp import MCPConnection

    registry = MockEnvironment().registry()
    conn = MCPConnection("unused")
    conn.session = AsyncMock()
    conn.session.list_tools.side_effect = [
        types.ListToolsResult(
            tools=[
                types.Tool(
                    name="Inspect",
                    input_schema={
                        "type": "object",
                        "properties": {"name": {"type": "string"}},
                        "required": ["name"],
                        "additionalProperties": False,
                    },
                )
            ],
            next_cursor="next",
        ),
        types.ListToolsResult(tools=[]),
    ]
    conn.session.call_tool.return_value = types.CallToolResult(
        content=[types.TextContent(type="text", text="observed")]
    )
    await conn.register(registry)
    failed = await registry.execute("mcp_Inspect", "{}", registry.names(), 1)
    assert failed["error"] == "invalid_arguments"
    conn.session.call_tool.assert_not_awaited()
    result = await registry.execute("mcp_Inspect", '{"name":"pod"}', registry.names(), 1)
    assert result["data"] == "observed"
    assert conn.session.list_tools.await_count == 2


def test_restart_marks_interrupted_without_overriding_status(tmp_path):
    service = DiagnosisService(tmp_path / "db.sqlite3")
    service.sessions.put(
        "abandoned", "running", {"query": "interrupted", "config": {"mode": "single"}}
    )
    with TestClient(create_app(tmp_path / "db.sqlite3")) as client:
        row = client.get("/api/sessions/abandoned").json()
        assert row["status"] == "interrupted"


async def test_service_cancellation_cleans_workers_and_persists(tmp_path):
    started = asyncio.Event()
    model = AsyncMock()

    async def block(**kwargs):
        started.set()
        await asyncio.Event().wait()

    model.chat.side_effect = block
    service = DiagnosisService(tmp_path / "db.sqlite3")
    task = asyncio.create_task(service.run(model, MockEnvironment()))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = service.sessions.list()[0]
    assert row["status"] == "cancelled"
    assert service.events.session_events(row["id"])[-1]["data"]["state"] == "cancelled"


async def test_tool_budget_stops_further_calls(tmp_path):
    service = DiagnosisService(tmp_path / "db.sqlite3")
    row = await service.run(
        MockModel(), MockEnvironment(), RunConfig(mode="single", max_tool_calls=1)
    )
    assert row["status"] == "failed"
    assert row["metrics"]["tool_calls"] == 1
    assert row["error"] == "tool_budget_exhausted"


@pytest.mark.skipif(
    not Path("/Users/jiashucao/code/Cloud-OpsBench").is_dir(), reason="Local benchmark absent"
)
def test_official_process_count_excludes_control_tools():
    from opspilot.evaluation.cloudops import CloudOpsEvaluator

    events = [
        {
            "agent_name": "master",
            "run_id": "master",
            "kind": "tool_requested",
            "data": {"call_id": "c", "name": "spawn_agent", "arguments": "{}"},
        },
        {
            "agent_name": "master",
            "run_id": "master",
            "kind": "tool_finished",
            "data": {"call_id": "c", "result": {"ok": True, "data": {}}},
        },
    ]
    score = CloudOpsEvaluator("/Users/jiashucao/code/Cloud-OpsBench").evaluate(
        "boutique/admission/8", {}, events
    )
    assert score["process"]["total_tool_calls"] == 0


def test_report_schema_uses_whole_environment_vocabulary_not_case_answer():
    from types import SimpleNamespace

    from opspilot.orchestration.master import report_schema

    environment = SimpleNamespace(fault_types=("cpu_overload", "disk_full", "unknown"))
    model = report_schema(environment)
    values = {
        "component": "app/service",
        "summary": "Observed",
        "evidence": ["metrics"],
        "fault_type": "invented_explanation_suffix",
    }
    with pytest.raises(ValueError):
        model.model_validate(values)
    values["fault_type"] = "unknown"
    assert model.model_validate(values).fault_type == "unknown"
    schema = model.model_json_schema()
    assert schema["properties"]["fault_type"]["enum"] == list(environment.fault_types)
