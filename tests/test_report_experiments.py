import pytest

from scripts import report_experiments as batch


def test_selection_is_stratified_and_excludes_prior_cases():
    pool = ["a/x/1", "a/x/2", "a/x/3", "b/y/1", "b/y/2"]
    chosen = batch.select_cases(pool, {"a/x/1"}, 1)
    assert len(chosen) == 2 and "a/x/1" not in chosen
    assert chosen == batch.select_cases(list(reversed(pool)), {"a/x/1"}, 1)


def test_failed_or_incomplete_pair_cannot_claim_resource_saving():
    def row(arm, state, score, tokens, complete):
        return {
            "study": "skill",
            "case_id": "a",
            "arm": arm,
            "status": state,
            "score": score,
            "evaluation": {
                "component_accuracy": score,
                "fault_type_accuracy": score,
                "joint_accuracy": score,
            },
            "metrics": {"tokens": tokens, "usage_complete": complete},
            "skill_injection": {"matching_worker_count": 1},
        }

    result = batch.comparisons(
        [row("baseline", "completed", 1, 100, True), row("candidate", "failed", 0, 1, False)]
    )["skill"]
    assert result["losses"] == 1
    assert result["complete_resource_pairs"] == 0
    assert result["complete_resource_savings"]["tokens"] is None


async def test_retired_mixed_batch_cannot_prepare_or_resume(tmp_path):
    directory = tmp_path / "never-created"
    with pytest.raises(RuntimeError, match="removed"):
        batch.prepare(directory)
    with pytest.raises(RuntimeError, match="removed"):
        await batch.run(directory)
    assert not directory.exists()
