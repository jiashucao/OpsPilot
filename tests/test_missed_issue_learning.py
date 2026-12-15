"""漏检学习信号与跨任务发现门禁，全部为本地/Mock。"""

import json
from unittest.mock import AsyncMock

import pytest

from opspilot.environments.mock import MockEnvironment
from opspilot.evaluation.splits import DatasetSplits
from opspilot.evolution.engine import EvolutionEngine
from opspilot.evolution.learning import record_missed_issue, stored_feedback
from opspilot.evolution.patches import LocalCandidate, apply_local_changes
from opspilot.evolution.replay import transfer_gate, validate_candidate
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService, RunConfig
from tests.evolution_fixtures import MissedPoolModel, missed_pool_source


def assessment(**changes):
    value = {
        "confirmed": True,
        "confirmed_by": "human",
        "problem_family": "connection_pool_exhaustion",
        "missed_problem": "调用方连接池耗尽",
        "failure_kind": "overlooked_evidence",
        "failure_reason": "日志已经显示连接池耗尽，旧版未得出诊断",
        "corrective_check": "核对调用方连接池占用与数据库连接容量",
        "evidence": "connection pool exhausted",
    }
    return {**value, **changes}


async def test_no_confirmed_miss_means_no_model_or_candidate(tmp_path):
    service = DiagnosisService(tmp_path / "none.db")
    row = await service.run(
        MockModel(), MockEnvironment(), RunConfig(mode="dynamic", split="accumulation", case_id="a")
    )
    model = AsyncMock()
    assert await EvolutionEngine(service).propose(model, [row["id"]]) == []
    service.sessions.put(row["id"], row["status"], {**row, "evaluation": {"joint_accuracy": 0}})
    assert await EvolutionEngine(service).propose(model, [row["id"]]) == []
    model.chat.assert_not_awaited()
    assert service.skills.versions() == []


async def test_confirmation_appends_without_overwriting_original_and_deduplicates(tmp_path):
    service = DiagnosisService(tmp_path / "record.db")
    row = await service.run(
        MissedPoolModel(),
        MockEnvironment(),
        RunConfig(mode="dynamic", split="accumulation", case_id="a"),
    )
    before = service.sessions.get(row["id"])
    one = record_missed_issue(service, row["id"], assessment())
    two = record_missed_issue(service, row["id"], assessment())
    assert one["id"] == two["id"] and len(stored_feedback(service, row["id"])) == 1
    assert service.sessions.get(row["id"]) == before
    assert one["source_session_id"] == row["id"]


@pytest.mark.parametrize(
    "change",
    [
        {"confirmed": False},
        {"failure_kind": "execution_failed"},
        {"failure_kind": "tool_unavailable"},
        {"evidence": "nonexistent evidence"},
    ],
)
async def test_unconfirmed_failures_and_unavailable_or_invented_evidence_cannot_be_learned(
    tmp_path, change
):
    service = DiagnosisService(tmp_path / "invalid.db")
    row = await service.run(
        MissedPoolModel(),
        MockEnvironment(),
        RunConfig(mode="dynamic", split="accumulation", case_id="a"),
    )
    with pytest.raises(ValueError):
        record_missed_issue(service, row["id"], assessment(**change))
    assert stored_feedback(service, row["id"]) == []


@pytest.mark.parametrize(
    "split,status", [("validation", "completed"), ("test", "completed"), ("accumulation", "failed")]
)
async def test_source_boundary_requires_completed_accumulation(tmp_path, split, status):
    service = DiagnosisService(tmp_path / "boundary.db")
    service.sessions.put("s", status, {"config": {"split": split, "case_id": "a"}})
    with pytest.raises(ValueError):
        record_missed_issue(service, "s", assessment())


