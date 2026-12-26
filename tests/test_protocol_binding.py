"""源码依赖绑定与保守复核入账；只用本地合成返回。"""

from copy import deepcopy

import pytest

from opspilot.feedback.review import EvidenceReview, check_coverage, collect_calls
from opspilot.harness.agent import AgentSpec
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.source_reads import SourceReads
from tests.test_evidence_review import calls, review, validate
from tests.test_partial_source_recovery import receipt, source_registry, source_task


@pytest.mark.parametrize("prefix", ["", "mcp_"])
def test_deferred_source_binding_is_one_to_one_and_preserves_scope(prefix):
    reader = SourceReads(True, (prefix + "GetSourceCode",))
    checks = [
        {
            "tool": prefix + "GetSourceCode",
            "arguments": {
                "app_name": "checkout",
                "file_path": "<ListCodeFiles 返回的真实路径>",
            },
        }
        for _ in range(2)
    ]
    args = {"app_name": "checkout", "file_path": "main.go"}
    assert not reader.matching_deferred_check(checks, set(), prefix + "GetSourceCode", args)
    reader.observe(
        prefix + "ListCodeFiles",
        {"app_name": "checkout"},
        {
            "ok": True,
            "data": {"service": "checkout", "files": ["main.go", "lib.go"]},
        },
        "r:1:list",
    )
    assert reader.matching_deferred_check(checks, set(), prefix + "GetSourceCode", args) == {0}
    assert not reader.matching_deferred_check(
        checks,
        set(),
        prefix + "GetSourceCode",
        {
            **args,
            "app_name": "other",
        },
    )
    explicit = deepcopy(checks)
    explicit[0]["arguments"]["file_path"] = "fixed.go"
    assert (
        reader.matching_deferred_check(explicit[:1], set(), prefix + "GetSourceCode", args) == set()
    )
    limited = deepcopy(checks[:1])
    limited[0]["arguments"]["offset"] = 15000
    assert not reader.matching_deferred_check(limited, set(), prefix + "GetSourceCode", args)
    reader.observe(prefix + "GetSourceCode", args, {"ok": True, "data": "code"}, "r:2:read")
    assert not reader.matching_deferred_check(checks, {0}, prefix + "GetSourceCode", args)
    assert reader.matching_deferred_check(
        checks,
        {0},
        prefix + "GetSourceCode",
        {
            **args,
            "file_path": "lib.go",
        },
    ) == {1}


async def test_actual_source_read_completes_placeholder_plan_and_audit_agrees():
    registry = source_registry()
    task = source_task()
    task.evidence_request["checks"].append(
        {
            "tool": "GetSourceCode",
            "arguments": {
                "app_name": "checkout",
                "file_path": "<ListCodeFiles 返回的实际路径>",
            },
            "target": "实际语句",
        }
    )

    class Model:
        step = 0

        async def chat(self, messages, tools=None):
            self.step += 1
            if self.step == 1:
                return response(name="ListCodeFiles", arguments={"app_name": "checkout"})
            if self.step == 2:
                return response(
                    name="GetSourceCode",
                    arguments={
                        "app_name": "checkout",
                        "file_path": "lib/handler.go",
                    },
                )
            assert tools  # 目标内工具仍可用，不强制执行建议。
            assert self.step == 3  # 不允许额外修复/重读一轮。
            return response(receipt(text="SYNTHETIC_OBSERVED_CODE"))

    result = await AgentRuntime(Model(), registry).run(
        AgentSpec(
            name="source",
            expert_id="source_code",
            system_prompt="s",
            tools=registry.names(),
            output_format="task_json",
        ),
        task,
    )
    assert result.state == "completed" and result.steps == 3
    assert not any(e.kind == "evidence_task_incomplete" for e in result.events)
    binding = next(e for e in result.events if e.kind == "source_read_authorized")
    assert binding.data["bound_check_indices"] == [1]
    records = collect_calls(result.run_id, result.events)
    coverage = check_coverage(task.evidence_request, records)
    assert [len(coverage[i]) for i in range(2)] == [1, 1]
    value = EvidenceReview(candidate_comparison="合成比较", gap_status="answered")
    accepted, disposition = validate(value, records, inquiry=task.evidence_request)
    assert disposition == "evidence_sufficient"
    assert [c["status"] for c in accepted["checks"]] == ["answered", "answered"]


