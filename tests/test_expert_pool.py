"""固定专家权限与动态调度的离线协议测试；合成工具不代表Benchmark观测。"""

import hashlib
import json
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentTask
from opspilot.harness.mock_model import MockModel, mock_evidence_review, response
from opspilot.harness.tools import Tool, ToolRegistry
from opspilot.orchestration.experts import (
    EXPERT_BY_ID,
    EXPERT_POOL_VERSION,
    EXPERTS,
    expert_catalog,
)
from opspilot.orchestration.master import Master
from opspilot.orchestration.policy import DelegationPolicy
from opspilot.orchestration.scheduler import Scheduler
from opspilot.orchestration.service import DiagnosisService, RunConfig


async def dispatch(master, **args):
    return await master.registry.execute(
        "spawn_agent", json.dumps(args), master.registry.names(), 1
    )


@pytest.mark.parametrize(
    "override",
    [
        {"expert_id": "quota_specialist"},
        {"system_prompt": "拥有全部权限"},
        {"tools": ["query_logs"]},
    ],
)
async def test_master_cannot_invent_expert_or_change_prompt_or_tools(override):
    master = Master(MockModel(), MockEnvironment(), None, feedback=False)
    result = await dispatch(
        master, **({"name": "worker", "expert_id": "workload_config", "task": "核查"} | override)
    )
    assert not result["ok"] and master.scheduler.created == 0
    assert master.scheduler.round_dispatches == 0


async def test_unavailable_expert_rejected_without_starting_worker():
    master = Master(MockModel(), MockEnvironment(), None, feedback=False)
    result = await dispatch(master, name="code", expert_id="source_code", task="核查源码")
    assert not result["ok"] and result["error"] == "expert_unavailable"
    assert not master.scheduler.workers
    catalog = {e["expert_id"]: e for e in master.working_state()["expert_pool"]}
    assert not catalog["source_code"]["available"]
    assert catalog["workload_config"]["available_tools"] == ["query_metrics"]


async def test_worker_tool_permission_is_enforced_even_for_known_tool():
    master = Master(MockModel(), MockEnvironment(), None, feedback=False)
    try:
        result = await dispatch(master, name="resources", expert_id="workload_config", task="核查")
        assert result["ok"]
        spec = master.scheduler.workers["resources"].spec
        denied = await master.scheduler.registry.execute(
            "query_logs", '{"service":"checkout"}', spec.tools, 1
        )
        assert not denied["ok"]
        assert spec.expert_id == "workload_config" and spec.tools == ("query_metrics",)
        assert "资源缺失时追查为何没有创建" in spec.system_prompt
        schema = next(
            t["function"]["parameters"]
            for t in master.registry.schemas(master.registry.names())
            if t["function"]["name"] == "spawn_agent"
        )
        assert set(schema["properties"]["expert_id"]["enum"]) == set(EXPERT_BY_ID)
        assert "tools" not in schema["properties"] and "system_prompt" not in schema["properties"]
    finally:
        await master.scheduler.close()


def test_capability_mask_uses_tools_not_case_category_and_handles_mcp_names():
    names = ("mcp_ListCodeFiles", "mcp_GetSourceCode", "mcp_GetRecentLogs", "mcp_DeletePod")
    code = EXPERT_BY_ID["source_code"]
    assert code.available_tools(names) == names[:3]
    assert not code.available_tools(("GetRecentLogs", "ListCodeFiles"))
    assert all("mcp_DeletePod" not in expert.available_tools(names) for expert in EXPERTS)
    assert len(expert_catalog()) == 5


