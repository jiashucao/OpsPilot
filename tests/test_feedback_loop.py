"""验证预期偏差确实影响调度与报告；Mock路径不证明真实模型准确率提升。"""

import json

import pytest

from opspilot.environments.mock import MockEnvironment
from opspilot.feedback.controller import FeedbackController, FeedbackStatus
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.master import Master
from opspilot.orchestration.service import DiagnosisService, RunConfig
from tests.test_feedback import ReplanningModel, completed_worker


async def test_snapshot_isolated_and_stale_run_and_duplicate_review_rejected():
    controller = FeedbackController()
    worker = await completed_worker()
    item = controller.submit(worker, FeedbackStatus.CONTRADICTED, "12!=90", "查日志")
    worker.result["answer"] = "mutated"
    assert item["observation"]["answer"] == "CPU=12%"
    with pytest.raises(ValueError, match="already reviewed"):
        controller.submit(worker, FeedbackStatus.SUPPORTED, "x", "y")
    with pytest.raises(ValueError, match="does not match"):
        FeedbackController().submit(worker, FeedbackStatus.SUPPORTED, "x", "y", run_id="other")


@pytest.mark.parametrize("status", [FeedbackStatus.CONTRADICTED, FeedbackStatus.INCONCLUSIVE])
async def test_gap_blocks_report_until_explicit_closure(status):
    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    worker = await completed_worker()
    master.scheduler.workers["investigator"] = worker
    master.scheduler.evidence.append({"observed": True})
    item = master.feedback.submit(worker, status, "预期CPU>90，实际12", "日志工具不可用")
    rejected = await master.registry.execute(
        "finish_diagnosis", json.dumps(MockModel.report()), master.registry.names(), 1
    )
    assert not rejected["ok"] and master.report is None
    master.feedback.close(
        item["feedback_id"], "unverifiable", "只观测了CPU，日志工具不可用；报告标注未查明"
    )
    accepted = await master.registry.execute(
        "finish_diagnosis", json.dumps(MockModel.report()), master.registry.names(), 1
    )
    assert accepted["ok"]
    assert item["closure_reason"].startswith("只观测")


async def test_followup_execution_alone_cannot_close_feedback_and_cannot_overwrite_expectation(
    tmp_path,
):
    model = ReplanningModel()
    # 补查已完成但尚未复核，再次尝试直接报告应该被拒绝。
    model.actions.insert(6, ("finish_diagnosis", MockModel.report()))
    service = DiagnosisService(tmp_path / "linked.sqlite3")
    row = await service.run(model, MockEnvironment(), RunConfig(mode="feedback"))
    assert row["status"] == "completed"
    first, second = row["feedback"]
    assert first["followup_attempt_id"] == second["attempt_id"]
    assert first["next_feedback_id"] == second["feedback_id"]
    assert first["disposition"] == "followup_reviewed"
    attempts = row["task_attempts"]
    assert len(attempts) == 2
    assert attempts[0]["hypothesis"] == "CPU 饱和"
    assert attempts[0]["expectation"] == "CPU 超过 90%"
    assert attempts[1]["hypothesis"] == "连接池耗尽"
    finishes = [
        e["data"]["result"]["ok"]
        for e in service.events.session_events(row["id"])
        if e["kind"] == "tool_finished" and e["data"]["name"] == "finish_diagnosis"
    ]
    assert finishes == [False, False, True]


async def test_supported_observation_does_not_force_another_task(tmp_path):
    row = await DiagnosisService(tmp_path / "sufficient.sqlite3").run(
        MockModel(), MockEnvironment(), RunConfig(mode="feedback")
    )
    assert row["status"] == "completed"
    assert len(row["task_attempts"]) == 2
    assert all(f["disposition"] == "evidence_sufficient" for f in row["feedback"])
    assert all(f["followup_attempt_id"] is None for f in row["feedback"])


async def test_dispatch_rejection_does_not_mark_feedback_as_executed():
    from opspilot.harness.agent import AgentSpec, AgentTask

    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    master.scheduler.spawn(
        AgentSpec(name="investigator", system_prompt="x", tools=("query_metrics",)),
        AgentTask(description="x"),
        "CPU饱和",
        "CPU>90",
    )
    await master.scheduler.wait([])
    item = master.feedback.submit(
        master.scheduler.workers["investigator"], FeedbackStatus.INCONCLUSIVE, "仅有指标", "补查"
    )
    result = await master.registry.execute(
        "assign_task",
        json.dumps(
            {
                "agent_id": "investigator",
                "feedback_id": item["feedback_id"],
                "task": "补查",
                "hypothesis": "另一个假设",
                "expectation": "新观测",
            }
        ),
        master.registry.names(),
        1,
    )
    assert not result["ok"]  # 后续轮次缺少evidence_gap，调度拒绝。
    assert item["action_state"] == "pending" and item["followup_attempt_id"] is None
    await master.scheduler.close()


