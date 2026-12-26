"""补查要求可追溯的证据问题；只用合成工具/Mock，不代表模型调度效果。"""

import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from opspilot.environments.mock import MockEnvironment
from opspilot.feedback.controller import FeedbackStatus
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.context import prepare_context
from opspilot.harness.mock_model import MockModel
from opspilot.harness.runtime import AgentRuntime
from opspilot.orchestration.experts import EXPERTS
from opspilot.orchestration.investigation import EvidenceRequest, validate_request
from opspilot.orchestration.master import Master
from opspilot.orchestration.service import DiagnosisService, RunConfig
from tests.test_feedback import ReplanningModel


def plan(expert="workload_config", tool="query_metrics", arguments=None):
    return {
        "missing_evidence": "尚未区分应用连接池耗尽与数据库资源饱和",
        "candidates": ["应用连接池耗尽", "数据库资源饱和"],
        "expert_id": expert,
        "checks": [
            {
                "tool": tool,
                "arguments": arguments if arguments is not None else {"service": "database"},
                "target": "database当前快照",
                "outcomes": {
                    "应用连接池耗尽": "数据库资源正常时仍需应用连接池观测",
                    "数据库资源饱和": "数据库自身CPU或连接占用达到上限",
                },
            }
        ],
        "if_unavailable": "保留两个候选，标记无匹配时间窗的可用观测",
    }


async def execute(master, name, args):
    return await master.registry.execute(name, json.dumps(args), master.registry.names(), 1)


async def ready_master():
    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    result = await execute(
        master,
        "spawn_agent",
        {"name": "metrics", "expert_id": "workload_config", "task": "检查checkout指标"},
    )
    assert result["ok"]
    await execute(master, "wait_agents", {})
    master.feedback.submit(
        master.scheduler.workers["metrics"],
        FeedbackStatus.INCONCLUSIVE,
        "仅有应用侧快照",
        "需要数据库观测",
    )
    return master


async def test_followup_without_tool_script_uses_evidence_goal():
    master = await ready_master()
    try:
        before = master.scheduler.round_index, len(master.scheduler.attempts)
        result = await execute(
            master,
            "assign_task",
            {"agent_id": "metrics", "task": "再看一下", "evidence_gap": "再查指标"},
        )
        assert result["ok"]
        assert len(master.scheduler.attempts) == before[1] + 1
        assert master.feedback.history[0]["action_state"] == "awaiting_review"
        assert master.scheduler.workers["metrics"].task.evidence_request["checks"] == []
    finally:
        await master.scheduler.close()


@pytest.mark.parametrize(
    "inquiry,code",
    [
        (plan("application_logs", "query_logs"), "evidence_expert_mismatch"),
        (plan(tool="query_logs"), "evidence_tool_unavailable"),
        (plan(tool="invented_rtt_tool"), "evidence_tool_unavailable"),
    ],
)
async def test_invalid_plan_does_not_schedule_or_change_feedback(inquiry, code):
    master = await ready_master()
    try:
        result = await execute(
            master,
            "assign_task",
            {"agent_id": "metrics", "task": "核对database", "evidence_request": inquiry},
        )
        assert result["error"] == code
        assert len(master.scheduler.attempts) == 1 and master.scheduler.round_index == 0
        assert master.feedback.history[0]["action_state"] == "pending"
    finally:
        await master.scheduler.close()


async def test_valid_reuse_is_linked_and_does_not_auto_close_feedback():
    master = await ready_master()
    try:
        parent = deepcopy(master.feedback.history[0])
        result = await execute(
            master,
            "assign_task",
            {"agent_id": "metrics", "task": "核对database", "evidence_request": plan()},
        )
        assert result["ok"] and master.scheduler.created == 1
        worker = master.scheduler.workers["metrics"]
        saved = master.scheduler.attempts[worker.attempt_id]
        assert saved["task"]["evidence_request"] == {**plan(), "execution_policy": "goal"}
        assert saved["source_feedback_id"] == parent["feedback_id"]
        assert saved["source_run_id"] == parent["observation"]["run_id"]
        await execute(master, "wait_agents", {})
        assert master.feedback.history[0]["action_state"] == "awaiting_review"
        assert master.working_state()["evidence_requests"][0]["request"] == {
            **plan(),
            "execution_policy": "goal",
        }
        master.feedback.submit(
            worker,
            FeedbackStatus.INCONCLUSIVE,
            "已有数据库快照，尚需原时间窗",
            "工具无法取得原时间窗",
            disposition="unverifiable",
        )
        assert master.feedback.history[0]["action_state"] == "closed"
        assert master.feedback.history[-1]["evidence_request"] == {
            **plan(),
            "execution_policy": "goal",
        }
    finally:
        await master.scheduler.close()


