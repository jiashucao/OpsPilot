"""执行/引文可机械核对，语义因果不伪装成程序证明。只用Mock和合成事件。"""

import asyncio
import json
from copy import deepcopy

import pytest

from opspilot.cli_display import run_summary
from opspilot.environments.mock import MockEnvironment
from opspilot.feedback.review import (
    EvidenceReview,
    collect_calls,
    execution_audit,
    report_limits,
    review_decisions,
    validate_review,
)
from opspilot.harness.agent import AgentEvent, AgentTask
from opspilot.harness.context import prepare_context
from opspilot.harness.mock_model import MockModel
from opspilot.harness.tools import ToolRejected
from opspilot.orchestration.experts import EXPERT_BY_ID
from opspilot.orchestration.scheduler import Scheduler
from tests.test_evidence_routing import execute, plan, ready_master


def calls(*, run="run", result=None, arguments='{"service":"checkout"}', tool="query_metrics"):
    return collect_calls(
        run,
        [
            AgentEvent(
                run,
                "worker",
                "tool_requested",
                1,
                {"name": tool, "call_id": "call", "arguments": arguments},
            ),
            AgentEvent(
                run,
                "worker",
                "tool_finished",
                1,
                {
                    "name": tool,
                    "call_id": "call",
                    "result": result or {"ok": True, "data": {"cpu_percent": 12}},
                },
            ),
        ],
    )


def request():
    return {"checks": [{"tool": "query_metrics", "arguments": {"service": "checkout"}}]}


def review(records, *, status="answered", gap="answered", quote='"cpu_percent": 12'):
    ref = records[0]["evidence_ref"]
    return EvidenceReview.model_validate(
        {
            "citations": [
                {
                    "evidence_ref": ref,
                    "quote": quote,
                    "claim": "本次快照cpu_percent为12，不代表所有时刻",
                    "kind": "observation",
                }
            ],
            "checks": [
                {
                    "check_index": 0,
                    "status": status,
                    "evidence_refs": [ref],
                    "reason": "按记录的查询及原文核对",
                }
            ],
            "candidate_comparison": "本快照不支持CPU达到90%的候选；不能因此排除其它未观测时刻",
            "gap_status": gap,
            "remaining_uncertainties": ["未覆盖其它时间窗"],
        }
    )


def validate(
    value, records, *, inquiry=None, disposition=None, completion="completed", all_records=None
):
    return validate_review(
        value,
        request=inquiry or request(),
        calls=records,
        all_calls=all_records or records,
        disposition=disposition,
        task_state="completed",
        completion=completion,
    )


def test_valid_quote_execution_and_uncertainty_survive_review():
    records = calls()
    value, disposition = validate(review(records), records)
    assert disposition == "evidence_sufficient" and value["remaining_uncertainties"]
    assert execution_audit(request(), records)["checks"][0]["matched_refs"] == [
        records[0]["evidence_ref"]
    ]


@pytest.mark.parametrize(
    "change,code",
    [
        ({"quote": '"cpu_percent": 99'}, "evidence_quote_not_found"),
    ],
)
def test_fabricated_quote_or_foreign_reference_is_rejected(change, code):
    records = calls()
    value = review(records).model_dump()
    value["citations"][0].update(change)
    with pytest.raises(ToolRejected, match=code):
        validate(EvidenceReview.model_validate(value), records)


def test_same_tool_with_wrong_target_cannot_count_as_planned_execution():
    records = calls(arguments='{"service":"database"}')
    value, disposition = validate(review(records), records)
    assert disposition == "followup"
    assert value["checks"][0]["status"] == "not_performed"
    assert value["remaining_uncertainties"]
    assert "check_not_supported_by_execution" in value["warnings"]


@pytest.mark.parametrize(
    "result,quality,quote",
    [
        ({"ok": False, "error": "tool_timeout"}, "failed", "tool_timeout"),
        (
            {"ok": True, "data": "Error: YAML snapshot not recorded"},
            "unavailable",
            "snapshot not recorded",
        ),
        ({"ok": True, "data": "Connection Failed"}, "ambiguous", "Connection Failed"),
        (
            {"ok": True, "data": "Error: Unknown resource type 'metrics'"},
            "unsupported",
            "Unknown resource type",
        ),
    ],
)
def test_tool_errors_missing_snapshot_and_ambiguous_failure_cannot_answer_check(
    result, quality, quote
):
    records = calls(result=result)
    assert records[0]["quality"] == quality
    value, disposition = validate(review(records, quote=quote), records)
    assert disposition == "followup" and value["checks"][0]["status"] != "answered"
    assert value["remaining_uncertainties"]
    value, disposition = validate(
        review(records, status="unavailable", gap="unverifiable", quote=quote), records
    )
    assert disposition == "unverifiable" and value["remaining_uncertainties"]