async def test_missing_check_can_use_same_case_accumulation_review_evidence(tmp_path):
    service = DiagnosisService(tmp_path / "witness.db")
    service.sessions.put(
        "old",
        "completed",
        {
            "query": "q",
            "config": {"split": "accumulation", "case_id": "a"},
            "report": {"fault_type": "unknown"},
        },
    )
    with pytest.raises(ValueError):
        record_missed_issue(service, "old", assessment(failure_kind="missing_check"))
    witness = await service.run(
        MockModel(), MockEnvironment(), RunConfig(mode="dynamic", split="accumulation", case_id="a")
    )
    signal = record_missed_issue(
        service,
        "old",
        assessment(failure_kind="missing_check", observation_session_id=witness["id"]),
    )
    versions = await EvolutionEngine(service).propose(MockModel(), ["old", witness["id"]])
    provenance = json.loads(service.skills.get(versions[0])["provenance"])
    assert provenance["missed_issues"][0]["id"] == signal["id"]
    assert set(provenance["changes"][0]["source_sessions"]) == {"old", witness["id"]}
    other = await service.run(
        MockModel(),
        MockEnvironment(),
        RunConfig(mode="dynamic", split="accumulation", case_id="other"),
    )
    with pytest.raises(ValueError):
        record_missed_issue(service, "old", assessment(observation_session_id=other["id"]))


def pair(case, before, after, bcalls=10, acalls=10, family="probe_protocol_mismatch"):
    return {
        "case_id": case,
        "baseline": {
            "status": "completed",
            "score": before,
            "model_calls": bcalls,
            "problem_family": family,
        },
        "candidate": {
            "status": "completed",
            "score": after,
            "model_calls": acalls,
            "problem_family": family,
        },
    }


def test_transfer_gate_requires_old_missed_new_found_not_just_less_calls():
    families = {"probe_protocol_mismatch"}
    assert not transfer_gate([pair("same", 1, 1, 100, 1)], families)["accepted"]
    assert not transfer_gate([pair("other", 0, 1, family="unrelated")], families)["accepted"]
    assert not transfer_gate([pair("unknown", 0, 1, family=None)], families)["accepted"]
    gate = transfer_gate([pair("new-service", 0, 1)], families)
    assert gate["accepted"] and gate["newly_detected_cases"] == ["new-service"]
    assert not transfer_gate([pair("new", 0, 1), pair("regressed", 1, 0)], families)["accepted"]


async def test_learning_feedback_must_be_bound_and_learned_once_only_after_activation(tmp_path):
    service = DiagnosisService(tmp_path / "active.db")
    source = await missed_pool_source(service)
    engine = EvolutionEngine(service)
    version = (await engine.propose(MockModel(), [source["id"]]))[0]
    row = service.skills.get(version)
    provenance = json.loads(row["provenance"])
    assert provenance["objective"] == "missed_issue_transfer"
    assert provenance["missed_issues"][0]["failure_reason"]
    # A bare quote is not enough; the add must reference confirmed feedback.
    raw = LocalCandidate.model_validate(
        {
            "skill_name": row["name"],
            "base_digest": provenance["base_digest"],
            "changes": provenance["changes"],
        }
    )
    with pytest.raises(ValueError, match="confirmed missed"):
        apply_local_changes(
            provenance["base_markdown"], raw, {source["id"]: ["connection pool exhausted"]}
        )
    with pytest.raises(ValueError, match="transfer replay"):
        await engine.validate(version, None, AsyncMock())
    r = lambda score: {
        "status": "completed",
        "score": score,
        "model_calls": 10,
        "problem_family": "connection_pool_exhaustion",
    }
    result = await validate_candidate(
        engine,
        version,
        DatasetSplits(accumulation=["a"], validation=["v", "c"]),
        AsyncMock(side_effect=[r(0), r(1), r(1), r(0)]),
        confirmation_ids=["c"],
    )
    assert result["accepted"] and result["confirmation"]["newly_detected_cases"] == ["c"]
    model = AsyncMock()
    assert await engine.propose(model, [source["id"]]) == []
    model.chat.assert_not_awaited()
