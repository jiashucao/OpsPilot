"""只读轨迹审查：区分模型显式重查、缓存读取与Harness额外执行。"""

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from opspilot.evaluation.batch import atomic_json
from opspilot.harness.agent import TaskResponse


def audit_events(events):
    declared, requested, finished = Counter(), Counter(), Counter()
    model_requests, child_starts, cache_misses = Counter(), Counter(), Counter()
    counts, errors = Counter(), Counter()
    invalid_responses = []
    for event in events:
        run, step, agent, kind, data = (
            event["run_id"],
            event["step"],
            event["agent_name"],
            event["kind"],
            event["data"],
        )
        if kind == "run_started" and agent != "master":
            child_starts[run] += 1
        elif kind == "llm_requested":
            model_requests[(run, step)] += 1
        elif kind == "llm_failed":
            errors[data.get("error_category", "unknown_model_error")] += 1
        elif kind == "llm_responded":
            counts["model_responses"] += 1
            message = data.get("message", {})
            calls = message.get("tool_calls") or []
            for call in calls:
                if call.get("type") == "function":
                    declared[(run, step, call["id"], call["function"]["name"])] += 1
            if agent != "master" and not calls and data.get("finish_reason") == "stop":
                counts["child_terminal_responses"] += 1
                try:
                    TaskResponse.from_answer(message.get("content") or "")
                    counts["valid_task_responses"] += 1
                except ValueError:
                    invalid_responses.append({"agent": agent, "run_id": run, "step": step})
        elif kind == "tool_requested":
            requested[(run, step, data["call_id"], data["name"])] += 1
        elif kind == "tool_finished":
            finished[(run, step, data["call_id"], data["name"])] += 1
            result = data["result"]
            if not result.get("ok"):
                errors[result.get("error", "unknown_tool_error")] += 1
                continue
            if agent == "master" and data["name"] in {"spawn_agent", "assign_task"}:
                counts["accepted_dispatches"] += 1
            if agent == "master" and data["name"] == "wait_agents":
                for response in result.get("data", {}).values():
                    if response.get("answer"):
                        counts["raw_answer_returns"] += 1
                    if response.get("response_error"):
                        counts["rejected_response_returns"] += 1
            cache = result.get("cache", {})
            if cache.get("observation_id"):
                if cache.get("hit"):
                    counts["cache_hits"] += 1
                else:
                    cache_misses[cache["observation_id"]] += 1

    findings = {
        "extra_tool_requests": sum(
            max(0, count - declared[key]) for key, count in requested.items()
        ),
        "extra_tool_finishes": sum(
            max(0, count - requested[key]) for key, count in finished.items()
        ),
        "duplicate_model_request_events": sum(
            max(0, count - 1) for count in model_requests.values()
        ),
        "duplicate_child_run_starts": sum(max(0, count - 1) for count in child_starts.values()),
        "child_starts_without_dispatch": max(0, len(child_starts) - counts["accepted_dispatches"]),
        "reexecuted_successful_cache_ids": sum(count > 1 for count in cache_misses.values()),
    }
    return {
        "scope": "Current JSON-contract Star sessions; inspect full session, not fragments. Exact static IDs only, not semantic duplicate queries. Client/server internals outside recorded events are not proven.",
        "model_requests": sum(model_requests.values()),
        "declared_tool_calls": sum(declared.values()),
        "requested_tool_calls": sum(requested.values()),
        "finished_tool_calls": sum(finished.values()),
        "child_runs": len(child_starts),
        "counts": dict(counts),
        "errors": dict(errors),
        "findings": findings,
        "invalid_responses": invalid_responses,
    }


def audit_session(database, session_id):
    with closing(sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT run_id,agent_name,kind,step,data FROM agent_events "
            "WHERE json_extract(data,'$.session_id')=? ORDER BY id",
            (session_id,),
        ).fetchall()
    return audit_events(
        [
            {
                "run_id": r[0],
                "agent_name": r[1],
                "kind": r[2],
                "step": r[3],
                "data": json.loads(r[4]),
            }
            for r in rows
        ]
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    atomic_json(args.output, audit_session(args.database, args.session))