async def test_schema_lookup_is_read_only_and_unavailable_can_close_without_dispatch():
    master = await ready_master()
    try:
        count = master.scheduler.registry.executed_calls
        assert "inspect_diagnostic_tools" in master.available_tools()
        result = await execute(master, "inspect_diagnostic_tools", {"names": ["query_metrics"]})
        assert result["ok"] and result["data"]["schemas"][0]["function"]["name"] == "query_metrics"
        assert master.scheduler.registry.executed_calls == count
        assert len(master.scheduler.attempts) == 1
        assert not (
            await execute(master, "inspect_diagnostic_tools", {"names": ["not_registered"]})
        )["ok"]
        parent = master.feedback.history[0]
        closed = await execute(
            master,
            "close_feedback",
            {
                "feedback_id": parent["feedback_id"],
                "disposition": "unverifiable",
                "reason": "无故障窗口指标接口，现有快照无法区分",
            },
        )
        assert closed["ok"] and not master.feedback.unresolved()
        assert master.scheduler.registry.executed_calls == count
    finally:
        await master.scheduler.close()


@pytest.mark.parametrize(
    "updates",
    [
        {"candidates": ["同一候选", "同一候选"]},
        {"if_unavailable": ""},
    ],
)
def test_vague_or_incomplete_structure_is_invalid(updates):
    with pytest.raises(ValidationError):
        EvidenceRequest.model_validate({**plan(), **updates})


def test_outcomes_cover_each_candidate_and_permission_checks_never_execute():
    original = plan()
    original["checks"][0]["outcomes"] = {"别的候选": "假设结果", "数据库资源饱和": "饱和"}
    assert (
        EvidenceRequest.model_validate(original).checks[0].outcomes
        == original["checks"][0]["outcomes"]
    )
    registry = MockEnvironment().registry()
    assert validate_request(
        EvidenceRequest.model_validate(plan()), "workload_config", registry
    ) == {**plan(), "execution_policy": "goal"}
    assert registry.executed_calls == 0
    assert len(EXPERTS) == 5


async def test_dynamic_without_feedback_still_requires_followup_evidence():
    master = Master(MockModel(), MockEnvironment(), None, feedback=False)
    try:
        await execute(
            master,
            "spawn_agent",
            {"name": "metrics", "expert_id": "workload_config", "task": "初步核查"},
        )
        await execute(master, "wait_agents", {})
        result = await execute(
            master, "assign_task", {"agent_id": "metrics", "task": "再查", "evidence_gap": "more"}
        )
        assert result["ok"]
        assert (
            master.scheduler.workers["metrics"].task.evidence_request["missing_evidence"] == "more"
        )
        assert not master.feedback.history
    finally:
        await master.scheduler.close()


async def test_model_sees_complete_active_plan_and_keeps_own_tool_rounds():
    request = plan()
    seen = []

    class Model(MockModel):
        async def chat(self, messages, tools=None):
            seen.append(deepcopy(messages))
            return await super().chat(messages, tools)

    registry = MockEnvironment().registry()
    result = await AgentRuntime(Model(), registry).run(
        AgentSpec(
            name="worker",
            system_prompt='只读取证，输出"task_completion"结构化回执',
            tools=("query_metrics",),
            output_format="task_json",
            max_context_chars=4000,
        ),
        AgentTask(description="核查数据库", context="冗余背景" * 3000, evidence_request=request),
    )
    assert result.state == "completed" and registry.executed_calls == 1
    for messages in seen:
        message = next(m for m in messages if m.get("content", "").startswith("当前证据任务"))
        assert json.loads(message["content"].split("\n", 1)[1]) == request
        assert message["role"] == "user"
    assert any(m["role"] == "tool" for m in seen[-1])
    ledger = [{"request": request, "attempt_id": "current"}]
    context, _ = prepare_context(
        [{"role": "system", "content": "rules"}],
        800,
        state={"evidence_requests": ledger, "background": "x" * 10000},
    )
    state = json.loads(
        next(m["content"] for m in context if m["content"].startswith("当前诊断工作状态")).split(
            "\n", 1
        )[1]
    )
    assert state["evidence_requests"] == ledger


async def test_mock_service_persists_dispatch_request_parent_and_feedback(tmp_path):
    service = DiagnosisService(tmp_path / "routing.sqlite3")
    run = await service.run(ReplanningModel(), MockEnvironment(), RunConfig(mode="feedback"))
    assert run["status"] == "completed"
    saved = [a for a in run["task_attempts"] if a["task"].get("evidence_request")]
    assert len(saved) == 1 and saved[0]["expert_id"] == "application_logs"
    assert saved[0]["source_feedback_id"] == run["feedback"][0]["feedback_id"]
    events = service.events.session_events(run["id"])
    dispatch = next(e for e in events if e["kind"] == "evidence_request_dispatched")
    assert dispatch["data"]["attempt_id"] == saved[0]["attempt_id"]
    assert dispatch["data"]["evidence_request"] == saved[0]["task"]["evidence_request"]
    assert run["feedback"][-1]["evidence_request"] == saved[0]["task"]["evidence_request"]
    assert all("reference" not in e["data"] for e in events if e["kind"] == "llm_requested")
