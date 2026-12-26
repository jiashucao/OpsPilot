"""真实失效形态的Mock回归：文字停机、重复读取、补查越界。"""

import json

import pytest
from pydantic import BaseModel

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.context import prepare_context
from opspilot.harness.focus import QueryFocus
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.tools import Tool, ToolRegistry, ToolRejected
from opspilot.orchestration.master import Empty, Master
from opspilot.orchestration.reads import incremental_read
from opspilot.orchestration.service import DiagnosisService, RunConfig
from tests.test_feedback import ReplanningModel


def receipt(completion="completed"):
    return json.dumps(
        {
            "task_completion": completion,
            "hypothesis_status": "INCONCLUSIVE",
            "summary": "仅返回当前观测",
            "actual_vs_expected": "已尝试计划查询",
            "evidence": ["实际返回"],
            "gaps": ["缺少因果证据"],
        },
        ensure_ascii=False,
    )


def test_plaintext_continuations_keep_last_actual_tool_round():
    tool = {"role": "tool", "tool_call_id": "c", "content": "RAW_NEVER_DROP" * 1000}
    messages = [
        {"role": "system", "content": "s" * 4000},
        {"role": "assistant", "tool_calls": [{"id": "c"}]},
        tool,
        {"role": "assistant", "content": "ordinary review"},
        {"role": "assistant", "content": "ordinary review again"},
    ]
    sent, _ = prepare_context(messages, 4000, state={"decision_evidence": []}, recent_blocks=1)
    assert tool in sent
    assert messages[-1] in sent


def test_initial_focus_requires_explicit_task_for_cross_service_expansion():
    focus = QueryFocus(
        AgentTask(
            description="定位checkoutservice与frontend的延迟", context="资源表列出 redis-cart"
        )
    )
    focus.observed({"service_name": "checkoutservice"})
    assert focus.allows({"service_name": "checkoutservice"})
    assert focus.allows({"service_name": "frontend"})
    assert not focus.allows({"service_name": "redis-cart"})
    assert not focus.allows({"service_name": "checkout"})  # 不用子串伪造授权。


async def test_initial_expert_cannot_turn_resource_discovery_into_log_sweep():
    class Args(BaseModel):
        service_name: str

    called = []

    async def logs(args):
        called.append(args.service_name)
        return "no errors in this window"

    registry = ToolRegistry()
    registry.register(Tool("GetErrorLogs", "q", Args, logs))

    class Model:
        step = 0

        async def chat(self, messages, tools=None):
            self.step += 1
            if self.step <= 2:
                return response(
                    name="GetErrorLogs",
                    arguments={
                        "service_name": "checkoutservice" if self.step == 1 else "unrelatedservice"
                    },
                )
            assert any(
                "investigation_scope_expansion_required" in m.get("content", "") for m in messages
            )
            return response(receipt("partial"))

    result = await AgentRuntime(Model(), registry).run(
        AgentSpec(
            name="w",
            expert_id="application_logs",
            system_prompt="s",
            tools=("GetErrorLogs",),
            output_format="task_json",
        ),
        AgentTask(description="先定位慢请求，再定向核查，不知道具体对象"),
    )
    assert called == ["checkoutservice"]
    assert result.state == "completed" and json.loads(result.answer)["task_completion"] == "partial"


async def test_master_plaintext_review_and_report_resume_until_terminal(tmp_path):
    class Model(ReplanningModel):
        def __init__(self):
            super().__init__()
            self.injected = set()

        async def chat(self, messages, tools=None):
            if "你是微服务诊断 Master" in messages[0]["content"]:
                names = {t["function"]["name"] for t in tools or []}
                phase = (
                    "review" if "submit_feedback" in names and "spawn_agent" not in names else None
                )
                if names == {"finish_diagnosis"}:
                    phase = "report"
                if phase and phase not in self.injected:
                    self.injected.add(phase)
                    return response("普通文字复核/报告，尚未执行协议动作")
            return await super().chat(messages, tools)

    model = Model()
    service = DiagnosisService(tmp_path / "protocol.sqlite3")
    row = await service.run(model, MockEnvironment(), RunConfig(mode="feedback", timeout=5))
    assert row["status"] == "completed" and row["report"]
    assert model.injected == {"review", "report"}
    events = service.events.session_events(row["id"])
    assert sum(e["kind"] == "protocol_continuation_required" for e in events) == 2
    assert len(row["feedback"]) == 2
    assert any(
        e["kind"] == "tool_finished"
        and e["data"].get("name") == "finish_diagnosis"
        and e["data"]["result"].get("ok")
        for e in events
    )


async def test_plaintext_protocol_loop_still_cancellable():
    import asyncio

    class Model:
        async def chat(self, messages, tools=None):
            await asyncio.sleep(0)
            return response("仍然只有普通文字")

    runtime = AgentRuntime(Model(), ToolRegistry(), terminal_required=True)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.03):
            await runtime.run(
                AgentSpec(name="master", system_prompt="s"), AgentTask(description="q")
            )
    assert not any(
        e.kind == "run_finished" and e.data.get("state") == "completed" for e in runtime.events
    )


