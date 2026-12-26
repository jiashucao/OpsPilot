"""只读回放已记录派发和回执；不重放诊断工具、不调用模型、不重评分。"""

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from opspilot.harness.agent import TaskResponse
from opspilot.orchestration.investigation import EvidenceRequest, validate_request
from opspilot.orchestration.master import Assign, Spawn


def replay(path):
    path = Path(path).resolve()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as connection:
        events = [
            (run, actor, kind, json.loads(data), ts)
            for run, actor, kind, data, ts in connection.execute(
                "SELECT run_id,agent_name,kind,data,timestamp FROM agent_events ORDER BY id"
            )
        ]
    names = {
        tool["function"]["name"]
        for _, actor, kind, data, _ in events
        if actor != "master" and kind == "llm_requested"
        for tool in data.get("tool_schemas") or []
    }
    for _, actor, kind, data, _ in events:
        if actor != "master" and kind == "run_started":
            names.update(data.get("agent_spec", {}).get("tools", []))
        if (
            kind == "tool_finished"
            and data.get("name") == "inspect_diagnostic_tools"
            and data["result"].get("ok")
        ):
            names.update(
                tool["function"]["name"]
                for tool in data["result"].get("data", {}).get("schemas", [])
            )
    registry = SimpleNamespace(names=lambda: tuple(names))
    pending, experts, dispatches, receipts = {}, {}, [], []
    for run, actor, kind, data, timestamp in events:
        if kind == "tool_requested":
            pending[run, data["call_id"]] = data
        if actor == "master" and kind == "tool_finished":
            call = pending.get((run, data["call_id"]))
            if not call or call["name"] not in {"spawn_agent", "assign_task"}:
                continue
            values = json.loads(call["arguments"])
            if call["name"] == "spawn_agent" and data["result"].get("ok"):
                experts[values["name"]] = values["expert_id"]
            try:
                args = (Spawn if call["name"] == "spawn_agent" else Assign).model_validate(values)
                expert = args.expert_id if isinstance(args, Spawn) else experts[args.agent_id]
                request = args.evidence_request or EvidenceRequest(
                    missing_evidence=(args.evidence_gap or args.task)[:300]
                )
                validate_request(request, expert, registry)
                outcome, details = "accepted_goal", None
            except (ValueError, KeyError) as error:
                outcome = getattr(error, "code", "invalid_arguments")
                details = (
                    [
                        {"field": ".".join(map(str, item["loc"])), "type": item["type"]}
                        for item in error.errors(include_input=False)[:5]
                    ]
                    if hasattr(error, "errors")
                    else None
                )
            dispatches.append(
                {
                    "timestamp": timestamp,
                    "tool": call["name"],
                    "old_ok": bool(data["result"].get("ok")),
                    "old_error": data["result"].get("error"),
                    "new_validation": outcome,
                    "details": details,
                }
            )
        if actor != "master" and kind == "llm_responded":
            message = data.get("message", {})
            if (
                data.get("finish_reason") != "stop"
                or message.get("tool_calls")
                or not message.get("content")
            ):
                continue
            content = message["content"]
            try:
                TaskResponse.model_validate_json(content)
                old_valid = True
            except ValueError:
                old_valid = False
            try:
                TaskResponse.from_answer(content)
                new_valid = True
            except ValueError:
                new_valid = False
            receipts.append(
                {
                    "timestamp": timestamp,
                    "agent": actor,
                    "old_valid": old_valid,
                    "new_valid": new_valid,
                }
            )
    after = hashlib.sha256(path.read_bytes()).hexdigest()
    return {
        "source_db": str(path),
        "source_sha256_before": before,
        "source_sha256_after": after,
        "source_unchanged": before == after,
        "dispatches": dispatches,
        "receipts": receipts,
        "summary": {
            "dispatches": len(dispatches),
            "old_rejected": sum(not d["old_ok"] for d in dispatches),
            "new_validation": dict(Counter(d["new_validation"] for d in dispatches)),
            "previously_rejected_now_valid": sum(
                not d["old_ok"] and d["new_validation"] == "accepted_goal" for d in dispatches
            ),
            "receipts": len(receipts),
            "old_valid_receipts": sum(r["old_valid"] for r in receipts),
            "new_valid_receipts": sum(r["new_valid"] for r in receipts),
        },
        "limits": "仅验证历史输入在新协议下的可接受性；不代表新模型轨迹、真实Token节省、准确率或端到端成功。",
    }


