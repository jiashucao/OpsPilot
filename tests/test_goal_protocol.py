"""按目标取证：建议不替代实际观测，权限与参数仍在执行入口校验。"""

import json

import pytest

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec, AgentTask, TaskResponse
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime
from opspilot.orchestration.investigation import EvidenceRequest, validate_request
from tests.test_partial_source_recovery import receipt, source_registry


def test_minimal_goal_does_not_require_predicted_tool_arguments():
    registry = MockEnvironment().registry()
    request = EvidenceRequest(
        missing_evidence="checkout的CPU是否饱和",
        checks=[{"tool": "query_metrics", "target": "CPU", "arguments": {}}],
    )
    validated = validate_request(request, "workload_config", registry)
    assert validated["checks"][0]["arguments"] == {}
    assert registry.executed_calls == 0
    assert validated["execution_policy"] == "goal"


async def test_expert_selects_real_arguments_and_keeps_runtime_validation():
    registry = MockEnvironment().registry()

    class Model:
        step = 0

        async def chat(self, messages, tools=None):
            self.step += 1
            if self.step == 1:
                return response(name="query_metrics", arguments={})
            if self.step == 2:
                assert any('"invalid_arguments"' in m.get("content", "") for m in messages)
                return response(name="query_metrics", arguments={"service": "checkout"})
            return response(receipt())

    result = await AgentRuntime(Model(), registry).run(
        AgentSpec(
            name="w",
            expert_id="workload_config",
            system_prompt="s",
            tools=("query_metrics",),
            output_format="task_json",
        ),
        AgentTask(
            description="核对checkout指标", evidence_request={"missing_evidence": "checkout指标"}
        ),
    )
    assert result.state == "completed"
    assert registry.executed_calls == 1
    assert json.loads(result.answer)["task_completion"] == "completed"


async def test_source_actual_reads_complete_natural_language_plan_and_cached_reread():
    registry = source_registry()
    registry.cache_enabled = True

    class Model:
        step = 0

        async def chat(self, messages, tools=None):
            self.step += 1
            if self.step == 1:
                return response(name="ListCodeFiles", arguments={"app_name": "checkout"})
            if self.step in {2, 3}:
                return response(
                    name="GetSourceCode",
                    arguments={"app_name": "checkout", "file_path": "lib/handler.go"},
                )
            assert self.step == 4
            assert any('"hit": true' in m.get("content", "") for m in messages)
            return response(
                "已完成取证：\n```json\n" + receipt(text="SYNTHETIC_OBSERVED_CODE") + "\n```"
            )

    result = await AgentRuntime(Model(), registry).run(
        AgentSpec(
            name="source",
            expert_id="source_code",
            system_prompt="s",
            tools=registry.names(),
            output_format="task_json",
        ),
        AgentTask(
            description="检查checkout源码机制",
            evidence_request={
                "execution_policy": "goal",
                "missing_evidence": "checkout实际处理语句",
                "checks": [
                    {"tool": "ListCodeFiles", "arguments": {"app_name": "checkout"}},
                    {
                        "tool": "GetSourceCode",
                        "arguments": {
                            "app_name": "checkout",
                            "file_path": "ListCodeFiles 返回的主文件路径",
                        },
                    },
                    {
                        "tool": "GetSourceCode",
                        "arguments": {
                            "app_name": "checkout",
                            "file_path": "ListCodeFiles 返回的初始化文件路径",
                        },
                    },
                ],
            },
        ),
    )
    assert result.state == "completed" and result.steps == 4
    assert json.loads(result.answer)["task_completion"] == "completed"
    assert registry.executed_calls == 2 and registry.cache_hits == 1
    assert not any(
        e.kind in {"receipt_validation_failed", "evidence_task_incomplete"} for e in result.events
    )