async def test_timeout_preserves_feedback_and_attempts_already_executed(tmp_path):
    import asyncio

    supplement_started = asyncio.Event()

    class SlowSupplement(ReplanningModel):
        async def chat(self, messages, tools=None):
            names = {t["function"]["name"] for t in tools or []}
            if "query_logs" in names and "连接池耗尽" in messages[-1]["content"]:
                supplement_started.set()
                await asyncio.Event().wait()
            return await super().chat(messages, tools)

    row = await DiagnosisService(tmp_path / "timeout.sqlite3").run(
        # 留出初始化/落盘时间，明确验证补查进行中超时，而不是随机在派发前超时。
        SlowSupplement(),
        MockEnvironment(),
        RunConfig(mode="feedback", timeout=0.5),
    )
    assert supplement_started.is_set()
    assert row["status"] == "failed" and row["error"] == "diagnosis_timeout"
    assert row["metrics"]["agents_created"] == 2
    assert row["feedback"][0]["status"] == "CONTRADICTED"
    assert row["feedback"][0]["action_state"] == "awaiting_review"
    assert len(row["task_attempts"]) == 2
    assert row["task_attempts"][0]["observation"]["state"] == "completed"


async def test_observation_search_survives_compaction_and_repeat_returns_reference():
    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    master.scheduler.observations["r1"] = {
        "evidence": [{"name": "query_metrics", "result": {"data": "CPU=12\nconnections=20"}}]
    }
    args = json.dumps({"run_id": "r1", "query": "CPU"})
    first = await master.registry.execute("read_observation", args, master.registry.names(), 1)
    assert first["ok"]
    state = master.working_state()
    assert state["observation_reads"][0]["query"] == "CPU"
    assert "excerpt" not in state["observation_reads"][0]
    again = await master.registry.execute("read_observation", args, master.registry.names(), 2)
    assert again["ok"] and again["data"]["read_cache_hit"]
    assert again["data"]["excerpt"] == "" and again["data"]["already_delivered"]
    different = await master.registry.execute(
        "read_observation",
        json.dumps({"run_id": "r1", "query": "connections"}),
        master.registry.names(),
        3,
    )
    assert different["ok"]


async def test_collected_round_hides_wait_and_convergence_requires_review_or_closure():
    from opspilot.harness.agent import AgentSpec, AgentTask

    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    master.scheduler.spawn(
        AgentSpec(name="probe", system_prompt="x", tools=("query_metrics",)),
        AgentTask(description="核查指标"),
        "CPU饱和",
        "CPU>90",
    )
    assert "wait_agents" in master.available_tools()
    await master.scheduler.wait([])
    assert "wait_agents" not in master.available_tools()
    master.scheduler.policy = master.scheduler.policy.model_copy(
        update={"max_replanning_rounds": 2}
    )
    master.scheduler.round_index = 2
    names = set(master.available_tools())
    assert names == {"submit_feedback"}
    assert not ({"wait_agents", "read_observation", "spawn_agent", "assign_task"} & names)
    await master.scheduler.close()


async def test_phase_gate_requires_review_then_action_then_report(tmp_path):
    service = DiagnosisService(tmp_path / "phases.sqlite3")
    row = await service.run(ReplanningModel(), MockEnvironment(), RunConfig(mode="feedback"))
    assert row["status"] == "completed"
    requests = [
        e["data"]
        for e in service.events.session_events(row["id"])
        if e["agent_name"] == "master" and e["kind"] == "llm_requested"
    ]
    tool_sets = [set(r["available_tools"]) for r in requests]
    assert {"submit_feedback", "read_observation"} in tool_sets
    assert {"spawn_agent", "assign_task", "close_feedback", "inspect_diagnostic_tools"} in tool_sets
    assert tool_sets[-1] == {"finish_diagnosis"}
    for request in requests:
        state = next(
            (
                m["content"]
                for m in reversed(request["messages"])
                if "review_required" in (m.get("content") or "")
            ),
            "",
        )
        assert state  # 阶段与待复核任务在结构状态中，归档对话后仍可见。


async def test_failed_supplement_can_be_reviewed_and_reported_without_opaque_error_loop(tmp_path):
    class FailedSupplement(ReplanningModel):
        async def chat(self, messages, tools=None):
            names = {t["function"]["name"] for t in tools or []}
            if "query_logs" in names and "连接池耗尽" in messages[-1]["content"]:
                raise ValueError("synthetic provider failure; never include raw error in receipt")
            return await super().chat(messages, tools)

    model = FailedSupplement()
    model.actions[6][1].update(
        status="INCONCLUSIVE",
        disposition="execution_blocked",
        reflection="补查调用失败，日志假设未验证",
        replanning="执行受阻，报告保留日志验证缺口",
    )
    service = DiagnosisService(tmp_path / "execution-failure.sqlite3")
    row = await service.run(model, MockEnvironment(), RunConfig(mode="feedback"))
    assert row["status"] == "completed"
    assert [f["status"] for f in row["feedback"]] == ["CONTRADICTED", "EXECUTION_FAILED"]
    assert row["feedback"][-1]["requested_status"] == "INCONCLUSIVE"
    assert row["feedback"][-1]["disposition"] == "execution_blocked"
    assert row["feedback"][0]["disposition"] == "followup_reviewed"
