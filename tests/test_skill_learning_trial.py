"""对照汇总保留失败、完整用量标志与配对约束，防止低消耗失败被当作收益。"""

from copy import deepcopy

import pytest

from scripts.skill_learning_trial import compare, score_run, summary


def row(case="a", correct=0, tokens=100, status="completed", usage=True):
    return {
        "case_id": case,
        "status": status,
        "evaluation": {
            "component_accuracy": correct,
            "fault_type_accuracy": correct,
            "joint_accuracy": correct,
        },
        "metrics": {
            "tokens": tokens,
            "elapsed_seconds": 20,
            "model_calls": 3,
            "tool_calls": 2,
            "usage_complete": usage,
        },
    }


def test_before_after_report_accuracy_time_tokens_and_incomplete_usage():
    result = compare([row(), row("b", 1)], [row(correct=1, tokens=50), row("b", 1)])
    assert result["joint_accuracy_delta"] == 0.5
    assert result["saving_fraction"]["tokens"] == 0.25
    assert result["baseline"]["totals"]["elapsed_seconds"] == 40
    assert result["all_reports_complete"]
    failed = deepcopy(row(status="failed", tokens=2, usage=False))
    result = compare([row(correct=1)], [failed])
    assert not result["all_reports_complete"]
    assert not result["candidate"]["usage_complete"]
    assert result["candidate"]["n"] == 1 and result["candidate"]["completed"] == 0
    assert result["joint_accuracy_delta"] == -1


def test_missing_or_reordered_pairs_not_silently_compared():
    with pytest.raises(ValueError, match="Paired cases"):
        compare([row(), row("b")], [row()])
    with pytest.raises(ValueError, match="Paired cases"):
        compare([row(), row("b")], [row("b"), row()])
    assert summary([]) == {"n": 0}


def test_broken_process_annotation_keeps_strict_final_answer_scoring():
    from unittest.mock import Mock

    evaluator, service = Mock(), Mock()
    evaluator.evaluate.side_effect = KeyError("description")
    evaluator.reference.return_value = {"fault_object": "namespace/test", "root_cause": "quota"}
    result = {
        "id": "s",
        "config": {"case_id": "a"},
        "report": {"component": "app/service", "fault_type": "quota"},
    }
    score = score_run(evaluator, service, result)
    assert score["component_accuracy"] == score["joint_accuracy"] == 0
    assert score["fault_type_accuracy"] == 1 and score["process"] is None
    result["report"]["component"] = "namespace/test"
    assert score_run(evaluator, service, result)["joint_accuracy"] == 1


async def test_retired_learning_does_not_create_output(tmp_path):
    from scripts.skill_learning_trial import review, run_trial

    directory = tmp_path / "never-created"
    with pytest.raises(RuntimeError, match="removed"):
        await review(directory)
    with pytest.raises(RuntimeError, match="removed"):
        await run_trial(directory)
    assert not directory.exists()