async def replay_source(path, agent_name="code-checkout-r2"):
    """把历史源码专家响应交给当前Runtime，工具处理器仅查历史成功返回。"""
    from openai.types.chat import ChatCompletionMessage
    from pydantic import BaseModel, ConfigDict

    from opspilot.harness.agent import AgentSpec, AgentTask
    from opspilot.harness.llm.models import LLMResponse
    from opspilot.harness.runtime import AgentRuntime
    from opspilot.harness.tools import Tool, ToolRegistry

    path = Path(path).resolve()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as connection:
        rows = [
            (kind, json.loads(data))
            for kind, data in connection.execute(
                "SELECT kind,data FROM agent_events WHERE agent_name=? ORDER BY id", (agent_name,)
            )
        ]
        all_rows = [
            (kind, json.loads(data))
            for kind, data in connection.execute("SELECT kind,data FROM agent_events ORDER BY id")
        ]
    started = next(d for k, d in rows if k == "run_started" and "agent_spec" in d)
    schemas = {
        t["function"]["name"]: t["function"]
        for k, d in all_rows
        if k == "llm_requested"
        for t in d.get("tool_schemas") or []
    }
    for kind, data in all_rows:
        if (
            kind == "tool_finished"
            and data.get("name") == "inspect_diagnostic_tools"
            and data["result"].get("ok")
        ):
            schemas.update(
                {
                    t["function"]["name"]: t["function"]
                    for t in data["result"].get("data", {}).get("schemas", [])
                }
            )
    requests, saved = {}, {}
    for kind, data in rows:
        if kind == "tool_requested":
            requests[data["call_id"]] = data
        elif kind == "tool_finished" and data["result"].get("ok"):
            request = requests[data["call_id"]]
            key = (request["name"], json.dumps(json.loads(request["arguments"]), sort_keys=True))
            saved[key] = data["result"]["data"]

    class Arguments(BaseModel):
        model_config = ConfigDict(extra="allow")

    registry = ToolRegistry()
    registry.cache_enabled = True
    for name in started["agent_spec"]["tools"]:

        async def recorded(arguments, name=name):
            key = (name, json.dumps(arguments.model_dump(), sort_keys=True))
            if key not in saved:
                raise ValueError("No recorded successful observation; external execution forbidden")
            return saved[key]

        registry.register(
            Tool(
                name, "历史只读返回", Arguments, recorded, input_schema=schemas[name]["parameters"]
            )
        )
    responses = iter(d for k, d in rows if k == "llm_responded")

    class RecordedModel:
        calls = 0

        async def chat(self, messages, tools=None):
            self.calls += 1
            data = next(responses)
            return LLMResponse(
                ChatCompletionMessage.model_validate(data["message"]), None, data["finish_reason"]
            )

    model = RecordedModel()
    task = AgentTask.model_validate(started["task"])
    task.evidence_request["execution_policy"] = "goal"
    result = await AgentRuntime(model, registry).run(
        AgentSpec.model_validate(started["agent_spec"]), task
    )
    body = json.loads(result.answer) if result.answer else None
    return {
        "state": result.state,
        "error": result.error,
        "recorded_responses_consumed": model.calls,
        "receipt_completion": (body or {}).get("task_completion"),
        "successful_source_reads": sum(
            e.kind == "tool_finished"
            and e.data.get("name") == "GetSourceCode"
            and e.data["result"].get("ok", False)
            for e in result.events
        ),
        "evidence_task_incomplete": sum(
            e.kind == "evidence_task_incomplete" for e in result.events
        ),
        "receipt_repair_requests": sum(
            e.kind == "llm_requested" and e.data.get("phase") == "receipt_repair"
            for e in result.events
        ),
        "source_unchanged": before == hashlib.sha256(path.read_bytes()).hexdigest(),
        "live_model_calls": 0,
        "live_diagnostic_calls": 0,
        "limits": "固定历史响应/成功观测在新Runtime下的离线回归；不是新诊断或真实模型效果预测。",
    }


if __name__ == "__main__":
    import asyncio

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--source-agent", help="可选：固定历史响应的源码Runtime回归")
    args = parser.parse_args()
    result = replay(args.db)
    if args.source_agent:
        result["source_runtime"] = asyncio.run(replay_source(args.db, args.source_agent))
    print(json.dumps(result, ensure_ascii=False, indent=2))
