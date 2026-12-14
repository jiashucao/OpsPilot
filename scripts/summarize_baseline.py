"""离线汇总固定批次；不改原记录，不把未运行案例当作失败或偷偷缩小分母。"""

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from opspilot.evaluation.batch import atomic_json, source_hash
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from scripts.audit_harness import audit_session


def summarize(directory, *, audit=False):
    directory = Path(directory)
    plan = json.loads((directory / "plan.json").read_text())
    state_path = directory / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    usage_path = directory / "usage.json"
    usage = json.loads(usage_path.read_text()) if usage_path.exists() else {}
    evaluator = CloudOpsEvaluator(plan["root"])
    rows = []
    for case in plan["cases"]:
        path = directory / case["split"] / (case["case_id"].replace("/", "__") + ".json")
        if not path.exists():
            rows.append(
                {
                    "case_id": case["case_id"],
                    "status": state.get(case["case_id"], {}).get("status", "not_run"),
                    "scored": False,
                }
            )
            continue
        result = json.loads(path.read_text())
        reference = evaluator.reference(case["case_id"])
        report = result.get("report") or {}
        row = {
            "case_id": case["case_id"],
            "status": result["status"],
            "scored": True,
            "session_id": result["session_id"],
            "error": result.get("error"),
            "metrics": result["metrics"],
            "predicted_component": report.get("component"),
            "predicted_type": report.get("fault_type"),
            "expected_component": reference["fault_object"],
            "expected_type": reference["root_cause"],
            "component_correct": report.get("component") == reference["fault_object"],
            "type_correct": report.get("fault_type") == reference["root_cause"],
            "feedback_records": len(result.get("feedback", [])),
            "original_evaluation_error": result.get("evaluation_error"),
        }
        row["joint_correct"] = row["component_correct"] and row["type_correct"]
        with closing(
            sqlite3.connect((directory / "runs.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            row["accepted_feedback_calls"] = db.execute(
                "SELECT count(*) FROM agent_events WHERE json_extract(data,'$.session_id')=? "
                "AND kind='tool_finished' AND json_extract(data,'$.name')='submit_feedback' "
                "AND json_extract(data,'$.result.ok')=1",
                (result["session_id"],),
            ).fetchone()[0]
        if audit:
            row["harness_audit"] = audit_session(directory / "runs.sqlite3", result["session_id"])
        rows.append(row)
    scored = [r for r in rows if r["scored"]]
    complete = len(scored) == len(rows)
    metrics = {
        "attempted": len(scored),
        "reports": sum(r["status"] == "completed" for r in scored),
        "component_correct": sum(r["component_correct"] for r in scored),
        "type_correct": sum(r["type_correct"] for r in scored),
        "joint_correct": sum(r["joint_correct"] for r in scored),
    }
    return {
        "scope": "Post-execution exact final-field comparison via evaluation reference. All failed attempts included; pending cases separate. Original process scores unchanged.",
        "mode": plan["config"]["mode"],
        "planned": len(rows),
        "complete": complete,
        "status_counts": dict(Counter(r["status"] for r in rows)),
        "counts": metrics,
        "planned_accuracy": {
            k: metrics[k] / len(rows)
            for k in ["component_correct", "type_correct", "joint_correct"]
        }
        if complete
        else None,
        "usage": usage,
        "source_hash": plan["source_hash"],
        "source_hash_matches": source_hash() == plan["source_hash"],
        "feedback_records": sum(r["feedback_records"] for r in scored),
        "accepted_feedback_calls": sum(r["accepted_feedback_calls"] for r in scored),
        "rows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    summary = summarize(args.directory, audit=args.audit)
    atomic_json(Path(args.directory) / "baseline_summary.json", summary)
    print(
        json.dumps(
            {
                k: summary[k]
                for k in [
                    "planned",
                    "complete",
                    "counts",
                    "feedback_records",
                    "accepted_feedback_calls",
                ]
            },
            ensure_ascii=False,
        )
    )