def test_foreign_reference_is_excluded_and_cannot_close_gap():
    records = calls()
    value = review(records).model_dump()
    value["citations"][0]["evidence_ref"] = "foreign-session"
    accepted, disposition = validate(EvidenceReview.model_validate(value), records)
    assert disposition == "followup"
    assert all(c["evidence_ref"] != "foreign-session" for c in accepted["citations"])
    assert "unknown_evidence_reference_ignored" in accepted["warnings"]
    assert accepted["remaining_uncertainties"]


def test_check_references_need_no_duplicate_citation_structure():
    records = calls()
    value = review(records).model_dump()
    value["citations"] = []
    accepted, disposition = validate(EvidenceReview.model_validate(value), records)
    assert disposition == "evidence_sufficient"
    assert accepted["citations"][0]["quote_origin"] == "source_attached"


def test_missing_check_status_is_conservative_without_schema_retry():
    records = calls()
    value = review(records).model_dump()
    value["checks"][0].pop("status")
    original = deepcopy(value)
    accepted, disposition = validate(EvidenceReview.model_validate(value), records)
    assert disposition == "followup" and accepted["checks"][0]["status"] == "inconclusive"
    assert value == original
    assert accepted["remaining_uncertainties"]


async def test_normalized_feedback_advances_master_once_and_preserves_report_limits():
    from tests.test_evidence_routing import execute, plan, ready_master

    master = await ready_master()
    try:
        assert (
            await execute(
                master,
                "assign_task",
                {
                    "agent_id": "metrics",
                    "task": "核对database",
                    "evidence_request": plan(),
                },
            )
        )["ok"]
        await execute(master, "wait_agents", {})
        worker = master.scheduler.workers["metrics"]
        records = master.scheduler.observations[worker.result["run_id"]]["tool_calls"]
        value = review(records).model_dump()
        value["checks"][0].pop("status")
        value["citations"] = []
        before = len(master.feedback.history)
        result = await execute(
            master,
            "submit_feedback",
            {
                "agent_id": "metrics",
                "status": "SUPPORTED",
                "reflection": "合成比较",
                "replanning": "保留未决证据",
                "review": value,
            },
        )
        assert result["ok"]
        assert len(master.feedback.history) == before + 1
        assert result["data"]["gap_status"] == "needs_followup"
        assert result["data"]["remaining_uncertainties"]
        item = master.feedback.history[-1]
        assert item["action_state"] == "pending"
        assert item["evidence_review"]["citations"]
        closed = await execute(
            master,
            "close_feedback",
            {
                "feedback_id": item["feedback_id"],
                "disposition": "unverifiable",
                "reason": "当前合成窗口无法提供新的判别证据",
            },
        )
        assert closed["ok"]
        assert master.working_state()["evidence_limits"]
        assert item["action_state"] == "closed"
    finally:
        await master.scheduler.close()


def test_answered_check_gets_its_actual_reference_without_model_resubmission():
    planned = calls()
    unrelated = calls(run="other", arguments='{"service":"database"}')
    value = review(unrelated).model_dump()
    accepted, disposition = validate(
        EvidenceReview.model_validate(value),
        planned,
        all_records=planned + unrelated,
    )
    assert disposition == "evidence_sufficient"
    assert accepted["checks"][0]["evidence_refs"] == [planned[0]["evidence_ref"]]
    assert "check_execution_references_attached" in accepted["warnings"]