def test_incremental_read_deduplicates_limit_change_but_keeps_new_page():
    first = {
        "run_id": "r",
        "offset": 0,
        "excerpt": "abcdef",
        "total_chars": 10,
        "next_offset": 6,
        "evidence_refs": ["r:1:c"],
    }
    cache = {("r", "T", "q", 0, 6): first}
    same = incremental_read({**first, "excerpt": "abc"}, ("r", "T", "q", 0, 3), cache)
    assert same["already_delivered"] and same["excerpt"] == "" and same["next_offset"] == 6
    more = incremental_read(
        {**first, "excerpt": "abcdefgh", "next_offset": 8}, ("r", "T", "q", 0, 8), cache
    )
    assert more["excerpt"] == "gh" and more["offset"] == 6
    later = incremental_read(
        {**first, "offset": 6, "excerpt": "ghij", "next_offset": None}, ("r", "T", "q", 6, 4), cache
    )
    assert later["excerpt"] == "ghij" and not later.get("already_delivered")


def test_different_search_same_body_is_deduplicated_without_cross_run_pollution():
    first = {
        "run_id": "r",
        "offset": 0,
        "excerpt": "same actual fact",
        "total_chars": 16,
        "next_offset": None,
        "evidence_refs": ["r:1:c"],
    }
    cache = {("r", None, "q1", 0, 100): first}
    assert incremental_read(first, ("r", None, "q2", 0, 200), cache)["already_delivered"]
    assert not incremental_read(
        {**first, "run_id": "other"}, ("other", None, "q2", 0, 200), cache
    ).get("already_delivered")


async def test_duplicate_end_page_gates_read_until_actual_feedback():
    from types import SimpleNamespace

    master = Master(None, MockEnvironment(), None, feedback=True)
    master.scheduler.observations["r"] = {
        "tool_calls": [{"tool": "GetAlerts", "evidence_ref": "r:1:c", "text": "CPU=12"}]
    }
    master.scheduler.round_closed = True
    master.scheduler.workers["w"] = SimpleNamespace(attempt_id="a", result={"run_id": "r"})
    args = json.dumps({"run_id": "r", "tool_name": "GetAlerts"})
    await master.registry.execute("read_observation", args, master.registry.names(), 1)
    assert "read_observation" in master.available_tools()
    second = await master.registry.execute("read_observation", args, master.registry.names(), 1)
    assert second["data"]["already_delivered"]
    assert master.available_tools() == ("submit_feedback",)


@pytest.mark.parametrize("failure", [False, True])
async def test_expert_executes_only_planned_target_then_receipts(failure):
    class Args(BaseModel):
        service: str
        window: int = 5

    called = []

    async def query(args):
        called.append(args.service)
        if failure:
            raise ToolRejected("snapshot_unavailable")
        return {"latency": 700}

    registry = ToolRegistry()
    registry.register(Tool("query", "query snapshot", Args, query))

    class Model:
        step = 0

        async def chat(self, messages, tools=None):
            self.step += 1
            if self.step == 1:
                return response(name="query", arguments={"service": "unrelated"})
            if self.step == 2:
                assert any(
                    "investigation_scope_expansion_required" in m.get("content", "")
                    for m in messages
                )
                return response(name="query", arguments={"service": "checkout"})
            assert tools  # 查询计划不再裁掉专家工具。
            assert "只回答这个缺口" in messages[-1]["content"]
            return response(receipt("partial" if failure else "completed"))

    runtime = AgentRuntime(Model(), registry)
    result = await runtime.run(
        AgentSpec(
            name="expert",
            expert_id="application_logs",
            system_prompt="s",
            tools=("query",),
            output_format="task_json",
        ),
        AgentTask(
            description="仅定位checkout延迟",
            evidence_request={
                "missing_evidence": "checkout时延",
                "checks": [{"tool": "query", "arguments": {"service": "checkout", "window": 5}}],
            },
        ),
    )
    assert called == ["checkout"] and result.state == "completed"
    assert json.loads(result.answer)["task_completion"] == ("partial" if failure else "completed")


@pytest.mark.parametrize("malformed_first", [False, True])
async def test_premature_completed_expert_receipt_cannot_skip_checks(malformed_first):
    registry = ToolRegistry()

    async def query(_):
        return "observed"

    registry.register(Tool("query", "q", Empty, query))

    class Model:
        step = 0

        async def chat(self, messages, tools=None):
            self.step += 1
            if malformed_first and self.step == 1:
                return response('{"summary":"回执字段缺失，先修格式"}')
            step = self.step - int(malformed_first)
            if step == 1:
                return response(receipt())
            if step == 2:
                assert any("不能提交completed" in m.get("content", "") for m in messages)
                assert {t["function"]["name"] for t in tools} == {"query"}
                return response(name="query")
            return response(receipt())

    runtime = AgentRuntime(Model(), registry)
    result = await runtime.run(
        AgentSpec(
            name="w",
            expert_id="application_logs",
            system_prompt="s",
            tools=("query",),
            output_format="task_json",
        ),
        AgentTask(
            description="q", evidence_request={"checks": [{"tool": "query", "arguments": {}}]}
        ),
    )
    assert result.state == "completed"
    assert json.loads(result.answer)["task_completion"] == "partial"
    assert any(e.kind == "receipt_completion_downgraded" for e in result.events)