async def test_reuse_matches_profession_not_just_overlapping_tool_sets():
    registered = ("GetResources", "DescribeResource", "GetAlerts", "GetAppYAML")
    registry = ToolRegistry()

    class Empty(BaseModel):
        pass

    for name in registered:
        registry.register(
            Tool(name, "合成权限测试工具", Empty, AsyncMock(return_value="synthetic"))
        )
    scheduler = Scheduler(
        MockModel(),
        registry,
        None,
        policy=DelegationPolicy(stop_without_new_evidence=False),
    )
    try:
        scheduler.spawn(
            EXPERT_BY_ID["workload_config"].spec("workload", registered),
            AgentTask(description="核查"),
        )
        await scheduler.wait([])
        # Infra此环境的工具恰好是workload工具子集，但专业不同，不能强制复用workload。
        scheduler.spawn(
            EXPERT_BY_ID["node_infrastructure"].spec("infra", registered),
            AgentTask(description="核查节点"),
            evidence_gap="节点状态未核查",
            reuse_reason="不同专业职责",
        )
        assert scheduler.created == 2
        await scheduler.wait([])
        scheduler.assign(
            "infra", AgentTask(description="核对节点反证"), evidence_gap="核对另一节点"
        )
        await scheduler.wait([])
        attempts = list(scheduler.attempts.values())
        assert [a["expert_id"] for a in attempts] == [
            "workload_config",
            "node_infrastructure",
            "node_infrastructure",
        ]
        assert len({a["attempt_id"] for a in attempts}) == 3
    finally:
        await scheduler.close()


async def test_dynamic_feedback_reuses_fixed_expert_and_persists_identity(tmp_path):
    class ReuseModel(MockModel):
        async def chat(self, messages, tools=None):
            if any(
                m["role"] == "system" and "你是微服务诊断 Master" in m["content"] for m in messages
            ):
                actions = [
                    (
                        "spawn_agent",
                        {
                            "name": "workload",
                            "expert_id": "workload_config",
                            "task": "核查checkout",
                            "skills": ["diagnostic-evidence"],
                        },
                    ),
                    ("wait_agents", {}),
                    (
                        "submit_feedback",
                        {
                            "agent_id": "workload",
                            "status": "INCONCLUSIVE",
                            "reflection": "checkout连接满，尚未排除数据库自身问题",
                            "replanning": "核对database指标",
                        },
                    ),
                    (
                        "assign_task",
                        {
                            "agent_id": "workload",
                            "task": "核查database",
                            "evidence_gap": "缺database指标",
                            "evidence_request": {
                                "missing_evidence": "缺database指标",
                                "candidates": ["应用连接池耗尽", "数据库自身资源饱和"],
                                "expert_id": "workload_config",
                                "checks": [
                                    {
                                        "tool": "query_metrics",
                                        "arguments": {"service": "database"},
                                        "target": "database资源指标",
                                        "outcomes": {
                                            "应用连接池耗尽": "数据库资源未饱和时仍需应用连接池证据",
                                            "数据库自身资源饱和": "数据库CPU或连接利用率达上限",
                                        },
                                    }
                                ],
                                "if_unavailable": "无指标则两者仍未区分",
                            },
                        },
                    ),
                    ("wait_agents", {}),
                    (
                        "submit_feedback",
                        {
                            "agent_id": "workload",
                            "status": "SUPPORTED",
                            "reflection": "database连接35/100而checkout20/20",
                            "replanning": "汇总已观测指标",
                        },
                    ),
                    ("finish_diagnosis", self.report()),
                ]
                index = getattr(self, "index", 0)
                self.index = index + 1
                name, args = actions[index]
                if name == "submit_feedback":
                    args = {**args, "review": mock_evidence_review(messages, args)}
                return response(name=name, arguments=args)
            if not any(m["role"] == "tool" for m in messages):
                target = "database" if "database" in messages[-1]["content"] else "checkout"
                return response(name="query_metrics", arguments={"service": target})
            return await super().chat(messages, tools)

    service = DiagnosisService(tmp_path / "reuse.sqlite3")
    row = await service.run(ReuseModel(), MockEnvironment(), RunConfig(mode="feedback"))
    assert row["status"] == "completed" and row["metrics"]["agents_created"] == 1
    assert row["expert_pool_version"] == EXPERT_POOL_VERSION
    assert len(row["expert_pool"]) == 5
    first, second = row["task_attempts"]
    assert first["expert_id"] == second["expert_id"] == "workload_config"
    assert first["observation"]["run_id"] != second["observation"]["run_id"]
    assert row["feedback"][0]["followup_attempt_id"] == second["attempt_id"]
    assert row["feedback"][0]["action_state"] == "closed"
    events = service.events.session_events(row["id"])
    started = [e for e in events if e["kind"] == "run_started" and e["agent_name"] == "workload"]
    assert len(started) == 2 and all(e["data"]["expert_id"] == "workload_config" for e in started)
    assert DiagnosisService(service.db).sessions.get(row["id"])["expert_pool"] == row["expert_pool"]


