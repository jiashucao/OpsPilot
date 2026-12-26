"""专项测试：脚本化 Master 决策验证控制链路，不代表真实模型的语义判断能力。"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from opspilot.environments.mock import MockEnvironment
from opspilot.feedback.controller import FeedbackController, FeedbackStatus
from opspilot.harness.mock_model import MockModel, mock_evidence_review, response
from opspilot.orchestration.service import DiagnosisService, RunConfig


async def completed_worker(state="completed"):
    future = asyncio.create_task(asyncio.sleep(0))
    await future
    return SimpleNamespace(
        spec=SimpleNamespace(name="investigator"),
        future=future,
        hypothesis="CPU 饱和",
        expectation="CPU 超过 90%",
        result={"state": state, "answer": "CPU=12%", "run_id": "observation-1"},
    )


@pytest.mark.parametrize(
    "status,state",
    [
        (FeedbackStatus.SUPPORTED, "completed"),
        (FeedbackStatus.CONTRADICTED, "completed"),
        (FeedbackStatus.INCONCLUSIVE, "completed"),
        (FeedbackStatus.EXECUTION_FAILED, "failed"),
    ],
)
async def test_all_feedback_states_preserve_expected_and_actual(status, state):
    controller = FeedbackController()
    worker = await completed_worker(state)
    item = controller.submit(worker, status, "比较实际与预期", "调整下一步")
    assert item["status"] == status.value
    assert item["hypothesis"] == "CPU 饱和"
    assert item["expectation"] == "CPU 超过 90%"
    assert item["observation"]["answer"] == "CPU=12%"
    assert item["reflection"] and item["replanning"]
    assert controller.history == [item]


@pytest.mark.parametrize(
    "status", [FeedbackStatus.SUPPORTED, FeedbackStatus.CONTRADICTED, FeedbackStatus.INCONCLUSIVE]
)
async def test_execution_failure_cannot_be_treated_as_semantic_evidence(status):
    controller = FeedbackController()
    item = controller.submit(await completed_worker("failed"), status, "反思", "重试")
    assert item["status"] == "EXECUTION_FAILED"
    assert item["requested_status"] == status.value
    assert item["action_state"] == "pending"


async def test_disabled_controller_rejects_feedback():
    controller = FeedbackController(enabled=False)
    with pytest.raises(ValueError, match="disabled"):
        controller.submit(await completed_worker(), FeedbackStatus.SUPPORTED, "反思", "计划")
    assert controller.history == []


class ReplanningModel:
    """预设错误 CPU 假设，再根据真实合成工具结果走连接池重规划路径。"""

    def __init__(self):
        self.actions = [
            (
                "spawn_agent",
                {
                    "name": "investigator",
                    "expert_id": "workload_config",
                    "task": "核查 CPU 指标",
                    "skills": ["diagnostic-evidence"],
                    "hypothesis": "CPU 饱和",
                    "expectation": "CPU 超过 90%",
                },
            ),
            ("wait_agents", {"agent_ids": ["investigator"]}),
            # 有证据但尚无反馈，应该拒绝提前结束。
            ("finish_diagnosis", MockModel.report()),
            (
                "submit_feedback",
                {
                    "agent_id": "investigator",
                    "status": "CONTRADICTED",
                    "reflection": "实际 CPU=12%，反驳 CPU 超过 90% 的预期；连接利用率为 100%",
                    "replanning": "转给日志专家核查数据库连接超时日志",
                },
            ),
            (
                "spawn_agent",
                {
                    "name": "log-investigator",
                    "expert_id": "application_logs",
                    "skills": ["diagnostic-evidence"],
                    "reuse_reason": "资源专家不持有日志权限，需日志专家核对错误链",
                    "task": "核查连接超时日志",
                    "evidence_gap": "缺少连接超时日志，需独立于指标的文本观测",
                    "hypothesis": "连接池耗尽",
                    "expectation": "出现 connection pool exhausted",
                    "evidence_request": {
                        "missing_evidence": "缺少连接超时日志，需独立于指标的文本观测",
                        "candidates": ["CPU饱和", "连接池耗尽"],
                        "expert_id": "application_logs",
                        "checks": [
                            {
                                "tool": "query_logs",
                                "arguments": {"service": "checkout"},
                                "target": "checkout故障窗口错误日志",
                                "outcomes": {
                                    "CPU饱和": "只有延迟但无连接池耗尽日志，不足以确认CPU饱和",
                                    "连接池耗尽": "出现connection pool exhausted",
                                },
                            }
                        ],
                        "if_unavailable": "日志缺失时保留未决，不把缺失作为排除证据",
                    },
                },
            ),
            ("wait_agents", {"agent_ids": ["log-investigator"]}),
            (
                "submit_feedback",
                {
                    "agent_id": "log-investigator",
                    "status": "SUPPORTED",
                    "reflection": "日志出现 connection pool exhausted，与连接满载相互验证",
                    "replanning": "证据已交叉验证，生成报告",
                },
            ),
            ("finish_diagnosis", MockModel.report()),
        ]

    async def chat(self, messages, tools=None):
        await asyncio.sleep(0)
        observations = [message for message in messages if message["role"] == "tool"]
        if any(
            "你是微服务诊断 Master" in m.get("content", "")
            for m in messages
            if m["role"] == "system"
        ):
            if not observations:
                self._master_step = 0
            index = self._master_step
            self._master_step += 1
            if index < len(self.actions):
                name, args = self.actions[index]
                if name == "submit_feedback":
                    args = {**args, "review": mock_evidence_review(messages, args)}
                return response(name=name, arguments=args)
            return response("已反驳 CPU 假设并通过补充观测验证连接池问题")
        if not observations:
            names = {tool["function"]["name"] for tool in tools or []}
            return response(
                name="query_metrics" if "query_metrics" in names else "query_logs",
                arguments={"service": "checkout"},
            )
        # 子 Agent 回复直接包含实际工具结果，不凭空制造观测。
        return response(
            json.dumps(
                {
                    "task_completion": "completed",
                    "hypothesis_status": "INCONCLUSIVE",
                    "summary": "返回实际工具观测供Master比较",
                    "actual_vs_expected": observations[-1]["content"],
                    "evidence": [observations[-1]["content"]],
                    "gaps": [],
                }
            )
        )


async def test_contradiction_reflection_reassignment_and_persisted_feedback(tmp_path):
    db = tmp_path / "feedback.sqlite3"
    service = DiagnosisService(db)
    row = await service.run(ReplanningModel(), MockEnvironment(), RunConfig(mode="feedback"))
    assert row["status"] == "completed"
    assert row["metrics"]["agents_created"] == 2  # 跨专业补查不扩大原专家权限。
    history = row["feedback"]
    assert [item["status"] for item in history] == ["CONTRADICTED", "SUPPORTED"]
    assert history[0]["hypothesis"] == "CPU 饱和"
    assert history[1]["hypothesis"] == "连接池耗尽"
    assert history[0]["observation"]["run_id"] != history[1]["observation"]["run_id"]
    first = json.loads(history[0]["observation"]["task_response"]["evidence"][0])
    second = json.loads(history[1]["observation"]["task_response"]["evidence"][0])
    assert first["data"]["cpu_percent"] == 12
    assert "connection pool exhausted" in second["data"]["entries"]
    events = service.events.session_events(row["id"])
    calls = [e["data"]["name"] for e in events if e["kind"] == "tool_requested"]
    assert calls.count("spawn_agent") == 2 and calls.count("assign_task") == 0
    finishes = [
        e["data"]["result"]
        for e in events
        if e["kind"] == "tool_finished" and e["data"]["name"] == "finish_diagnosis"
    ]
    assert not finishes[0]["ok"] and finishes[1]["data"]["accepted"]
    assert DiagnosisService(db).sessions.get(row["id"])["feedback"] == history


async def test_ablation_does_not_expose_or_record_feedback(tmp_path):
    service = DiagnosisService(tmp_path / "ablation.sqlite3")
    row = await service.run(MockModel(), MockEnvironment(), RunConfig(mode="dynamic"))
    assert row["status"] == "completed" and row["feedback"] == []
    events = service.events.session_events(row["id"])
    assert not any(
        e["kind"] == "tool_requested" and e["data"]["name"] == "submit_feedback" for e in events
    )
    from opspilot.orchestration.master import Master

    master = Master(MockModel(), MockEnvironment(), None, feedback=False)
    assert "submit_feedback" not in master.registry.names()


async def test_feedback_ack_avoids_duplicating_observation():
    from opspilot.orchestration.master import Master

    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    worker = await completed_worker()
    master.scheduler.workers["investigator"] = worker
    result = await master.registry.execute(
        "submit_feedback",
        json.dumps(
            {
                "agent_id": "investigator",
                "status": "CONTRADICTED",
                "reflection": "CPU 只有 12%",
                "replanning": "转查连接池",
                "review": {
                    "citations": [],
                    "checks": [],
                    "candidate_comparison": "尚无可验证的工具引用，继续补证",
                    "gap_status": "needs_followup",
                    "remaining_uncertainties": ["原文缺失"],
                },
            }
        ),
        master.registry.names(),
        1,
    )
    assert result["ok"] and result["data"]["recorded"]
    assert "observation" not in result["data"]
    assert master.feedback.history[0]["observation"]["answer"] == "CPU=12%"


async def test_synthetic_environment_distinguishes_client_pool_and_database():
    registry = MockEnvironment().registry()
    client = await registry.execute("query_metrics", '{"service":"checkout"}', registry.names(), 1)
    database = await registry.execute(
        "query_metrics", '{"service":"database"}', registry.names(), 1
    )
    assert client["data"]["connection_utilization"] == 1.0
    assert database["data"]["connection_utilization"] < 1.0
