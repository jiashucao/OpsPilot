"""只读回放已暂停的单例：不调用模型、环境工具，不重诊断或改历史评分。"""

import argparse
import asyncio
import hashlib
import json
import sqlite3
from collections import Counter
from copy import deepcopy
from pathlib import Path

from openai.types.chat import ChatCompletionMessage

from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.context import prepare_context
from opspilot.harness.execution import AgentExecution
from opspilot.harness.focus import QueryFocus
from opspilot.harness.llm.models import LLMResponse
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.tools import ToolRegistry
from opspilot.orchestration.reads import incremental_read
from opspilot.orchestration.state import project_state


def state_from(messages):
    for message in messages:
        content = message.get("content") or ""
        if content.startswith("当前诊断工作状态"):
            return json.loads(content.split("\n", 1)[1])
    return {}


async def regress(database):
    database = database.resolve()
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    connection.execute("BEGIN")
    sessions = []
    try:
        for sid, status, raw in connection.execute(
            "SELECT id,status,payload FROM sessions ORDER BY created"
        ):
            payload = json.loads(raw)
            rows = [
                (eid, actor, kind, json.loads(data))
                for eid, actor, kind, data in connection.execute(
                    "SELECT id,agent_name,kind,data FROM agent_events WHERE json_extract(data,'$.session_id')=? ORDER BY id",
                    (sid,),
                )
            ]
            history, prefix, pending, cache = [], None, {}, {}
            focus, worker_requests = {}, {}
            counts = Counter()
            reads, scope, continuations = [], [], []
            latest_tools = []
            for eid, actor, kind, data in rows:
                if actor != "master":
                    if kind == "run_started":
                        focus[actor] = QueryFocus(AgentTask.model_validate(data["task"]))
                    if kind == "tool_requested":
                        worker_requests[(actor, data["call_id"])] = data
                    if kind == "tool_finished":
                        request = worker_requests.get((actor, data["call_id"]), {})
                        arguments = json.loads(request.get("arguments", "{}"))
                        if actor not in focus or not isinstance(arguments, dict):
                            continue
                        allowed = focus[actor].allows(arguments)
                        scope.append(
                            {
                                "event_id": eid,
                                "agent": actor,
                                "tool": data["name"],
                                "target": focus[actor].target(arguments),
                                "allowed_by_initial_scope": allowed,
                            }
                        )
                        if allowed and data["result"].get("ok"):
                            focus[actor].observed(arguments)
                    continue
                if kind == "llm_requested":
                    if prefix is None:
                        prefix = [
                            deepcopy(m)
                            for m in data["messages"]
                            if not (m.get("content") or "").startswith("当前诊断工作状态")
                        ]
                    sent, _ = prepare_context(
                        prefix + history,
                        24000,
                        state=project_state(state_from(data["messages"])),
                        recent_blocks=1,
                    )
                    actual = {
                        m.get("tool_call_id"): m.get("content") for m in sent if m["role"] == "tool"
                    }
                    for tool in latest_tools:
                        assert json.loads(actual[tool["call_id"]]) == tool["result"]
                        counts["latest_tool_results_intact"] += 1
                    counts["master_requests_replayed"] += 1
                    latest_tools = []
                elif kind == "tool_requested":
                    pending[data["call_id"]] = data
                elif kind == "tool_finished":
                    latest_tools.append(data)
                    history.append(
                        {
                            "role": "tool",
                            "tool_call_id": data["call_id"],
                            "content": json.dumps(data["result"], ensure_ascii=False),
                        }
                    )
                    if data["name"] == "read_observation" and data["result"].get("ok"):
                        args = json.loads(pending[data["call_id"]]["arguments"])
                        key = (
                            args["run_id"],
                            args.get("tool_name"),
                            (args.get("query") or "").casefold(),
                            args.get("offset", 0),
                            args.get("limit", 1500),
                        )
                        original = data["result"]["data"]
                        current = incremental_read(original, key, cache)
                        if current["excerpt"]:
                            offset = current["offset"] - original["offset"]
                            assert current["excerpt"] == original["excerpt"][offset:]
                        cache[key] = deepcopy(original)
                        counts["recorded_read_excerpt_chars"] += len(original["excerpt"])
                        counts["incremental_read_excerpt_chars"] += len(current["excerpt"])
                        reads.append(
                            {
                                "event_id": eid,
                                "already_delivered": current.get("already_delivered", False),
                                "original_chars": len(original["excerpt"]),
                                "new_chars": len(current["excerpt"]),
                                "next_offset": current["next_offset"],
                            }
                        )
                elif kind == "llm_responded":
                    history.append(deepcopy(data["message"]))
                    if not data["message"].get("tool_calls"):
                        execution = AgentExecution(
                            AgentRuntime(
                                None,
                                ToolRegistry(),
                                terminal_required=True,
                                continuation_provider=lambda: (
                                    "review阶段未完成：提交submit_feedback，不以普通文字退出。"
                                ),
                            ),
                            AgentSpec(name="master", system_prompt="离线协议回放"),
                            AgentTask(description=payload["query"]),
                        )
                        response = LLMResponse(
                            ChatCompletionMessage.model_validate(data["message"]),
                            None,
                            data["finish_reason"],
                        )
                        verdict = await execution.receipt(
                            {"response": response, "repairing": False}
                        )
                        assert verdict["next"] == "prepare" and "result" not in verdict
                        continuations.append(
                            {
                                "recorded_event_id": eid,
                                "new_next": verdict["next"],
                                "completed": False,
                            }
                        )
            sessions.append(
                {
                    "session_id": sid,
                    "recorded_status": status,
                    "recorded_error": payload.get("error"),
                    "recorded_metrics": payload["metrics"],
                    "counters": dict(counts),
                    "read_delivery_probes": reads,
                    "plaintext_exit_probes": continuations,
                    "initial_scope_probes": scope,
                    "initial_scope_expansions_deferred": sum(
                        not s["allowed_by_initial_scope"] for s in scope
                    ),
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
        "sessions": sessions,
        "scope": "机械回放旧动作的协议兼容性；被延续/延后的动作不是新模型决策，不代表真实报告成功、正确率或Token降幅。旧初查无checks，不补造计划。",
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
    with args.output.open("x") as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(
        json.dumps({"sessions": len(result["sessions"]), "source_unchanged": True, "real_calls": 0})
    )


if __name__ == "__main__":
    main()