async def test_stalled_receipt_repair_stops_with_original_evidence():
    registry = MockEnvironment().registry()

    class Model:
        calls = 0

        async def chat(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                return response(name="query_metrics", arguments={"service": "checkout"})
            return response("invalid JSON")

    model = Model()
    result = await AgentRuntime(model, registry).run(
        AgentSpec(
            name="w",
            expert_id="workload_config",
            system_prompt="s",
            tools=("query_metrics",),
            output_format="task_json",
        ),
        AgentTask(description="查看checkout指标"),
    )
    assert result.state == "failed" and result.error == "receipt_repair_stalled"
    assert model.calls == 4  # 一次查询、原回执、两次错误类型不变的修复。
    assert sum(e.kind == "tool_finished" and e.data["result"].get("ok") for e in result.events) == 1
    assert registry.executed_calls == 1


@pytest.mark.parametrize("wrapper", ["fence", "prose", "escaped_layout", "encoded"])
def test_receipt_wrapper_preserves_quotes_and_content(wrapper):
    value = json.loads(receipt())
    value["evidence"] = ['代码中有 "quoted" 和字面反斜杠\\n，不得改写']
    raw = json.dumps(value, ensure_ascii=False, indent=2)
    if wrapper == "fence":
        raw = "```json\n" + raw + "\n```"
    elif wrapper == "prose":
        raw = "任务已结束：\n" + raw
    elif wrapper == "escaped_layout":
        raw = raw.replace("\n", "\\n")
    else:
        raw = json.dumps(raw)
    assert (
        TaskResponse.from_answer(raw).model_dump()
        == TaskResponse.model_validate(value).model_dump()
    )


def test_ambiguous_objects_and_invented_enum_are_not_normalized():
    with pytest.raises(ValueError):
        TaskResponse.from_answer(receipt() + "\n" + receipt("partial"))
    value = json.loads(receipt())
    value["hypothesis_status"] = "MADE_UP"
    with pytest.raises(ValueError):
        TaskResponse.from_answer("```json\n" + json.dumps(value) + "\n```")


async def test_recorded_failed_case_offline_regression_never_writes_history():
    from pathlib import Path

    from scripts.replay_goal_protocol import replay, replay_source

    path = (
        Path(__file__).resolve().parents[1] / "results/no-feedback-single-20261226-223253.sqlite3"
    )
    if not path.exists():
        pytest.skip("可选历史日志未随源码分发")
    audit = replay(path)
    assert audit["source_unchanged"]
    assert audit["summary"]["old_rejected"] == 81
    assert audit["summary"]["previously_rejected_now_valid"] == 67
    assert audit["summary"]["new_valid_receipts"] == 22
    source = await replay_source(path)
    assert source["state"] == "completed" and source["receipt_completion"] == "completed"
    assert source["successful_source_reads"] == 2 and source["evidence_task_incomplete"] == 0
    assert source["receipt_repair_requests"] == 1
    assert (
        source["source_unchanged"]
        and source["live_model_calls"] == source["live_diagnostic_calls"] == 0
    )


async def test_goal_review_uses_actual_evidence_without_forcing_unmatched_suggestions():
    from opspilot.feedback.review import EvidenceReview, collect_calls, validate_review

    registry = MockEnvironment().registry()

    class Model:
        calls = 0

        async def chat(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                return response(name="query_metrics", arguments={"service": "checkout"})
            return response(receipt())

    request = {
        "execution_policy": "goal",
        "checks": [
            {
                "tool": "query_metrics",
                "arguments": {"service": "different_suggestion"},
                "target": "建议",
            }
        ],
    }
    result = await AgentRuntime(Model(), registry).run(
        AgentSpec(
            name="w",
            expert_id="workload_config",
            system_prompt="s",
            tools=("query_metrics",),
            output_format="task_json",
        ),
        AgentTask(description="调查checkout", evidence_request=request),
    )
    calls = collect_calls(result.run_id, result.events)
    review, disposition = validate_review(
        EvidenceReview(
            citations=[{"evidence_ref": calls[0]["evidence_ref"]}],
            candidate_comparison="使用实际checkout观测",
            gap_status="answered",
        ),
        request=request,
        calls=calls,
        all_calls=calls,
        disposition=None,
        task_state="completed",
        completion="completed",
    )
    assert disposition == "evidence_sufficient"
    assert review["gap_status"] == "answered"


async def test_partial_downgrade_preserves_full_gap_list_and_schema():
    class Model:
        async def chat(self, messages, tools=None):
            value = json.loads(receipt())
            value["gaps"] = [f"未回答{i}" for i in range(50)]
            return response(json.dumps(value))

    result = await AgentRuntime(Model(), MockEnvironment().registry()).run(
        AgentSpec(
            name="w", expert_id="workload_config", system_prompt="s", output_format="task_json"
        ),
        AgentTask(description="尚无实际观测"),
    )
    parsed = TaskResponse.from_answer(result.answer)
    assert parsed.task_completion == "partial" and len(parsed.gaps) == 50
    assert parsed.model_extra["completion_limit"] == "尚无成功工具观测"


async def test_explicit_known_source_path_can_reuse_success_without_listing():
    registry = source_registry()
    registry.cache_enabled = True

    class Model:
        calls = 0

        async def chat(self, messages, tools=None):
            self.calls += 1
            if self.calls <= 2:
                return response(
                    name="GetSourceCode",
                    arguments={"app_name": "checkout", "file_path": "lib/handler.go"},
                )
            return response(receipt(text="SYNTHETIC_OBSERVED_CODE"))

    result = await AgentRuntime(Model(), registry).run(
        AgentSpec(
            name="code",
            expert_id="source_code",
            system_prompt="s",
            tools=registry.names(),
            output_format="task_json",
        ),
        AgentTask(
            description="读取checkout已知文件lib/handler.go",
            evidence_request={
                "checks": [
                    {
                        "tool": "GetSourceCode",
                        "arguments": {"app_name": "checkout", "file_path": "lib/handler.go"},
                    }
                ]
            },
        ),
    )
    assert result.state == "completed" and result.steps == 3
    assert registry.executed_calls == 1 and registry.cache_hits == 1
