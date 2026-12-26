"""只读重放既有事件验证证据入账/调度准入/源码权限，不调用模型或环境工具。"""

import argparse
import asyncio
import hashlib
import json
import sqlite3
from copy import deepcopy
from pathlib import Path

import jsonschema
from pydantic import BaseModel, ConfigDict

from opspilot.harness.agent import AgentEvent, AgentSpec, AgentTask, TaskResponse
from opspilot.harness.evidence import decision_evidence
from opspilot.harness.execution import AgentExecution
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.tools import Tool, ToolRegistry
from opspilot.orchestration.experts import EXPERT_BY_ID
from opspilot.orchestration.investigation import EvidenceRequest, validate_request
from opspilot.orchestration.policy import DelegationPolicy
from opspilot.orchestration.scheduler import Scheduler, Worker


class RecordedArguments(BaseModel):
    # 回放只保留当时参数，不编造Pydantic接口；类型约束使用当时记录的JSON Schema。
    model_config = ConfigDict(extra="allow")


async def forbidden_handler(_):
    raise AssertionError("Offline regression must never execute a diagnostic tool")


def registry_from(rows):
    definitions = {}
    for _, _, _, _, kind, data in rows:
        values = list(data.get("tool_schemas") or [])
        if kind == "tool_finished" and data.get("name") == "inspect_diagnostic_tools":
            values += data.get("result", {}).get("data", {}).get("schemas", [])
        if kind == "llm_requested":
            for message in data.get("messages", []):
                content = message.get("content") or ""
                if content.startswith("当前诊断工作状态"):
                    state = json.loads(content.split("\n", 1)[1])
                    values += [v["schema"] for v in state.get("diagnostic_schemas", {}).values()]
        for item in values:
            function = item.get("function", {})
            if "name" in function and "parameters" in function:
                definitions[function["name"]] = deepcopy(function)
    registry = ToolRegistry()
    for name, definition in definitions.items():
        registry.register(
            Tool(
                name,
                definition.get("description") or name,
                RecordedArguments,
                forbidden_handler,
                input_schema=definition["parameters"],
            )
        )
    registry.cache_enabled = True
    return registry


