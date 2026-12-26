"""复现真实故障：不可压缩工作状态下仍交付工具返回，简化协议不放弃来源/权限检查。"""

import json
from copy import deepcopy

from opspilot.environments.mock import MockEnvironment
from opspilot.feedback.review import EvidenceReview, collect_calls, validate_review
from opspilot.harness.agent import AgentEvent, AgentSpec, AgentTask
from opspilot.harness.context import prepare_context
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.tools import Tool, ToolRegistry
from opspilot.orchestration.investigation import EvidenceRequest
from opspilot.orchestration.master import Empty, Master
from opspilot.orchestration.service import DiagnosisService, RunConfig
from opspilot.orchestration.state import project_state
from tests.test_feedback import ReplanningModel


def test_latest_parallel_results_and_errors_survive_irreducible_state_byte_for_byte():
    block = [
        {
            "role": "assistant",
            "tool_calls": [
                {"id": key, "type": "function", "function": {"name": "read", "arguments": "{}"}}
                for key in ["a", "b"]
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "a",
            "content": json.dumps({"text": 'for {\n log("raw")\n}'}, ensure_ascii=False),
        },
        {
            "role": "tool",
            "tool_call_id": "b",
            "content": '{"ok":false,"error":"remove_quote_use_ref"}',
        },
    ]
    messages = [
        {"role": "system", "content": "mandatory" * 1000},
        {"role": "user", "content": "task"},
    ] + block
    state = {"decision_evidence": [{"quote": "critical" * 1000}]}
    archive = deepcopy(messages)
    sent, info = prepare_context(messages, 4000, state=state, recent_blocks=1)
    assert [m for m in sent if m["role"] in {"assistant", "tool"}] == block
    assert messages == archive and info["soft_target_exceeded"]
    assert info["latest_tool_round_preserved"]


def test_projection_keeps_one_fact_copy_and_does_not_mutate_source():
    fact = "CANONICAL_BUSY_LOOP_WITHOUT_SLEEP"
    request = {"missing_evidence": "which mechanism"}
    state = {
        "agents": [{"run_id": "r", "task_response": {"summary": fact}}],
        "decision_evidence": [{"run_id": "r", "legacy_summary": fact}],
        "review_requirements": [
            {"request": request, "audit": {"tool_evidence": [{"excerpt": fact}]}}
        ],
        "evidence_requests": [{"request": request}],
        "evidence": [{"observation_excerpt": fact}],
        "review_decisions": [
            {
                "citations": [
                    {
                        "evidence_ref": "r:1:c",
                        "quote": fact,
                        "claim": "mechanism",
                        "kind": "inference",
                    }
                ]
            }
        ],
        "observation_reads": [{"excerpt": fact, "offset": i} for i in range(30)],
    }
    archive = deepcopy(state)
    projected = project_state(state)
    assert json.dumps(projected).count(fact) == 1
    assert state == archive
    assert projected["observation_read_count"] == 30 and len(projected["observation_reads"]) == 4
    assert project_state(projected) == projected


def test_short_signal_labels_do_not_need_to_equal_candidate_sentences():
    request = EvidenceRequest.model_validate(
        {
            "missing_evidence": "区分源码与资源问题",
            "expert_id": "workload_config",
            "candidates": ["代码忙等导致响应慢", "资源容量不足"],
            "checks": [
                {
                    "tool": "query_metrics",
                    "arguments": {"service": "checkout"},
                    "target": "checkout快照",
                    "outcomes": {
                        "cpu_low": "CPU低，不能单凭此排除忙等",
                        "cpu_high": "需要核对限额",
                    },
                }
            ],
            "if_unavailable": "保留未决",
        }
    )
    assert request.checks[0].outcomes["cpu_low"]


def test_reference_only_review_attaches_real_text_and_derives_execution_coverage():
    events = [
        AgentEvent(
            "r",
            "w",
            "tool_requested",
            1,
            {"name": "query_metrics", "arguments": '{"service":"checkout"}', "call_id": "c"},
        ),
        AgentEvent(
            "r",
            "w",
            "tool_finished",
            1,
            {
                "name": "query_metrics",
                "call_id": "c",
                "result": {"ok": True, "data": {"cpu_percent": 12}},
            },
        ),
    ]
    calls = collect_calls("r", events)
    value = EvidenceReview.model_validate(
        {
            "citations": [{"evidence_ref": calls[0]["evidence_ref"]}],
            "candidate_comparison": "仅支持当前CPU观测，不推广到其它窗口",
            "gap_status": "answered",
        }
    )
    request = {"checks": [{"tool": "query_metrics", "arguments": {"service": "checkout"}}]}
    review, disposition = validate_review(
        value,
        request=request,
        calls=calls,
        all_calls=calls,
        disposition=None,
        task_state="completed",
        completion="completed",
        prior_uncertainties=["缺少故障窗口数据"],
    )
    assert review["citations"][0]["quote"] == calls[0]["text"]
    assert review["citations"][0]["quote_origin"] == "source_attached"
    assert review["checks"][0]["check_index"] == 0 and disposition == "evidence_sufficient"
    assert review["inherited_uncertainties"] == ["缺少故障窗口数据"]
    other = value.model_copy(update={"resolved_uncertainties": []})
    assert other.citations[0].quote == ""  # 不篡改模型原提交。


async def test_raw_read_is_not_nested_json_and_repeated_read_is_idempotent():
    master = Master(None, MockEnvironment(), None, feedback=True)
    raw = 'line one\nlog("raw quoted string")\nline three'
    master.scheduler.observations["r"] = {
        "tool_calls": [{"tool": "GetSourceCode", "evidence_ref": "r:1:c", "text": raw}]
    }
    args = json.dumps({"run_id": "r", "tool_name": "GetSourceCode"})
    first = await master.registry.execute("read_observation", args, master.registry.names(), 1)
    second = await master.registry.execute("read_observation", args, master.registry.names(), 1)
    assert raw in first["data"]["excerpt"]
    assert second["ok"] and second["data"]["excerpt"] == ""
    assert second["data"]["already_delivered"]
    assert second["data"]["evidence_refs"] == first["data"]["evidence_refs"]
    assert second["data"]["read_cache_hit"]


async def test_content_driven_mock_can_read_then_finish_despite_soft_overflow():
    registry = ToolRegistry()

    async def read(_):
        return {"evidence_ref": "observed", "text": "DECISIVE_RAW_RESULT"}

    async def finish(_):
        return {"accepted": True}

    registry.register(Tool("read", "Read cached observation", Empty, read))
    registry.register(Tool("finish", "Submit report", Empty, finish, terminal=True))

    class Model:
        calls = 0

        async def chat(self, messages, tools=None):
            self.calls += 1
            assert self.calls <= 3, "结果不可见会造成读原文死循环"
            if any(m["role"] == "tool" and "DECISIVE_RAW_RESULT" in m["content"] for m in messages):
                return response(name="finish")
            return response(name="read")

    model = Model()
    runtime = AgentRuntime(
        model,
        registry,
        context_provider=lambda: {"decision_evidence": [{"legacy_summary": "已知关键事实" * 500}]},
    )
    result = await runtime.run(
        AgentSpec(
            name="master",
            system_prompt="system" * 500,
            tools=("read", "finish"),
            max_context_chars=4000,
        ),
        AgentTask(description="读取后提交"),
    )
    assert result.state == "completed" and model.calls == 2
    assert len([e for e in result.events if e.kind == "tool_finished"]) == 2


def test_unknown_legacy_uncertainty_label_does_not_block_or_silently_resolve():
    calls = collect_calls(
        "r",
        [
            AgentEvent(
                "r",
                "w",
                "tool_requested",
                1,
                {"name": "query_metrics", "call_id": "c", "arguments": "{}"},
            ),
            AgentEvent(
                "r",
                "w",
                "tool_finished",
                1,
                {
                    "call_id": "c",
                    "name": "query_metrics",
                    "result": {"ok": True, "data": "observed"},
                },
            ),
        ],
    )
    value = EvidenceReview.model_validate(
        {
            "citations": [{"evidence_ref": "r:1:c"}],
            "candidate_comparison": "有当前观测，旧问题写法不同",
            "gap_status": "answered",
            "resolved_uncertainties": [
                {
                    "uncertainty": "another spelling",
                    "evidence_refs": ["r:1:c"],
                    "reason": "尝试标记解决",
                }
            ],
        }
    )
    saved, _ = validate_review(
        value,
        request=None,
        calls=calls,
        all_calls=calls,
        disposition=None,
        task_state="completed",
        completion="completed",
        prior_uncertainties=["原故障窗口未验证"],
    )
    assert saved["inherited_uncertainties"] == ["原故障窗口未验证"]
    assert saved["warnings"] == ["unrecognized_uncertainty_kept_unresolved"]


async def test_mock_corrects_quote_using_visible_error_then_submits_report(tmp_path):
    class Recovering(ReplanningModel):
        pending = None
        injected = False

        async def chat(self, messages, tools=None):
            if any(
                m["role"] == "system" and "你是微服务诊断 Master" in m.get("content", "")
                for m in messages
            ):
                if self.pending and any(
                    m["role"] == "tool" and "evidence_quote_not_found" in m["content"]
                    for m in messages
                ):
                    args, self.pending = self.pending, None
                    return response(name="submit_feedback", arguments=args)
                answer = await super().chat(messages, tools)
                if (
                    not self.injected
                    and answer.message.tool_calls
                    and answer.message.tool_calls[0].function.name == "submit_feedback"
                ):
                    args = json.loads(answer.message.tool_calls[0].function.arguments)
                    self.pending = deepcopy(args)
                    args["review"]["citations"][0]["quote"] = "NOT_RETURNED_BY_TOOL"
                    self.injected = True
                    return response(name="submit_feedback", arguments=args)
                return answer
            return await super().chat(messages, tools)

    service = DiagnosisService(tmp_path / "recover.sqlite3")
    row = await service.run(Recovering(), MockEnvironment(), RunConfig(mode="feedback"))
    assert row["status"] == "completed" and row["report"]
    events = service.events.session_events(row["id"])
    assert any(
        e["kind"] == "tool_finished"
        and e["data"].get("result", {}).get("error") == "evidence_quote_not_found"
        for e in events
    )
    assert not any(
        e["kind"] == "tool_requested" and e["data"].get("name") == "read_observation"
        for e in events
    )
