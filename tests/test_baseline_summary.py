import json
import sqlite3

from scripts.summarize_baseline import summarize


def test_pending_cases_not_scored_and_failures_kept_in_denominator(tmp_path):
    root = tmp_path / "dataset"
    batch = tmp_path / "batch"
    (batch / "accumulation").mkdir(parents=True)
    cases = [
        {"case_id": "boutique/startup/1", "split": "accumulation"},
        {"case_id": "boutique/startup/2", "split": "accumulation"},
    ]
    (batch / "plan.json").write_text(
        json.dumps(
            {
                "root": str(root),
                "cases": cases,
                "config": {"mode": "dynamic"},
                "source_hash": "test",
            }
        )
    )
    with sqlite3.connect(batch / "runs.sqlite3") as db:
        db.execute("CREATE TABLE agent_events (kind TEXT,data TEXT)")
    for case in cases:
        p = root / "benchmark" / case["case_id"]
        p.mkdir(parents=True)
        (p / "metadata.json").write_text(
            json.dumps(
                {"result": {"fault_object": "app/test", "root_cause": "image_registry_dns_failure"}}
            )
        )
    row = {
        "case_id": cases[0]["case_id"],
        "session_id": "first",
        "status": "failed",
        "error": "timeout",
        "metrics": {},
        "feedback": [],
        "report": None,
    }
    (batch / "accumulation/boutique__startup__1.json").write_text(json.dumps(row))
    partial = summarize(batch)
    assert partial["planned"] == 2 and partial["counts"]["attempted"] == 1
    assert partial["planned_accuracy"] is None and not partial["complete"]
    assert partial["rows"][1]["status"] == "not_run" and not partial["rows"][1]["scored"]
    row = {
        **row,
        "session_id": "second",
        "status": "completed",
        "error": None,
        "report": {"component": "app/test", "fault_type": "image_registry_dns_failure"},
    }
    (batch / "accumulation/boutique__startup__2.json").write_text(json.dumps(row))
    final = summarize(batch)
    assert final["complete"] and final["counts"]["reports"] == 1
    assert final["planned_accuracy"]["joint_correct"] == 0.5
    assert final["feedback_records"] == final["accepted_feedback_calls"] == 0
