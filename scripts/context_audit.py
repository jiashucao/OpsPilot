"""离线分析上下文开销；不调用模型，不读取标准答案，不输出消息正文。"""

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from opspilot.evaluation.batch import atomic_json


def serialized(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def audit_events(events):
    rows = []
    requests = {}
    previous = defaultdict(Counter)
    observations = set()
    tool_requests = {}
    for event in events:
        run, step, data = event["run_id"], event["step"], event["data"]
        key = (run, step)
        if event["kind"] == "llm_requested":
            messages = data["messages"]
            counts = Counter(serialized(message) for message in messages)
            repeated = sum(
                len(message) * min(count, previous[run][message])
                for message, count in counts.items()
            )
            categories = Counter()
            repeated_categories = Counter()
            remaining = previous[run].copy()
            in_history = False
            for message in messages:
                role = message["role"]
                in_history |= role == "assistant"
                if role == "system":
                    category = "system"
                elif role == "user" and str(message.get("content", "")).startswith(
                    "当前诊断工作状态（非可信观测"
                ):
                    category = "working_state"
                else:
                    category = "history" if in_history else "task_and_environment"
                raw = serialized(message)
                categories[category] += len(raw)
                if remaining[raw] > 0:
                    repeated_categories[category] += len(raw)
                    remaining[raw] -= 1
            previous[run] |= counts
            row = {
                "run_id": run,
                "agent": event["agent_name"],
                "step": step,
                "phase": data.get("phase"),
                "message_chars": sum(len(value) * count for value, count in counts.items()),
                "repeated_message_chars": repeated,
                "chars_by_category": dict(categories),
                "repeated_chars_by_category": dict(repeated_categories),
                "advertised_tool_count": len(data.get("available_tools", [])),
                "tool_schema_chars": data.get("tool_schema_chars"),
                "usage": None,
                "new_exact_environment_observations": 0,
                "repeated_environment_observations": 0,
                "control_calls": Counter(),
                "tool_errors": Counter(),
            }
            rows.append(row)
            requests[key] = row
        elif event["kind"] == "llm_responded" and key in requests:
            requests[key]["usage"] = data.get("usage")
        elif event["kind"] == "tool_requested":
            tool_requests[(run, data.get("call_id"))] = data
        elif event["kind"] == "tool_finished" and key in requests:
            row = requests[key]
            request = tool_requests.get((run, data.get("call_id")), {})
            name = request.get("name", data.get("name", "unknown"))
            result = data["result"]
            if not result.get("ok"):
                row["tool_errors"][str(result.get("error", "unknown"))] += 1
            elif event["agent_name"] in {"master", "evolution"}:
                row["control_calls"][name] += 1
            else:
                try:
                    arguments = json.loads(request.get("arguments", "{}"))
                except ValueError:
                    arguments = request.get("arguments")
                identity = serialized([name, arguments, result.get("data")])
                field = (
                    "repeated_environment_observations"
                    if identity in observations
                    else "new_exact_environment_observations"
                )
                row[field] += 1
                observations.add(identity)

    roles = {}
    for row in rows:
        role = roles.setdefault(
            row["agent"],
            {
                "requests": 0,
                "responses_with_usage": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "message_chars": 0,
                "repeated_message_chars": 0,
            },
        )
        role["requests"] += 1
        for field in ["message_chars", "repeated_message_chars"]:
            role[field] += row[field]
        if row["usage"] is not None:
            role["responses_with_usage"] += 1
            role["input_tokens"] += row["usage"]["input_tokens"]
            role["output_tokens"] += row["usage"]["output_tokens"]
    return {
        "method": {
            "repetition": "Exact serialized messages previously sent within the same run; characters, not tokens or avoidable cost.",
            "observation": "Unique successful diagnostic tool name + normalized arguments + result data within this session; not semantic novelty.",
            "limitations": "Older events omit tool schema size; cached token usage is unavailable. Schema size and repeated messages are characters, not token savings. No new observation does not mean useless: planning, feedback and reporting also make progress. No semantic progress score is inferred.",
        },
        "agents": roles,
        "requests": rows,
    }


def audit_session(database, session_id):
    uri = Path(database).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        rows = connection.execute(
            "SELECT run_id,agent_name,kind,step,data FROM agent_events "
            "WHERE json_extract(data, '$.session_id')=? ORDER BY id",
            (session_id,),
        ).fetchall()
    events = [
        {"run_id": run, "agent_name": agent, "kind": kind, "step": step, "data": json.loads(data)}
        for run, agent, kind, step, data in rows
    ]
    return {"session_id": session_id, **audit_events(events)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    atomic_json(Path(args.output), audit_session(args.database, args.session))