def test_unexecuted_and_partial_checks_cannot_be_called_sufficient():
    records = calls()
    value = review(records).model_dump()
    value["checks"][0]["check_index"] = 1
    accepted, disposition = validate(EvidenceReview.model_validate(value), records)
    assert disposition == "followup" and "review_check_index_ignored" in accepted["warnings"]
    accepted, disposition = validate(review(records), records, completion="partial")
    assert disposition == "followup" and accepted["remaining_uncertainties"]
    accepted, disposition = validate(review(records), records, disposition="followup")
    assert disposition == "followup" and accepted["remaining_uncertainties"]
    assert "review_disposition_normalized" in accepted["warnings"]
    accepted, disposition = validate(
        review(records, status="not_performed", gap="unverifiable"), records
    )
    assert disposition == "unverifiable" and accepted["checks"][0]["status"] == "inconclusive"


def test_alternative_evidence_requires_explicit_explanation_and_real_citation():
    records = calls(arguments='{"service":"database"}')
    value = review(records, status="answered_alternative")
    accepted, disposition = validate(value, records)
    assert (
        disposition == "evidence_sufficient"
        and accepted["checks"][0]["status"] == "answered_alternative"
    )


def test_cached_replies_count_same_source_once_and_capability_limits_are_exposed():
    result = {
        "ok": True,
        "data": "Connection Succeeded",
        "cache": {"hit": True, "observation_id": "same", "new_observation": False},
    }
    first = calls(result=result, tool="CheckServiceConnectivity")
    second = calls(run="other", result=result, tool="CheckServiceConnectivity")
    audit = execution_audit(None, first + second)
    assert audit["distinct_return_sources"] == 1
    assert all(c["new_observation"] is False for c in audit["tool_evidence"])
    assert "不测RTT" in str(audit["tool_evidence"][0]["source_limits"])
    assert "独立时间样本" in str(audit["tool_evidence"][0]["source_limits"])


def test_unfinished_request_is_distinct_from_never_requested():
    records = collect_calls(
        "r",
        [
            AgentEvent(
                "r",
                "w",
                "tool_requested",
                1,
                {"name": "query_metrics", "call_id": "c", "arguments": '{"service":"checkout"}'},
            )
        ],
    )
    assert records[0]["quality"] == "unfinished"
    assert execution_audit(request(), records)["checks"][0]["matched_refs"]
    assert execution_audit(request(), records)["distinct_return_sources"] == 0


async def test_invalid_review_does_not_close_parent_and_sufficient_close_cannot_bypass():
    master = await ready_master()
    try:
        await execute(
            master,
            "assign_task",
            {"agent_id": "metrics", "task": "核对database", "evidence_request": plan()},
        )
        await execute(master, "wait_agents", {})
        history = deepcopy(master.feedback.history)
        result = await execute(
            master,
            "submit_feedback",
            {
                "agent_id": "metrics",
                "status": "SUPPORTED",
                "reflection": "已查完",
                "replanning": "结束",
            },
        )
        assert result["error"] == "evidence_review_required" and master.feedback.history == history
        assert history[0]["action_state"] == "awaiting_review"
    finally:
        await master.scheduler.close()
    master = await ready_master()
    try:
        parent = master.feedback.history[0]
        result = await execute(
            master,
            "close_feedback",
            {
                "feedback_id": parent["feedback_id"],
                "disposition": "evidence_sufficient",
                "reason": "直接认定足够",
            },
        )
        assert result["error"] == "evidence_review_required" and parent["action_state"] == "pending"
    finally:
        await master.scheduler.close()


async def test_cancel_retains_completed_tool_returns_for_review():
    reached = asyncio.Event()

    class Blocked(MockModel):
        async def chat(self, messages, tools=None):
            if any(m["role"] == "tool" for m in messages):
                reached.set()
                await asyncio.Event().wait()
            return await super().chat(messages, tools)

    registry = MockEnvironment().registry()
    scheduler = Scheduler(Blocked(), registry, None)
    scheduler.spawn(
        EXPERT_BY_ID["workload_config"].spec("w", registry.names()),
        AgentTask(description="核对指标"),
    )
    try:
        await asyncio.wait_for(reached.wait(), 2)
        await scheduler.cancel("w")
        result = scheduler.workers["w"].result
        assert result["state"] == "cancelled"
        assert result["evidence_audit"]["tool_evidence"][0]["quality"] == "available"
        assert scheduler.observations[result["run_id"]]["tool_calls"][0]["text"]
    finally:
        await scheduler.close()


