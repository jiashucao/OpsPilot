"""离线重放真实历史请求，比较字符量；不请求模型，不计算或伪造 Token 用量。"""

import argparse
import json
from copy import deepcopy
from types import SimpleNamespace

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.context import compact, excerpt
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.master import Master
from opspilot.persistence.events import SQLiteEventStore


def measure(db, session_id):
    master = Master(MockModel(), MockEnvironment(), None)
    calls = {}
    measures = []
    for event in SQLiteEventStore(db).session_events(session_id):
        data, name = event["data"], event["agent_name"]
        if name == "master" and event["kind"] == "llm_requested":
            old = data["messages"]
            projected = deepcopy(old)
            # 将历史工具输出投影到当前的有界输出契约；不改变原始归档。
            tools = {}
            for message in projected:
                for call in message.get("tool_calls", []):
                    tools[call["id"]] = call["function"]["name"]
                if message["role"] != "tool":
                    continue
                tool = tools.get(message["tool_call_id"])
                result = json.loads(message["content"])
                if not result.get("ok"):
                    continue
                if tool == "wait_agents":
                    result["data"] = {
                        key: {**(value or {}), "answer": excerpt((value or {}).get("answer"), 800)}
                        for key, value in result["data"].items()
                    }
                elif tool == "list_agents":
                    result["data"] = master.working_state()
                elif tool == "submit_feedback":
                    result["data"] = {"recorded": True}
                message["content"] = json.dumps(result, ensure_ascii=False)
            new = compact(projected, 24000, state=master.working_state(), recent_blocks=1)
            measures.append(
                {
                    "step": event["step"],
                    "before_chars": len(json.dumps(old, ensure_ascii=False)),
                    "after_chars": len(json.dumps(new, ensure_ascii=False)) if new else None,
                }
            )
        if event["kind"] == "tool_requested":
            calls[(event["run_id"], data["call_id"])] = data
        if event["kind"] == "tool_finished":
            request = calls.get((event["run_id"], data["call_id"]))
            if not request or not data["result"].get("ok"):
                continue
            args = json.loads(request["arguments"])
            tool = request["name"]
            if name == "master" and tool == "spawn_agent":
                master.scheduler.workers[args["name"]] = SimpleNamespace(
                    spec=SimpleNamespace(tools=args["tools"], output_format="text"),
                    hypothesis=args.get("hypothesis", ""),
                    expectation=args.get("expectation", ""),
                    result=None,
                )
            elif name == "master" and tool == "assign_task":
                worker = master.scheduler.workers[args["agent_id"]]
                worker.hypothesis, worker.expectation, worker.result = (
                    args.get("hypothesis", ""),
                    args.get("expectation", ""),
                    None,
                )
            elif name == "master" and tool == "submit_feedback":
                worker = master.scheduler.workers[args["agent_id"]]
                master.feedback.history.append(
                    {
                        **args,
                        "hypothesis": worker.hypothesis,
                        "observation": deepcopy(worker.result) or {},
                    }
                )
            elif name != "master":
                master.scheduler.evidence.append(
                    {"agent_id": name, "run_id": event["run_id"], **data}
                )
        if name != "master" and name in master.scheduler.workers:
            worker = master.scheduler.workers[name]
            if event["kind"] == "llm_responded" and data.get("finish_reason") == "stop":
                worker.result = {
                    "state": "completed",
                    "run_id": event["run_id"],
                    "answer": data["message"].get("content"),
                }
    return {
        "session_id": session_id,
        "requests": measures,
        "before_chars": sum(m["before_chars"] for m in measures),
        "after_chars": sum(m["after_chars"] for m in measures if m["after_chars"] is not None),
        "overflow_requests": sum(m["after_chars"] is None for m in measures),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session_id", nargs="+")
    parser.add_argument("--db", default="results/opspilot.sqlite3")
    args = parser.parse_args()
    print(
        json.dumps([measure(args.db, sid) for sid in args.session_id], ensure_ascii=False, indent=2)
    )