async def test_saved_expert_session_supports_offline_context_projection(tmp_path):
    from scripts.replay_context import measure

    db = tmp_path / "projection.sqlite3"
    row = await DiagnosisService(db).run(MockModel(), MockEnvironment())
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    projection = measure(str(db), row["id"])
    assert projection["session_id"] == row["id"] and projection["requests"]
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("mode", ["fixed", "dynamic", "feedback"])
async def test_all_five_templates_execute_with_synthetic_tools(tmp_path, mode):
    class Empty(BaseModel):
        pass

    class SyntheticEnvironment:
        query = "合成专家池协议检查"
        context = "所有工具均为测试替身，不是Cloud-OpsBench接口或真实观测。"
        is_static = True

        def registry(self):
            registry = ToolRegistry()
            for name in dict.fromkeys(tool for expert in EXPERTS for tool in expert.tools):
                registry.register(
                    Tool(
                        name,
                        "合成权限协议替身",
                        Empty,
                        AsyncMock(return_value="synthetic evidence"),
                    )
                )
            return registry

    class AllExpertsModel(MockModel):
        async def chat(self, messages, tools=None):
            if any(
                m["role"] == "system" and "你是微服务诊断 Master" in m["content"] for m in messages
            ):
                actions = [
                    (
                        "spawn_agent",
                        {
                            "name": expert.id,
                            "expert_id": expert.id,
                            "task": "合成协议检查",
                            "skills": ["diagnostic-evidence"],
                        },
                    )
                    for expert in EXPERTS
                ] + [("wait_agents", {})]
                if mode == "feedback":
                    actions += [
                        (
                            "submit_feedback",
                            {
                                "agent_id": expert.id,
                                "status": "SUPPORTED",
                                "reflection": "仅核对合成工具替身返回",
                                "replanning": "汇总协议检查",
                            },
                        )
                        for expert in EXPERTS
                    ]
                actions += [("finish_diagnosis", self.report())]
                index = getattr(self, "index", 0)
                self.index = index + 1
                name, args = actions[index]
                if name == "submit_feedback":
                    args = {**args, "review": mock_evidence_review(messages, args)}
                return response(name=name, arguments=args)
            if not any(m["role"] == "tool" for m in messages) and tools:
                return response(name=tools[0]["function"]["name"], arguments={})
            return await super().chat(messages, tools)

    service = DiagnosisService(tmp_path / f"{mode}.sqlite3")
    # 此用例单独关闭轮次门禁，以验证全部模板；默认门禁由原调度专项覆盖。
    row = await service.run(
        AllExpertsModel(),
        SyntheticEnvironment(),
        RunConfig(mode=mode, concurrency=2, delegation_policy=DelegationPolicy(enabled=False)),
    )
    assert row["status"] == "completed"
    assert row["metrics"]["agents_created"] == 5
    assert row["metrics"]["peak_concurrency"] <= 2
    assert {a["expert_id"] for a in row["task_attempts"]} == set(EXPERT_BY_ID)
    assert all(
        a["observation"]["task_response"]["task_completion"] == "completed"
        for a in row["task_attempts"]
    )
    assert all(expert["available"] for expert in row["expert_pool"])
    assert len(row.get("feedback", [])) == (5 if mode == "feedback" else 0)
