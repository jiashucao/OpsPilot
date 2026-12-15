"""无相关Skill时创建、已有时追加；新建同样不能绕过独立门禁。"""

import json
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from opspilot.evaluation.splits import DatasetSplits
from opspilot.evolution.engine import EvolutionEngine
from opspilot.evolution.patches import LocalCandidate, digest
from opspilot.evolution.replay import transfer_gate, validate_candidate
from opspilot.evolution.skills import SkillLoader
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService
from tests.evolution_fixtures import missed_pool_source


async def new_candidate(tmp_path):
    service = DiagnosisService(tmp_path / "db.sqlite3")
    source = await missed_pool_source(service)
    service.skills_dir = tmp_path / "skills"
    version = (await EvolutionEngine(service).propose(MockModel(), [source["id"]]))[0]
    return service, version


async def test_create_candidate_without_existing_skill_and_rollback_to_absence(tmp_path):
    service, version = await new_candidate(tmp_path)
    row = service.skills.get(version)
    assert row["status"] == "candidate" and not service.skills.active()
    provenance = json.loads(row["provenance"])
    assert provenance["base_markdown"] is None and provenance["base_digest"] is None
    assert SkillLoader(service.skills_dir, service.skills).catalog() == []

    async def evaluate(case, markdown):
        return {
            "status": "completed",
            "score": int(markdown is not None),
            "model_calls": 2,
            "problem_family": "connection_pool_exhaustion",
        }

    result = await validate_candidate(
        EvolutionEngine(service),
        version,
        DatasetSplits(accumulation=["a"], validation=["v", "c"]),
        evaluate,
        confirmation_ids=["c"],
    )
    assert result["accepted"]
    assert SkillLoader(service.skills_dir, service.skills).load(row["name"]) == row["markdown"]
    service.skills.rollback_to_baseline(version)
    assert SkillLoader(service.skills_dir, service.skills).catalog() == []


async def test_new_skill_name_occupied_before_replay_rejects_without_model_calls(tmp_path):
    service, version = await new_candidate(tmp_path)
    row = service.skills.get(version)
    path = service.skills_dir / row["name"]
    path.mkdir(parents=True)
    (path / "SKILL.md").write_text(row["markdown"])
    evaluate = AsyncMock()
    with pytest.raises(ValueError, match="baseline changed"):
        await validate_candidate(
            EvolutionEngine(service),
            version,
            DatasetSplits(accumulation=["a"], validation=["v", "c"]),
            evaluate,
            confirmation_ids=["c"],
        )
    evaluate.assert_not_awaited()


async def test_forged_learning_family_rejected_before_replay(tmp_path):
    service, version = await new_candidate(tmp_path)
    row = service.skills.get(version)
    provenance = json.loads(row["provenance"])
    provenance["missed_issues"][0]["problem_family"] = "forged_family"
    forged = service.skills.propose(row["markdown"] + "\n", provenance)
    evaluate = AsyncMock()
    with pytest.raises(ValueError, match="original confirmed"):
        await validate_candidate(
            EvolutionEngine(service),
            forged,
            DatasetSplits(accumulation=["a"], validation=["v", "c"]),
            evaluate,
            confirmation_ids=["c"],
        )
    evaluate.assert_not_awaited()


def test_creation_requires_metadata_and_existing_skill_cannot_rewrite_metadata():
    change = {
        "action": "add",
        "rule_id": "CHECK-POOL",
        "source_sessions": ["s"],
        "feedback_id": "f",
        "evidence": "pool full",
        "condition": "pool timeout",
        "instruction": "check pool saturation",
        "verification": "metrics and logs agree",
    }
    with pytest.raises(ValidationError, match="metadata"):
        LocalCandidate(skill_name="pool", changes=[change])
    with pytest.raises(ValidationError, match="cannot be rewritten"):
        LocalCandidate(
            skill_name="pool",
            base_digest=digest("old"),
            kind="diagnostic",
            description="replacement",
            changes=[change],
        )


def test_failed_transfer_without_scores_is_rejected():
    result = transfer_gate(
        [{"case_id": "v", "baseline": {"status": "failed"}, "candidate": {"status": "failed"}}],
        {"pool"},
    )
    assert not result["accepted"] and result["reason"] == "incomplete_report"
