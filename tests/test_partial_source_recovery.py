"""回归真实失败链：成功工具后的超时、源码依赖查询和错误全局收敛。"""

import asyncio
import json
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec, AgentTask, TaskResponse
from opspilot.harness.evidence import decision_evidence
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.source_reads import SourceReads
from opspilot.harness.tools import Tool, ToolRegistry, ToolRejected
from opspilot.orchestration.policy import DelegationPolicy
from opspilot.orchestration.scheduler import Scheduler
from opspilot.orchestration.service import DiagnosisService, RunConfig
from opspilot.orchestration.state import project_state


class App(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_name: str


class File(App):
    file_path: str


def test_shipped_policy_example_matches_unlimited_round_and_slot_based_defaults():
    policy = DelegationPolicy.model_validate_json(
        (Path(__file__).resolve().parents[1] / "configs/delegation.json").read_text()
    )
    assert policy == DelegationPolicy()
    assert (
        policy.initial_agents is policy.additions_per_round is policy.max_replanning_rounds is None
    )


def receipt(completion="completed", text="synthetic source"):
    return json.dumps(
        {
            "task_completion": completion,
            "hypothesis_status": "INCONCLUSIVE",
            "summary": text,
            "actual_vs_expected": "只比较合成返回",
            "evidence": [text],
            "gaps": [] if completion == "completed" else ["尚未读取源码"],
        },
        ensure_ascii=False,
    )


def test_partial_evidence_remains_in_canonical_view_without_duplicate_agent_body():
    partial = [{"tool": "ListCodeFiles", "evidence_ref": "r:1:c", "excerpt": "ACTUAL_LIST_BODY"}]
    state = {
        "agents": [{"run_id": "r", "partial_evidence": partial}],
        "decision_evidence": [
            {"run_id": "r", "source_kind": "partial_tool_evidence", "partial_evidence": partial}
        ],
    }
    view = project_state(state)
    assert view["decision_evidence"] == state["decision_evidence"]
    assert view["agents"][0]["partial_evidence_ref"] == "r"
    assert json.dumps(view).count("ACTUAL_LIST_BODY") == 1
    assert "partial_evidence" in state["agents"][0]


def source_registry():
    registry = ToolRegistry()

    async def listing(args):
        return {"service": args.app_name, "files": [{"path": "lib/handler.go"}]}

    async def read(args):
        assert args.file_path == "lib/handler.go" and args.app_name == "checkout"
        return "SYNTHETIC_OBSERVED_CODE"

    registry.register(Tool("ListCodeFiles", "list", App, listing))
    registry.register(Tool("GetSourceCode", "read", File, read))
    registry.cache_enabled = True
    return registry


def source_task(description="查源码"):
    return AgentTask(
        description=description,
        evidence_request={
            "missing_evidence": "实际语句",
            "expert_id": "source_code",
            "candidates": ["自身", "下游"],
            "checks": [
                {
                    "tool": "ListCodeFiles",
                    "arguments": {"app_name": "checkout"},
                    "target": "本服务代码",
                }
            ],
            "if_unavailable": "保留未知",
        },
    )


class Events:
    def __init__(self):
        self.events = []

    def append(self, event):
        self.events.append(event)


async def test_three_independent_tasks_use_slots_and_freed_slot_can_be_refilled():
    class Args(BaseModel):
        service: str

    registry = ToolRegistry()
    gates = {f"s{i}": asyncio.Event() for i in range(4)}
    started = set()

    async def read(args):
        started.add(args.service)
        await gates[args.service].wait()
        return {"service": args.service}

    registry.register(Tool("query", "q", Args, read))

    class SlotMockModel:
        async def chat(self, messages, tools=None):
            if any(m["role"] == "tool" for m in messages):
                return response("observed")
            name = next(m["content"] for m in messages if m["role"] == "user")
            return response(name="query", arguments={"service": name})

    scheduler = Scheduler(SlotMockModel(), registry, None, policy=DelegationPolicy(), concurrency=3)

    def task(name):
        return AgentTask(
            description=name,
            evidence_request={"checks": [{"tool": "query", "arguments": {"service": name}}]},
        )

    def spec(name):
        return AgentSpec(name=name, system_prompt="s", tools=("query",))

    try:
        for i in range(3):
            scheduler.spawn(spec(f"w{i}"), task(f"s{i}"))
        assert scheduler.available_slots() == 0
        with pytest.raises(ToolRejected, match="concurrency_slots_full"):
            scheduler.spawn(spec("w3"), task("s3"))
        async with asyncio.timeout(2):
            while len(started) < 3:
                await asyncio.sleep(0)
        assert scheduler.active == scheduler.peak == 3
        gates["s0"].set()
        await scheduler.workers["w0"].future
        assert scheduler.available_slots() == 1
        scheduler.spawn(spec("w3"), task("s3"))
        for event in gates.values():
            event.set()
        await scheduler.wait([])
        assert scheduler.round_dispatches == 4 and scheduler.round_index == 0
        assert scheduler.peak == 3 and scheduler.available_slots() == 3
    finally:
        await scheduler.close()


async def test_identical_active_query_plan_is_blocked_but_distinct_question_is_allowed():
    class Args(BaseModel):
        service: str

    registry = ToolRegistry()

    async def read(_):
        return "synthetic"

    registry.register(Tool("query", "q", Args, read))

    class BlockingMockModel:
        async def chat(self, messages, tools=None):
            await asyncio.sleep(10)

    scheduler = Scheduler(BlockingMockModel(), registry, None, policy=DelegationPolicy())

    def spec(name):
        return AgentSpec(name=name, system_prompt="s", tools=("query",))

    def task(service):
        return AgentTask(
            description="a question",
            evidence_request={"checks": [{"tool": "query", "arguments": {"service": service}}]},
        )

    try:
        scheduler.spawn(spec("a"), task("checkout"))
        with pytest.raises(ToolRejected, match="overlapping_investigation"):
            scheduler.spawn(spec("duplicate"), task("checkout"))
        scheduler.spawn(spec("different"), task("database"))
        assert scheduler.created == 2
        assert scheduler.available_slots() == 1
    finally:
        await scheduler.close()


@pytest.mark.parametrize("ending", ["timeout", "cancel", "model_failure"])
async def test_successful_tool_is_recorded_on_all_failure_paths_and_only_once(ending):
    registry = source_registry()
    store = Events()
    waiting = asyncio.Event()

    class Model:
        async def chat(self, messages, tools=None):
            if not any(m["role"] == "tool" for m in messages):
                return response(name="ListCodeFiles", arguments={"app_name": "checkout"})
            waiting.set()
            if ending == "model_failure":
                raise ValueError("synthetic failure")
            await asyncio.sleep(10)

    scheduler = Scheduler(Model(), registry, store, timeout=0.25, policy=DelegationPolicy())
    try:
        scheduler.spawn(
            AgentSpec(
                name="code",
                expert_id="source_code",
                system_prompt="s",
                tools=registry.names(),
                output_format="task_json",
            ),
            source_task(),
        )
        await asyncio.wait_for(waiting.wait(), 1)
        if ending == "cancel":
            await scheduler.cancel("code")
        await scheduler.wait([])
        worker = scheduler.workers["code"]
        assert worker.result["state"] in {"failed", "cancelled"}
        assert len(scheduler.unique_evidence) == len(scheduler.evidence) == 1
        assert scheduler.last_round_gained and scheduler.convergence_reason() is None
        assert worker.result["partial_evidence"][0]["evidence_ref"]
        assert worker.result["pending_source_reads"][0]["file_path"] == "lib/handler.go"
        ledger = decision_evidence(scheduler.attempts.values())
        assert ledger[0]["source_kind"] == "partial_tool_evidence"
        assert "lib/handler.go" in json.dumps(ledger)
        events = [e for e in store.events if e.run_id == worker.result["run_id"]]
        scheduler.record_observation(worker, events)
        assert len(scheduler.evidence) == 1  # finally/recovery重入不重复入账。
    finally:
        await scheduler.close()


async def test_listed_file_can_be_read_in_same_planned_task_without_scope_expansion():
    registry = source_registry()

    class Model:
        step = 0

        async def chat(self, messages, tools=None):
            self.step += 1
            names = {t["function"]["name"] for t in tools or []}
            if self.step == 1:
                assert {"ListCodeFiles", "GetSourceCode"} <= names
                return response(name="ListCodeFiles", arguments={"app_name": "checkout"})
            if self.step == 2:
                assert "GetSourceCode" in names
                return response(
                    name="GetSourceCode",
                    arguments={"app_name": "other", "file_path": "lib/handler.go"},
                )
            if self.step == 3:
                assert any("source_file_not_authorized" in m.get("content", "") for m in messages)
                outputs = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
                path = outputs[0]["data"]["files"][0]["path"]
                return response(
                    name="GetSourceCode", arguments={"app_name": "checkout", "file_path": path}
                )
            assert "GetSourceCode" in names
            raw = next(
                json.loads(m["content"])["data"] for m in reversed(messages) if m["role"] == "tool"
            )
            return response(receipt(text=raw))

    runtime = AgentRuntime(Model(), registry)
    result = await runtime.run(
        AgentSpec(
            name="code",
            expert_id="source_code",
            system_prompt="s",
            tools=registry.names(),
            output_format="task_json",
        ),
        source_task(),
    )
    assert result.state == "completed" and "SYNTHETIC_OBSERVED_CODE" in result.answer
    authorization = next(e.data for e in result.events if e.kind == "source_read_authorized")
    assert authorization["listed_by"].startswith(result.run_id + ":1:")
    assert registry.executed_calls == 2


def test_source_discovery_rejects_unlisted_cross_app_unsafe_and_ungranted_reads():
    reader = SourceReads(True, ("mcp_GetSourceCode",))
    result = {
        "ok": True,
        "data": json.dumps(
            {
                "service": "checkout",
                "files": [
                    {"path": "lib/handler.go"},
                    {"path": "../outside"},
                    {"path": "/private/secret"},
                ],
            }
        ),
    }
    reader.observe("mcp_ListCodeFiles", {"app_name": "checkout"}, result, "r:1:c")
    assert reader.allows(
        "mcp_GetSourceCode", {"app_name": "checkout", "file_path": "lib/handler.go"}
    )
    for args in [
        {"app_name": "other", "file_path": "lib/handler.go"},
        {"app_name": "checkout", "file_path": "unknown.go"},
        {"app_name": "checkout", "file_path": "../outside"},
        {"app_name": {}, "file_path": []},
    ]:
        assert not reader.allows("mcp_GetSourceCode", args)
    assert not reader.allows(
        "GetSourceCode", {"app_name": "checkout", "file_path": "lib/handler.go"}
    )
    mismatch = SourceReads(True, ("GetSourceCode",))
    mismatch.observe("ListCodeFiles", {"app_name": "other"}, result, "r:1:c")
    assert not mismatch.pending()


async def test_default_allows_more_than_two_followups_and_keeps_new_query_routes():
    class Args(BaseModel):
        service: str
        window: int = 5

    registry = ToolRegistry()

    async def query(args):
        return {"service": args.service}

    registry.register(Tool("query", "q", Args, query))
    registry.cache_enabled = True

    class Model:
        async def chat(self, messages, tools=None):
            if any(m["role"] == "tool" for m in messages):
                return response("observed")
            target = next(m["content"] for m in messages if m["role"] == "user")
            return response(name="query", arguments={"service": target})

    scheduler = Scheduler(Model(), registry, None, policy=DelegationPolicy())

    def task(target):
        return AgentTask(
            description=target,
            evidence_request={
                "checks": [{"tool": "query", "arguments": {"service": target, "window": 5}}]
            },
        )

    try:
        assert scheduler.policy.max_replanning_rounds is None
        scheduler.spawn(AgentSpec(name="w", system_prompt="s", tools=("query",)), task("s0"))
        await scheduler.wait([])
        scheduler.assign("w", task("s0"), evidence_gap="recheck")
        await scheduler.wait([])
        assert not scheduler.last_round_gained and scheduler.convergence_reason() is None
        with pytest.raises(ToolRejected, match="repeated_evidence_plan"):
            scheduler.assign("w", task("s0"), evidence_gap="duplicate")
        for target in ["s1", "s2", "s3"]:
            scheduler.assign("w", task(target), evidence_gap="new discriminating query")
            await scheduler.wait([])
            assert scheduler.convergence_reason() is None
        assert scheduler.round_index == 4
        assert len(scheduler.unique_evidence) == 4
    finally:
        await scheduler.close()


async def test_cached_listing_with_unread_source_is_not_a_dead_end():
    registry = source_registry()

    class Model:
        read_source = False

        async def chat(self, messages, tools=None):
            outputs = [m for m in messages if m["role"] == "tool"]
            if not outputs:
                return response(name="ListCodeFiles", arguments={"app_name": "checkout"})
            names = {t["function"]["name"] for t in tools or []}
            if (
                self.read_source
                and "GetSourceCode" in names
                and not any("SYNTHETIC_OBSERVED_CODE" in m["content"] for m in outputs)
            ):
                return response(
                    name="GetSourceCode",
                    arguments={"app_name": "checkout", "file_path": "lib/handler.go"},
                )
            return response(receipt("completed" if self.read_source else "partial"))

    model = Model()
    scheduler = Scheduler(model, registry, None, policy=DelegationPolicy())
    try:
        scheduler.spawn(
            AgentSpec(
                name="code",
                expert_id="source_code",
                system_prompt="s",
                tools=registry.names(),
                output_format="task_json",
            ),
            source_task(),
        )
        await scheduler.wait([])
        scheduler.assign("code", source_task(), evidence_gap="still missing statements")
        await scheduler.wait([])
        assert not scheduler.last_round_gained
        model.read_source = True
        scheduler.assign("code", source_task(), evidence_gap="read the discovered file")
        await scheduler.wait([])
        assert scheduler.last_round_gained
        scheduler.assign("code", source_task(), evidence_gap="cached reread")
        await scheduler.wait([])
        assert not scheduler.last_round_gained and scheduler.plan_already_observed(source_task())
        with pytest.raises(ToolRejected, match="repeated_evidence_plan"):
            scheduler.assign("code", source_task(), evidence_gap="no further unread files")
    finally:
        await scheduler.close()


def test_161_character_source_does_not_trigger_a_model_repair_or_lose_text():
    data = json.loads(receipt())
    data["critical_findings"] = [
        {
            "mechanism": "观测",
            "source": "s" * 161,
            "quote": "actual",
            "assessment": "uncertain",
            "uncertainty": "未核实运行路径",
        }
    ]
    parsed = TaskResponse.model_validate(data)
    assert parsed.critical_findings[0].source == data["critical_findings"][0]["source"]


async def test_end_to_end_mock_recovers_partial_timeout_then_reads_known_source(tmp_path):
    class SourceRecoveryMockEnvironment(MockEnvironment):
        is_static = True
        query = "合成源码恢复回归，不代表真实故障"
        context = "只读合成环境checkout，不提供标准答案"

        def registry(self):
            return source_registry()

    class RecoveryMockModel:
        async def chat(self, messages, tools=None):
            if "你是微服务诊断 Master" in messages[0]["content"]:
                state = next(
                    json.loads(m["content"].split("\n", 1)[1])
                    for m in messages
                    if (m.get("content") or "").startswith("当前诊断工作状态")
                )
                if not state["agents"]:
                    return response(
                        name="spawn_agent",
                        arguments={
                            "name": "code",
                            "expert_id": "source_code",
                            "task": "discovery_timeout_mock",
                            "skills": ["diagnostic-evidence"],
                            "evidence_request": source_task().evidence_request,
                        },
                    )
                if not state["scheduling"]["round_closed"]:
                    return response(name="wait_agents")
                phase = state["feedback_phase"]
                if phase == "review":
                    target = state["review_requirements"][0]
                    failed = target["state"] != "completed"
                    return response(
                        name="submit_feedback",
                        arguments={
                            "agent_id": "code",
                            "status": "EXECUTION_FAILED" if failed else "SUPPORTED",
                            "reflection": "只核对合成执行返回",
                            "replanning": "恢复已返回文件清单并读取语句"
                            if failed
                            else "提交合成报告",
                            "review": {
                                "citations": [
                                    {"evidence_ref": c["evidence_ref"]}
                                    for c in target["audit"]["tool_evidence"]
                                    if c["quality"] == "available"
                                ],
                                "candidate_comparison": "合成文件已发现或已读取，不认证真实因果",
                                "gap_status": "needs_followup" if failed else "answered",
                            },
                        },
                    )
                if phase == "action":
                    partial = next(
                        e
                        for e in state["decision_evidence"]
                        if e.get("source_kind") == "partial_tool_evidence"
                    )
                    assert partial["partial_evidence"] and state["scheduling"]["last_round_gained"]
                    path = partial["pending_source_reads"][0]
                    request = {
                        **source_task().evidence_request,
                        "checks": [
                            {
                                "tool": "GetSourceCode",
                                "arguments": {
                                    "app_name": path["app_name"],
                                    "file_path": path["file_path"],
                                },
                                "target": "已发现文件正文",
                            }
                        ],
                    }
                    parent = next(
                        f for f in state["feedback_actions"] if f["action_state"] == "pending"
                    )
                    return response(
                        name="assign_task",
                        arguments={
                            "agent_id": "code",
                            "feedback_id": parent["feedback_id"],
                            "task": "read_after_timeout_mock",
                            "evidence_request": request,
                        },
                    )
                assert phase == "report"
                return response(
                    name="finish_diagnosis",
                    arguments={
                        "component": "app/checkout",
                        "fault_type": "unknown",
                        "summary": "合成恢复链路完成，未认证真实根因",
                        "evidence": ["已读取合成源码"],
                        "recommendations": [],
                    },
                )
            outputs = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            first_attempt = any(m.get("content") == "discovery_timeout_mock" for m in messages)
            if first_attempt:
                if not outputs:
                    return response(name="ListCodeFiles", arguments={"app_name": "checkout"})
                await asyncio.sleep(10)
            if not outputs:
                request = next(
                    json.loads(m["content"].split("\n", 1)[1])
                    for m in messages
                    if (m.get("content") or "").startswith("当前证据任务")
                )
                return response(name="GetSourceCode", arguments=request["checks"][0]["arguments"])
            return response(receipt(text=outputs[-1]["data"]))

    service = DiagnosisService(tmp_path / "recovery.sqlite3")
    row = await service.run(
        RecoveryMockModel(),
        SourceRecoveryMockEnvironment(),
        RunConfig(mode="feedback", timeout=5, worker_timeout=0.25),
    )
    assert row["status"] == "completed" and row["report"]["fault_type"] == "unknown"
    assert row["task_attempts"][0]["observation"]["error"] == "worker_timeout"
    assert row["task_attempts"][0]["observation"]["partial_evidence"]
    assert row["task_attempts"][1]["observation"]["task_response"]["task_completion"] == "completed"
    assert len(row["feedback"]) == 2 and row["metrics"]["agents_created"] == 1
    # 服务级Mock只验证协议和实际返回；自动评分在CLI层，不把completed标成正确。