async def regress(database):
    database = database.resolve()
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    connection.execute("BEGIN")
    summaries = []
    try:
        for sid, status, raw in connection.execute(
            "SELECT id,status,payload FROM sessions ORDER BY created"
        ):
            if status == "running":
                continue
            payload = json.loads(raw)
            rows = [
                (eid, run, actor, step, kind, json.loads(value))
                for eid, run, actor, step, kind, value in connection.execute(
                    "SELECT id,run_id,agent_name,step,kind,data FROM agent_events WHERE json_extract(data,'$.session_id')=? ORDER BY id",
                    (sid,),
                )
            ]
            registry = registry_from(rows)
            scheduler = Scheduler(None, registry, None, policy=DelegationPolicy())
            by_run = {}
            for eid, run, actor, step, kind, data in rows:
                if actor != "master":
                    by_run.setdefault(run, []).append(
                        (eid, AgentEvent(run, actor, kind, step, data))
                    )
            attempts, source_probes, format_probes = [], [], []
            for attempt in payload.get("task_attempts", []):
                original = attempt.get("observation") or {}
                history = by_run.get(original.get("run_id"), [])
                if not history:
                    continue
                events = [e for _, e in history]
                started = next(e for e in events if e.kind == "run_started")
                spec = AgentSpec.model_validate(started.data["agent_spec"])
                missing = set(spec.tools) - set(registry.names())
                # 未记录的闲置工具不补造接口；回放权限只取原白名单的已记录子集。
                spec = spec.model_copy(
                    update={"tools": tuple(n for n in spec.tools if n in registry.names())}
                )
                task = AgentTask.model_validate(started.data["task"])
                worker = Worker(
                    spec,
                    task,
                    attempt.get("hypothesis", ""),
                    attempt.get("expectation", ""),
                    result=deepcopy(original),
                    attempt_id=attempt["attempt_id"],
                )
                count_before = len(scheduler.unique_evidence)
                scheduler.record_observation(worker, events)
                count_after = len(scheduler.unique_evidence)
                recorded = [e for e in scheduler.evidence if e["run_id"] == original["run_id"]]
                successful = [
                    e for e in events if e.kind == "tool_finished" and e.data["result"].get("ok")
                ]
                assert len(recorded) == len(successful)
                expected = {(e.step, e.data["call_id"]): e.data["result"] for e in successful}
                for e in recorded:
                    ref = e["evidence_ref"]
                    assert (
                        e["result"] == expected[(int(ref.split(":", 2)[1]), ref.split(":", 2)[2])]
                    )
                saved = {**deepcopy(attempt), "observation": deepcopy(worker.result)}
                ledger = decision_evidence([saved])
                if successful and not original.get("task_response"):
                    assert (
                        worker.result["partial_evidence"]
                        and ledger[0]["source_kind"] == "partial_tool_evidence"
                    )
                evidence_count = len(scheduler.evidence)
                scheduler.record_observation(worker, events)
                assert len(scheduler.evidence) == evidence_count
                attempts.append(
                    {
                        "agent_id": spec.name,
                        "run_id": original["run_id"],
                        "recorded_state": original.get("state"),
                        "recorded_error": original.get("error"),
                        "successful_results_preserved": len(successful),
                        "unique_before": count_before,
                        "unique_after": count_after,
                        "partial_count": len(worker.result.get("partial_evidence", [])),
                        "unused_tools_without_recorded_schema": sorted(missing),
                    }
                )
                if original.get("error") == "worker_timeout" and count_after > count_before:
                    scheduler.round_index = 2
                    scheduler.round_closed = True
                    scheduler.last_round_gained = True
                    assert scheduler.convergence_reason() is None
                    attempts[-1]["no_false_stop_after_timeout"] = True
                if spec.expert_id == "source_code":
                    execution = AgentExecution(AgentRuntime(None, registry), spec, task)
                    requests = {}
                    for event in events:
                        data = event.data
                        if event.kind == "tool_requested":
                            requests[(event.step, data["call_id"])] = json.loads(data["arguments"])
                        if event.kind != "tool_finished":
                            continue
                        args = requests.get((event.step, data["call_id"]), {})
                        found = execution.source_reads.observe(
                            data["name"],
                            args,
                            data["result"],
                            f"{event.run_id}:{event.step}:{data['call_id']}",
                        )
                        if not found:
                            continue
                        execution.attempted_checks = set(
                            range(len((task.evidence_request or {}).get("checks", [])))
                        )
                        state = await execution.prepare({})
                        available = execution.source_reads.available()
                        assert available and set(available).issubset(state["available"])
                        for file in found:
                            arguments = {
                                "app_name": file["app_name"],
                                "file_path": file["file_path"],
                            }
                            assert execution.source_reads.allows(available[0], arguments)
                            jsonschema.validate(
                                arguments, registry._tools[available[0]].input_schema
                            )
                        assert not execution.source_reads.allows(
                            available[0], {"app_name": "other", "file_path": found[0]["file_path"]}
                        )
                        source_probes.append(
                            {
                                "list_event_ref": found[0]["evidence_ref"],
                                "read_tool_available_after_checks": available,
                                "file_paths": [f["file_path"] for f in found],
                                "tool_executed": False,
                            }
                        )
                for eid, event in history:
                    if event.kind != "llm_responded" or event.data.get("message", {}).get(
                        "tool_calls"
                    ):
                        continue
                    content = event.data.get("message", {}).get("content") or ""
                    try:
                        value = json.loads(content)
                        source_lengths = [
                            len(f.get("source", "")) for f in value.get("critical_findings", [])
                        ]
                    except (ValueError, AttributeError):
                        continue
                    if any(160 < n <= 512 for n in source_lengths):
                        parsed = TaskResponse.from_answer(content)
                        assert [f.source for f in parsed.critical_findings] == [
                            f["source"] for f in value["critical_findings"]
                        ]
                        format_probes.append(
                            {
                                "event_id": eid,
                                "source_lengths": source_lengths,
                                "valid_without_model_repair": True,
                            }
                        )
            dispatch_probe = None
            if sid == "bbaa371fc6494d099bfe0aaf6642156e":
                wanted = {}
                for eid, _, actor, _, kind, data in rows:
                    if actor == "master" and kind == "tool_requested" and eid in {317, 321}:
                        wanted[data["name"]] = json.loads(data["arguments"])
                # 实际网络请求ID从成功回执319的call_id反查，避免依赖其它会话事件编号。
                accepted = next(
                    data
                    for eid, _, _, _, kind, data in rows
                    if eid == 319 and kind == "tool_finished"
                )
                net = next(
                    json.loads(data["arguments"])
                    for _, _, actor, _, kind, data in rows
                    if actor == "master"
                    and kind == "tool_requested"
                    and data.get("call_id") == accepted["call_id"]
                )
                source = wanted["spawn_agent"]
                gate = Scheduler(None, registry, None, policy=DelegationPolicy(), concurrency=3)
                gate.round_index, gate.round_closed = 1, True
                net_task = AgentTask(
                    description=net["task"],
                    evidence_request=validate_request(
                        EvidenceRequest.model_validate(net["evidence_request"]),
                        "service_network",
                        registry,
                    ),
                )
                source_task = AgentTask(
                    description=source["task"],
                    evidence_request=validate_request(
                        EvidenceRequest.model_validate(source["evidence_request"]),
                        "source_code",
                        registry,
                    ),
                )
                net_tools = EXPERT_BY_ID["service_network"].available_tools(registry.names())
                gate._admit(
                    net_tools,
                    new=False,
                    evidence_gap=net_task.evidence_request["missing_evidence"],
                    expert_id="service_network",
                    task=net_task,
                )
                future = asyncio.get_running_loop().create_future()
                gate.workers["network"] = Worker(
                    AgentSpec(
                        name="network",
                        expert_id="service_network",
                        system_prompt="offline",
                        tools=net_tools,
                    ),
                    net_task,
                    "",
                    "",
                    future=future,
                )
                try:
                    gate._admit(
                        EXPERT_BY_ID["source_code"].available_tools(registry.names()),
                        new=True,
                        evidence_gap=source_task.evidence_request["missing_evidence"],
                        reuse_reason=source.get("reuse_reason", ""),
                        expert_id="source_code",
                        task=source_task,
                    )
                finally:
                    future.cancel()
                dispatch_probe = {
                    "old_source_rejection_event": 323,
                    "network_and_source_both_admitted": True,
                    "round_index": gate.round_index,
                    "dispatch_count": gate.round_dispatches,
                    "source_results_generated": False,
                }
            summaries.append(
                {
                    "session_id": sid,
                    "recorded_status": status,
                    "attempts": attempts,
                    "source_read_probes": source_probes,
                    "format_probes": format_probes,
                    "dispatch_probe": dispatch_probe,
                    "unique_returned_observations": len(scheduler.unique_evidence),
                }
            )
    finally:
        connection.close()
    after = hashlib.sha256(database.read_bytes()).hexdigest()
    assert before == after
    return {
        "database": str(database),
        "sha256_before": before,
        "sha256_after": after,
        "source_unchanged": True,
        "real_calls": 0,
        "sessions": summaries,
        "scope": "只回放当时已返回数据与公开参数定义；检查新入账/权限/准入，不执行缺失查询、不生成报告或重评分，也不预测真实Token/正确率。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("拒绝覆盖已有输出")

    async def run():
        return [await regress(p) for p in args.database]

    results = asyncio.run(run())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as output:
        json.dump({"databases": results, "real_calls": 0}, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(
        json.dumps(
            {
                "databases": len(results),
                "sessions": sum(len(r["sessions"]) for r in results),
                "real_calls": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
