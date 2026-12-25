"""只读导出基线决策、执行成本与独立结果；不调用模型，不覆盖已有导出。"""

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

from opspilot.environments.taxonomy import NORMALIZATION_VERSION


def load_baseline(database, session_id, *, include_model_inputs=False):
    database = Path(database).resolve()
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
        row = connection.execute(
            "SELECT status,payload FROM sessions WHERE id=?", (session_id,)
        ).fetchone()
        if row is None:
            raise ValueError("Session not found")
        session = json.loads(row[1])
        evaluation = session.get("evaluation")
        if connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='session_evaluations'"
        ).fetchone():
            digest = hashlib.sha256(
                json.dumps(
                    {
                        "case_id": session["config"].get("case_id"),
                        "status": row[0],
                        "report": session.get("report"),
                        "scoring_version": NORMALIZATION_VERSION,
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
            cached = connection.execute(
                "SELECT payload FROM session_evaluations WHERE session_id=? AND report_digest=? ORDER BY id DESC LIMIT 1",
                (session_id, digest),
            ).fetchone()
            if cached:
                evaluation = json.loads(cached[0])
        events = [
            {"id": i, "run_id": run, "step": step, "kind": kind, "data": json.loads(data)}
            for i, run, step, kind, data in connection.execute(
                "SELECT id,run_id,step,kind,data FROM agent_events WHERE json_extract(data,'$.session_id')=? ORDER BY id",
                (session_id,),
            )
        ]
    by_id = {event["id"]: event for event in events}
    starts = [e for e in events if e["kind"] == "baseline_episode_started"]
    if not starts:
        raise ValueError("Legacy session has no baseline trace; do not reconstruct missing states")
    records = [
        {
            "type": "episode",
            **starts[0]["data"],
            "source_database": str(database),
            "training_split_allowed": session["config"].get("split") == "accumulation",
        }
    ]
    decisions = {}
    for event in events:
        data = event["data"]
        if event["kind"] == "baseline_decision_started":
            record = {
                "type": "decision",
                **data,
                "actions": [],
                "worker_links": [],
                "closed": False,
                "training_transition_ready": False,
            }
            if include_model_inputs:
                record["model_input"] = by_id[data["model_input_event_id"]]["data"]
            decisions[data["decision_id"]] = record
        elif event["kind"] == "baseline_decision_closed" and data["decision_id"] in decisions:
            decisions[data["decision_id"]].update(data, closed=True)
        elif event["kind"] == "baseline_action_requested" and data["decision_id"] in decisions:
            original = by_id[data["request_event_id"]]["data"]
            try:
                arguments = json.loads(original["arguments"])
            except ValueError:
                arguments = None
            decisions[data["decision_id"]]["actions"].append(
                {**data, "arguments": arguments, "accepted": None}
            )
        elif event["kind"] == "baseline_action_result" and data["decision_id"] in decisions:
            for action in decisions[data["decision_id"]]["actions"]:
                if action["call_key"] == data["call_key"]:
                    action.update(data)
        elif event["kind"] == "baseline_task_linked" and data["decision_id"] in decisions:
            decisions[data["decision_id"]]["worker_links"].append(data)
    records.extend(decisions.values())
    ends = [e["data"] for e in events if e["kind"] == "baseline_episode_finished"]
    evaluation = evaluation or {}
    # 标准答案和评分只在结果区，绝不补入state/next_state，也不生成虚构的奖励。
    records.append(
        {
            "type": "outcome",
            "episode_id": session_id,
            "status": row[0],
            "trace": ends[-1] if ends else None,
            "interrupted_without_final_event": not bool(ends),
            "report": session.get("report"),
            "report_original": session.get("report_original"),
            "evaluation": evaluation or None,
            "reward_components": {
                "component_accuracy": evaluation.get("component_accuracy"),
                "fault_type_accuracy": evaluation.get("fault_type_accuracy"),
                "joint_accuracy": evaluation.get("joint_accuracy"),
                "scoring_version": evaluation.get("scoring_version"),
                "known_tokens": session.get("metrics", {}).get("tokens"),
                "usage_complete": session.get("metrics", {}).get("usage_complete"),
            },
            "feedback": session.get("feedback", []),
            "task_attempts": session.get("task_attempts", []),
            "reward": None,
            "reward_version": None,
        }
    )
    return records


def export_baseline(database, session_id, output, *, include_model_inputs=False):
    records = load_baseline(database, session_id, include_model_inputs=include_model_inputs)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
    return {"output": str(output), "records": len(records)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--include-model-inputs", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            export_baseline(
                args.db,
                args.session_id,
                args.output,
                include_model_inputs=args.include_model_inputs,
            ),
            ensure_ascii=False,
        )
    )
