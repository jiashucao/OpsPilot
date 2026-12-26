"""只读回放固定历史动作中的读取交付/调用解码，不预测新决策、Token或评分。"""

import argparse
import asyncio
import hashlib
import json
import sqlite3
from collections import defaultdict
from copy import deepcopy
from pathlib import Path

import jsonschema
from openai.types.chat import ChatCompletionMessage

from opspilot.environments.mock import MockEnvironment
from opspilot.feedback.review import collect_calls
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.execution import AgentExecution
from opspilot.harness.llm.models import LLMResponse
from opspilot.harness.runtime import AgentRuntime
from opspilot.orchestration.master import Master
from scripts.regress_scheduling_recovery import registry_from


async def regress(path):
    path = path.resolve()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    sessions = []
    try:
        for (sid,) in db.execute("SELECT id FROM sessions ORDER BY created"):
            rows = [
                (i, r, a, st, k, json.loads(d))
                for i, r, a, st, k, d in db.execute(
                    "SELECT id,run_id,agent_name,step,kind,data FROM agent_events "
                    "WHERE json_extract(data,'$.session_id')=? ORDER BY id",
                    (sid,),
                )
            ]
            finishes = {
                (r, st, d["call_id"]): d["result"]
                for _, r, _, st, k, d in rows
                if k == "tool_finished"
            }
            master = Master(None, MockEnvironment(), None)
            history = defaultdict(list)
            read_probes = []
            for eid, run, actor, step, kind, data in rows:
                if actor != "master":
                    history[run].append({"kind": kind, "step": step, "data": data})
                    if kind == "tool_finished":
                        master.scheduler.observations[run] = {
                            "tool_calls": collect_calls(run, history[run])
                        }
                    continue
                if kind != "tool_requested":
                    continue
                name = data["name"]
                original = finishes.get((run, step, data["call_id"]), {})
                if name == "submit_feedback" and original.get("ok"):
                    # 原轨迹已经成功入账的反馈释放读取；不伪造新反馈/决策。
                    master._read_requires_review = False
                if name == "wait_agents" and original.get("ok"):
                    saved = deepcopy(original["data"])

                    async def recorded_wait(_ids, saved=saved):
                        return deepcopy(saved)

                    master.scheduler.wait = recorded_wait
                    result = await master.registry.execute(
                        "wait_agents", data["arguments"], master.registry.names(), 1
                    )
                    assert result["ok"]
                if name != "read_observation":
                    continue
                args = json.loads(data["arguments"])
                old = original.get("data") or {}
                probe = {
                    "event_id": eid,
                    "run_id": args["run_id"],
                    "old_already_delivered": bool(old.get("already_delivered")),
                }
                if master._read_requires_review:
                    assert "read_observation" not in master.available_tools()
                    probe["blocked_until_progress"] = True
                else:
                    result = await master.registry.execute(
                        "read_observation", data["arguments"], master.registry.names(), 1
                    )
                    current = result.get("data") or {}
                    probe.update(
                        blocked_until_progress=False,
                        error=result.get("error"),
                        delivered_chars=len(current.get("excerpt") or ""),
                        advanced_over_delivered=bool(current.get("advanced_over_delivered")),
                        already_delivered=bool(current.get("already_delivered")),
                        delivered_offset=current.get("offset"),
                    )
                read_probes.append(probe)

            registry = registry_from(rows)

            async def validate_only(name, arguments, allowed, *args, registry=registry, **kwargs):
                if name not in allowed:
                    return {"ok": False, "error": "tool_not_allowed"}
                jsonschema.validate(json.loads(arguments), registry._tools[name].input_schema)
                return {"ok": False, "error": "offline_not_executed"}

            registry.execute = validate_only
            starts, requests, prior_events = {}, {}, defaultdict(list)
            text_probes = []
            for eid, run, actor, step, kind, data in rows:
                if actor == "master":
                    continue
                if kind == "run_started":
                    starts[run] = data
                if kind == "llm_requested":
                    requests[(run, step)] = data
                if kind == "llm_responded":
                    message = data.get("message") or {}
                    content = message.get("content") or ""
                    if not message.get("tool_calls") and "<｜｜DSML｜｜ calls>" in content:
                        try:
                            json.loads(content)
                        except ValueError:
                            pass
                        else:
                            continue  # JSON中的引用不是待执行调用。
                        start = starts[run]
                        spec = AgentSpec.model_validate(start["agent_spec"])
                        spec = spec.model_copy(
                            update={"tools": tuple(n for n in spec.tools if n in registry.names())}
                        )

                        class RecordedModel:
                            async def chat(self, messages, tools=None, message=message, data=data):
                                return LLMResponse(
                                    ChatCompletionMessage.model_validate(message),
                                    None,
                                    data["finish_reason"],
                                )

                        execution = AgentExecution(
                            AgentRuntime(RecordedModel(), registry),
                            spec,
                            AgentTask.model_validate(start["task"]),
                        )
                        execution.run_id, execution.step = run, step
                        # 用此前真正请求的工具记录恢复尝试状态，不补造未执行查询。
                        pending = {}
                        for event in prior_events[run]:
                            d = event["data"]
                            key = (event["step"], d.get("call_id"))
                            if event["kind"] == "tool_requested":
                                pending[key] = d
                            if event["kind"] == "tool_finished" and key in pending:
                                requested = pending[key]
                                execution.attempted_checks.update(
                                    execution.matching_checks(
                                        requested["name"], requested["arguments"]
                                    )
                                )
                        original = requests[(run, step)]
                        state = {
                            "available": tuple(original["available_tools"]),
                            "repairing": False,
                            "closing": False,
                        }
                        result = await execution.model(state)
                        assert result["next"] == "tools"
                        decoded = result["response"].message.tool_calls
                        await execution.tools(result)
                        outcomes = [e.data for e in execution.events if e.kind == "tool_finished"]
                        assert not any(
                            e.kind == "receipt_validation_failed" for e in execution.events
                        )
                        text_probes.append(
                            {
                                "event_id": eid,
                                "agent": actor,
                                "decoded_calls": [
                                    {
                                        "name": c.function.name,
                                        "arguments": json.loads(c.function.arguments),
                                    }
                                    for c in decoded
                                ],
                                "next_node": result["next"],
                                "scope_outcomes": [
                                    {"tool": o["name"], "error": o["result"].get("error")}
                                    for o in outcomes
                                ],
                                "real_execution": False,
                            }
                        )
                prior_events[run].append({"kind": kind, "step": step, "data": data})
            assert text_probes
            sessions.append(
                {
                    "session_id": sid,
                    "read_probes": read_probes,
                    "read_requests": len(read_probes),
                    "old_duplicate_replies": sum(p["old_already_delivered"] for p in read_probes),
                    "blocked_fixed_trace_reads": sum(
                        p["blocked_until_progress"] for p in read_probes
                    ),
                    "automatically_advanced_reads": sum(
                        p.get("advanced_over_delivered", False) for p in read_probes
                    ),
                    "text_call_probes": text_probes,
                }
            )
    finally:
        db.close()
    after = hashlib.sha256(path.read_bytes()).hexdigest()
    assert before == after
    return {
        "database": str(path),
        "sha256_before": before,
        "sha256_after": after,
        "source_unchanged": True,
        "sessions": sessions,
        "real_calls": 0,
        "scope": "固定旧读取动作的交付对照及四次原始DSML响应的运行时路由回放；只恢复当时已有观测/参数，诊断处理器不执行，不生成报告/评分，不预测真实新轨迹或Token降幅。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("拒绝覆盖已有输出")
    result = asyncio.run(regress(args.database))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(
        json.dumps({"sessions": len(result["sessions"]), "source_unchanged": True, "real_calls": 0})
    )


if __name__ == "__main__":
    main()
