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


@pytest.mark.parametrize("matches", [True, False])
async def test_accumulation_review_uses_correction_but_requires_observed_quote_and_matching_family(
    tmp_path, monkeypatch, matches
):
    import scripts.skill_learning_trial as trial
    from opspilot.environments.mock import MockEnvironment
    from opspilot.evolution.learning import stored_feedback
    from opspilot.harness.mock_model import response
    from opspilot.orchestration.service import DiagnosisService

    class Environment(MockEnvironment):
        fault_types = ("connection_pool_exhaustion", "another_family")

        def __init__(self, *_):
            pass

    class Evaluator:
        def __init__(self, *_):
            pass

        def query(self, *_):
            return MockEnvironment.query

        def reference(self, *_):
            return {
                "root_cause": "connection_pool_exhaustion" if matches else "another_family",
                "fault_object": "PRIVATE_REFERENCE_OBJECT",
            }

    class Model:
        def __init__(self, *_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def chat(self, messages, tools=None):
            assert "PRIVATE_REFERENCE_OBJECT" in str(messages)
            assert "trusted_correction" in str(messages)
            assert "root_cause" not in str(messages)
            if not any(m["role"] == "tool" for m in messages):
                return response(name="query_logs", arguments={"service": "checkout"})
            return response(
                name="submit_learning_finding",
                arguments={
                    "problem_family": "connection_pool_exhaustion",
                    "missed_problem": "连接池耗尽",
                    "failure_kind": "missing_check",
                    "failure_reason": "未读取错误日志",
                    "corrective_check": "核对连接池占用和获取连接超时",
                    "evidence": "connection pool exhausted",
                },
            )

    monkeypatch.setattr(trial, "CloudOpsEnvironment", Environment)
    monkeypatch.setattr(trial, "CloudOpsEvaluator", Evaluator)
    monkeypatch.setattr(trial, "LLMClient", Model)
    service = DiagnosisService(tmp_path / "test.sqlite3")
    service.sessions.put(
        "source",
        "completed",
        {"report": {"fault_type": "unknown"}, "config": {"split": "accumulation", "case_id": "a"}},
    )
    result = await trial.review(
        service,
        None,
        "unused",
        {"case_id": "a", "session_id": "source", "report": {"fault_type": "unknown"}},
        tmp_path,
    )
    assert result["accepted"] is matches
    assert bool(stored_feedback(service, "source")) is matches
    assert service.sessions.get(result["session_id"])["metrics"]["model_calls"] == 2


@pytest.mark.parametrize("split", ["validation", "test"])
async def test_correct_answer_feedback_cannot_be_used_for_validation_or_final_test(
    tmp_path, monkeypatch, split
):
    from unittest.mock import Mock

    import scripts.skill_learning_trial as trial
    from opspilot.orchestration.service import DiagnosisService

    evaluator, model_factory = Mock(), Mock()
    monkeypatch.setattr(trial, "CloudOpsEvaluator", lambda root: evaluator)
    monkeypatch.setattr(trial, "LLMClient", model_factory)
    service = DiagnosisService(tmp_path / "db.sqlite3")
    service.sessions.put("s", "completed", {"config": {"case_id": "a", "split": split}})
    with pytest.raises(ValueError, match="restricted to accumulation"):
        await trial.review(service, None, "unused", {"case_id": "a", "session_id": "s"}, tmp_path)
    evaluator.reference.assert_not_called()
    model_factory.assert_not_called()
