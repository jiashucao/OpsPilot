"""局部更新不等于整篇重写；确认失败案例不直接等于规则误报。"""

import json
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from opspilot.evaluation.splits import DatasetSplits
from opspilot.evolution.engine import EvolutionEngine
from opspilot.evolution.patches import LocalCandidate, digest
from opspilot.evolution.patches import apply_local_changes as raw_apply
from opspilot.evolution.replay import validate_candidate
from opspilot.evolution.skills import SkillLoader, parse_skill
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService
from tests.evolution_fixtures import missed_pool_source

BASE = "---\nname: local-review\ndescription: original description\nkind: collaboration\n---\n原始核心指导，不得改写。\n"


def apply_local_changes(base, proposal, evidence, false_positives=None):
    signal = {
        "id": "m",
        "source_session_id": "s",
        "observation_session_id": "s",
        "evidence": "unsupported YAML output",
    }
    return raw_apply(base, proposal, evidence, false_positives, {"m": signal})


def proposal(base=BASE, **change):
    values = {
        "action": "add",
        "rule_id": "TOOL-FALLBACK",
        "source_sessions": ["s"],
        "feedback_id": "m",
        "evidence": "unsupported YAML output",
        "condition": "工具明确表示该格式不支持",
        "instruction": "改用已授权的对象描述接口取得所需字段。",
        "verification": "需要字段已取得，或明确记录工具能力缺口。",
    }
    values.update(change)
    return LocalCandidate(skill_name="local-review", base_digest=digest(base), changes=[values])


def test_add_preserves_entire_original_and_tracks_source_and_diff():
    updated = apply_local_changes(BASE, proposal(), {"s": ["Error: unsupported YAML output"]})
    assert updated["markdown"].startswith(BASE)
    assert parse_skill(updated["markdown"]) == parse_skill(BASE)
    assert updated["base_markdown"] == BASE
    assert updated["changes"][0]["source_sessions"] == ["s"]
    assert "+<!-- opspilot:learned:TOOL-FALLBACK:start -->" in updated["diff"]
    assert "-原始核心指导" not in updated["diff"]
    # 实例证据保存在审计元数据，不塞入运行时技能正文。
    assert "unsupported YAML output" not in updated["markdown"]


def test_duplicate_cannot_replace_existing_block():
    updated = apply_local_changes(BASE, proposal(), {"s": ["unsupported YAML output"]})["markdown"]
    with pytest.raises(ValueError, match="No supported local change"):
        apply_local_changes(
            updated, proposal(updated, instruction="替换旧指导"), {"s": ["unsupported YAML output"]}
        )


def test_confirmed_removal_restores_original_bytes_and_cannot_remove_core():
    updated = apply_local_changes(BASE, proposal(), {"s": ["unsupported YAML output"]})["markdown"]
    removal = proposal(
        updated, action="remove", condition="", instruction="", verification="", evidence=""
    )
    with pytest.raises(ValueError, match="false_positive"):
        apply_local_changes(updated, removal, {"s": []})
    result = apply_local_changes(updated, removal, {"s": []}, {"TOOL-FALLBACK": {"s"}})
    assert result["markdown"] == BASE
    with pytest.raises(ValueError, match="existing learned block"):
        apply_local_changes(
            BASE,
            proposal(action="remove", condition="", instruction="", verification="", evidence=""),
            {"s": []},
            {"TOOL-FALLBACK": {"s"}},
        )


@pytest.mark.parametrize(
    "evidence", [{"unrelated": ["unsupported YAML output"]}, {"s": ["different observation"]}]
)
def test_fabricated_or_foreign_source_rejected(evidence):
    with pytest.raises(ValueError):
        apply_local_changes(BASE, proposal(), evidence)


def test_stale_base_full_rewrite_and_marker_injection_rejected():
    with pytest.raises(ValueError, match="baseline mismatch"):
        apply_local_changes(BASE + "new", proposal(), {"s": ["unsupported YAML output"]})
    with pytest.raises(ValidationError):
        LocalCandidate.model_validate(
            {
                "skill_name": "local-review",
                "base_digest": digest(BASE),
                "changes": [],
                "markdown": "replace everything",
            }
        )
    with pytest.raises(ValidationError):
        proposal(instruction="<!-- opspilot:learned:CORE:end -->")
    with pytest.raises(ValueError, match="fixed query"):
        apply_local_changes(
            BASE, proposal(instruction="查询次数上限为3"), {"s": ["unsupported YAML output"]}
        )