def test_final_limits_keep_unverifiable_gap_and_ignore_superseded_parent():
    history = [
        {
            "feedback_id": "parent",
            "next_feedback_id": "child",
            "observation": {},
            "disposition": "followup_reviewed",
        },
        {
            "feedback_id": "child",
            "observation": {"run_id": "r"},
            "disposition": "unverifiable",
            "closure_reason": "无故障窗口指标",
            "evidence_review": {"remaining_uncertainties": ["不能区分网络与进程延迟"]},
        },
    ]
    limits = report_limits(history)
    assert len(limits) == 1 and limits[0]["feedback_id"] == "child"
    text = run_summary(
        {
            "id": "demo",
            "status": "completed",
            "report": {**MockModel.report(), "evidence_limits": limits},
        }
    )
    assert "证据边界" in text and "无故障窗口指标" in text


async def test_cache_only_followup_can_close_after_review_without_global_stop():
    master = await ready_master()
    try:
        inquiry = plan(arguments={"service": "checkout"})
        inquiry["checks"][0]["target"] = "checkout同一静态快照"
        assert (
            await execute(
                master,
                "assign_task",
                {"agent_id": "metrics", "task": "复核同一快照", "evidence_request": inquiry},
            )
        )["ok"]
        await execute(master, "wait_agents", {})
        worker = master.scheduler.workers["metrics"]
        observations = master.scheduler.observations[worker.result["run_id"]]["tool_calls"]
        assert observations[0]["cache_hit"]
        assert not master.scheduler.last_round_gained
        assert master.scheduler.convergence_reason() is None
        value = review(observations, status="inconclusive", gap="unverifiable").model_dump()
        result = await execute(
            master,
            "submit_feedback",
            {
                "agent_id": "metrics",
                "status": "INCONCLUSIVE",
                "reflection": "只有同一快照，不能作为故障窗口新观测",
                "replanning": "当前工具无法取得新时间样本，保留不确定性",
                "review": value,
            },
        )
        assert result["ok"]
        assert (
            "spawn_agent" not in master.available_tools()
            and "assign_task" not in master.available_tools()
        )
        result = await execute(
            master, "finish_diagnosis", {**MockModel.report(), "fault_type": "unknown"}
        )
        assert result["ok"] and master.report["evidence_limits"]
        assert master.scheduler.registry.executed_calls == 1
    finally:
        await master.scheduler.close()


def test_review_quotes_and_residual_limits_are_not_lost_before_final_report():
    records = calls()
    value = review(records).model_dump()
    history = [
        {
            "feedback_id": "f",
            "observation": {"run_id": "run"},
            "disposition": "evidence_sufficient",
            "evidence_review": value,
        }
    ]
    state = {
        "review_decisions": review_decisions(history),
        "evidence_limits": report_limits(history),
        "background": "large" * 10000,
    }
    original = deepcopy(state)
    context, info = prepare_context([{"role": "system", "content": "rules"}], 800, state=state)
    visible = json.loads(
        next(m["content"] for m in context if m["content"].startswith("当前诊断工作状态")).split(
            "\n", 1
        )[1]
    )
    assert state == original
    assert visible["review_decisions"] == state["review_decisions"]
    assert visible["evidence_limits"] == state["evidence_limits"]
    assert info["protected_review_chars"] > 0


def test_prior_uncertainties_require_explicit_cited_resolution_or_are_inherited():
    records = calls()
    prior = ["本快照CPU是否达到90%", "其它窗口是否出现异常"]
    value = review(records)
    result, _ = validate_review(
        value,
        request=request(),
        calls=records,
        all_calls=records,
        disposition=None,
        task_state="completed",
        completion="completed",
        prior_uncertainties=prior,
    )
    assert result["inherited_uncertainties"] == prior
    data = value.model_dump()
    data["resolved_uncertainties"] = [
        {
            "uncertainty": prior[0],
            "evidence_refs": [records[0]["evidence_ref"]],
            "reason": "实际cpu_percent=12，回答当前快照是否达到90%的问题，不覆盖其它窗口",
        }
    ]
    result, _ = validate_review(
        EvidenceReview.model_validate(data),
        request=request(),
        calls=records,
        all_calls=records,
        disposition=None,
        task_state="completed",
        completion="completed",
        prior_uncertainties=prior,
    )
    assert result["inherited_uncertainties"] == [prior[1]]
    data["resolved_uncertainties"][0]["evidence_refs"] = ["uncited"]
    result, _ = validate_review(
        EvidenceReview.model_validate(data),
        request=request(),
        calls=records,
        all_calls=records,
        disposition=None,
        task_state="completed",
        completion="completed",
        prior_uncertainties=prior,
    )
    assert result["inherited_uncertainties"] == prior
    assert "uncertainty_resolution_requires_evidence" in result["warnings"]
