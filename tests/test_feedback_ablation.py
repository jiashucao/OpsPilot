from opspilot.orchestration.service import RunConfig
from scripts.feedback_ablation import paired_config, summarize


def test_pair_changes_only_explicit_feedback_mode():
    base = RunConfig(
        max_tokens=100000, worker_max_tokens=24000, max_model_calls=24, concurrency=2, max_agents=4
    )
    off = paired_config(base, "boutique/service/1", "dynamic").model_dump(mode="json")
    on = paired_config(base, "boutique/service/1", "feedback").model_dump(mode="json")
    assert off.pop("mode") == "dynamic" and on.pop("mode") == "feedback"
    assert off == on


def test_failed_cases_are_not_dropped_from_summary():
    metrics = {
        "tokens": 100,
        "model_calls": 2,
        "tool_calls": 2,
        "elapsed_seconds": 1,
        "agents_created": 1,
        "diagnostic_executed_calls": 1,
    }
    rows = [
        {
            "mode": "feedback",
            "status": state,
            "metrics": metrics,
            "evaluation": {
                "component_accuracy": score,
                "fault_type_accuracy": score,
                "joint_accuracy": score,
                "process": {"process_complete": bool(score), "milestone_coverage_score": score},
            },
        }
        for state, score in [("completed", 1), ("failed", 0)]
    ]
    result = summarize(rows)["feedback"]
    assert result["n"] == 2 and result["joint_correct"] == 1 and result["completed"] == 1
    assert result["mean_milestone_coverage"] == 0.5
