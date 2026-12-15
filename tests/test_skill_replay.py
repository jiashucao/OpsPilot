from unittest.mock import AsyncMock

import pytest

from opspilot.environments.mock import MockEnvironment
from opspilot.evaluation.splits import DatasetSplits
from opspilot.evolution.engine import EvolutionEngine
from opspilot.evolution.replay import replay_gate, validate_candidate
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService, RunConfig


def record(score=1, calls=10, status="completed"):
    return {"score": score, "model_calls": calls, "status": status}


def test_resources_require_complete_reports_and_no_quality_loss():
    assert replay_gate([{"case_id": "v", "baseline": record(), "candidate": record(calls=5)}])[
        "accepted"
    ]
    assert not replay_gate(
        [{"case_id": "v", "baseline": record(), "candidate": record(score=0, calls=1)}]
    )["accepted"]
    assert not replay_gate(
        [{"case_id": "v", "baseline": record(), "candidate": record(status="failed", calls=1)}]
    )["accepted"]


async def test_real_disk_baseline_and_independent_confirmation_gate(tmp_path):
    skills = tmp_path / "skills"
    (skills / "collaboration-evidence").mkdir(parents=True)
    old = (
        "---\nname: collaboration-evidence\ndescription: baseline\nkind: collaboration\n---\nOLD\n"
    )
    (skills / "collaboration-evidence" / "SKILL.md").write_text(old)
    service = DiagnosisService(tmp_path / "test.db", skills)
    service.sessions.put(
        "source", "completed", {"config": {"case_id": "a", "split": "accumulation"}}
    )
    version = service.skills.propose(old.replace("OLD", "NEW"), {"sessions": ["source"]})
    evaluate = AsyncMock(side_effect=[record(), record(calls=5), record(calls=5), record()])
    result = await validate_candidate(
        EvolutionEngine(service),
        version,
        DatasetSplits(accumulation=["a"], validation=["v", "c"], test=["t"]),
        evaluate,
        confirmation_ids=["c"],
    )
    assert result["accepted"]
    assert evaluate.call_args_list[0].args == ("v", old)
    assert service.skills.active()[0]["id"] == version
    assert all(call.args[0] != "t" for call in evaluate.call_args_list)
    service.skills.rollback_to_baseline(version)
    assert service.skills.active() == []
    assert (skills / "collaboration-evidence" / "SKILL.md").read_text() == old


async def test_skill_mode_can_run_without_explicit_feedback(tmp_path):
    service = DiagnosisService(tmp_path / "d.db")
    row = await service.run(
        MockModel(), MockEnvironment(), RunConfig(mode="evolved", explicit_feedback=False)
    )
    assert row["status"] == "completed" and not row["feedback"]


def test_evolution_cannot_smuggle_call_limits_into_skill():
    from opspilot.evolution.skills import validate_evolution_policy

    with pytest.raises(ValueError):
        validate_evolution_policy("为每个子任务约定查询轮次上限；达到上限停止")
    validate_evolution_policy("不设查询次数上限；证据充分或无新信息时停止")


async def test_confirmation_regression_rejects_despite_validation_gain(tmp_path):
    service = DiagnosisService(tmp_path / "reject.db")
    service.sessions.put(
        "source", "completed", {"config": {"case_id": "a", "split": "accumulation"}}
    )
    skill = (
        "---\nname: new-method\ndescription: method\nkind: collaboration\n---\nCheck evidence.\n"
    )
    version = service.skills.propose(skill, {"sessions": ["source"]})
    evaluate = AsyncMock(
        side_effect=[record(), record(calls=5), record(score=0, calls=1), record()]
    )
    result = await validate_candidate(
        EvolutionEngine(service),
        version,
        DatasetSplits(accumulation=["a"], validation=["v", "c"]),
        evaluate,
        confirmation_ids=["c"],
    )
    assert result["validation"]["accepted"] and not result["accepted"]
    assert service.skills.active() == [] and service.skills.get(version)["status"] == "rejected"
    with pytest.raises(ValueError):
        service.skills.rollback(version)