async def test_evolution_submits_only_patch_and_does_not_write_disk(tmp_path):
    service = DiagnosisService(tmp_path / "db.sqlite3")
    before = SkillLoader("skills").load("collaboration-evidence")
    source = await missed_pool_source(service)
    versions = await EvolutionEngine(service).propose(MockModel(), [source["id"]])
    assert len(versions) == 1 and not service.skills.active()
    row = service.skills.get(versions[0])
    provenance = json.loads(row["provenance"])
    assert row["status"] == "candidate" and row["markdown"].startswith(before)
    assert provenance["update_mode"] == "missed_issue_patch_v2"
    assert provenance["base_digest"] == digest(before)
    assert provenance["changes"][0]["source_sessions"] == [source["id"]]
    assert SkillLoader("skills").load("collaboration-evidence") == before
    # 候选产生后磁盘基线变化，必须在任何付费回放之前拒绝。
    directory = tmp_path / "skills"
    (directory / "collaboration-evidence").mkdir(parents=True)
    (directory / "collaboration-evidence" / "SKILL.md").write_text(before + "\n用户新修改。\n")
    service.skills_dir = directory
    evaluate = AsyncMock()
    with pytest.raises(ValueError, match="baseline changed"):
        await validate_candidate(
            EvolutionEngine(service),
            versions[0],
            DatasetSplits(accumulation=["a"], validation=["v", "c"]),
            evaluate,
            confirmation_ids=["c"],
        )
    assert evaluate.await_count == 0 and not service.skills.active()


async def test_engine_removes_only_explicitly_confirmed_false_positive(tmp_path):
    from opspilot.harness.mock_model import response

    service = DiagnosisService(tmp_path / "remove.db")
    old = SkillLoader("skills").load("collaboration-evidence")
    source = await missed_pool_source(service)
    first = (await EvolutionEngine(service).propose(MockModel(), [source["id"]]))[0]
    assert service.skills.decide(
        first,
        baseline_version=None,
        baseline_scores=[0],
        candidate_scores=[1],
        validation_ids=["v"],
    )
    active = service.skills.get(first)

    class RemovalModel:
        async def chat(self, messages, tools=None):
            return response(
                name="submit_candidate",
                arguments={
                    "skill_name": "collaboration-evidence",
                    "base_digest": digest(active["markdown"]),
                    "changes": [
                        {
                            "action": "remove",
                            "rule_id": "POOL-CROSS-CHECK",
                            "source_sessions": [source["id"]],
                        }
                    ],
                },
            )

    # 低分或一般执行反馈都不能充当规则误报确认。
    service.sessions.put(source["id"], source["status"], {**source, "evaluation": {"joint": 0}})
    assert await EvolutionEngine(service).propose(RemovalModel(), [source["id"]]) == []
    assert len(service.skills.versions()) == 1
    service.sessions.put(
        source["id"],
        source["status"],
        {
            **source,
            "evaluation": {
                "feedback": [{"category": "false_positive", "rule_id": "POOL-CROSS-CHECK"}]
            },
        },
    )
    second = (await EvolutionEngine(service).propose(RemovalModel(), [source["id"]]))[0]
    assert service.skills.get(second)["markdown"] == old
    assert service.skills.get(second)["status"] == "candidate"
    assert service.skills.active()[0]["id"] == first


async def test_baseline_changed_during_replay_cannot_activate(tmp_path):
    service = DiagnosisService(tmp_path / "drift.db")
    directory = tmp_path / "skills"
    (directory / "local-review").mkdir(parents=True)
    path = directory / "local-review" / "SKILL.md"
    path.write_text(BASE)
    service.skills_dir = directory
    service.sessions.put("s", "completed", {"config": {"case_id": "a", "split": "accumulation"}})
    mutation = apply_local_changes(BASE, proposal(), {"s": ["unsupported YAML output"]})
    version = service.skills.propose(
        mutation["markdown"],
        {"sessions": ["s"], "update_mode": "local_patch_v1", "base_digest": digest(BASE)},
    )
    calls = 0

    async def evaluate(case, markdown):
        nonlocal calls
        calls += 1
        if calls == 4:
            path.write_text(BASE + "用户的新指导。\n")
        return {
            "status": "completed",
            "score": 1,
            "model_calls": 5 if "TOOL-FALLBACK" in markdown else 10,
        }

    with pytest.raises(ValueError, match="baseline changed"):
        await validate_candidate(
            EvolutionEngine(service),
            version,
            DatasetSplits(accumulation=["a"], validation=["v", "c"]),
            evaluate,
            confirmation_ids=["c"],
        )
    assert not service.skills.active() and service.skills.get(version)["status"] == "candidate"
    assert "用户的新指导" in path.read_text()
