"""回归真实实验发现的漏接：有Skill目录时不能悄悄省略加载。"""

import hashlib
import json

from opspilot.environments.mock import MockEnvironment
from opspilot.evolution.skills import SkillLoader
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.master import Master
from opspilot.orchestration.service import DiagnosisService, RunConfig


async def test_spawn_requires_deliberate_selection_and_injects_chosen_skill():
    loader = SkillLoader("skills")
    master = Master(MockModel(), MockEnvironment(), None, skill_loader=loader)
    args = {"name": "worker", "system_prompt": "核查", "task": "检查日志", "tools": ["query_logs"]}
    result = await master.registry.execute(
        "spawn_agent", json.dumps(args), master.registry.names(), 1
    )
    assert not result["ok"] and not master.scheduler.workers
    args["skills"] = ["diagnostic-evidence"]
    result = await master.registry.execute(
        "spawn_agent", json.dumps(args), master.registry.names(), 1
    )
    assert result["ok"]
    assert (
        loader.load("diagnostic-evidence") in master.scheduler.workers["worker"].spec.system_prompt
    )
    await master.scheduler.close()


async def test_version_content_digest_is_persisted_for_real_injection(tmp_path):
    service = DiagnosisService(tmp_path / "db.sqlite3")
    original = SkillLoader("skills").load("diagnostic-evidence")
    override = original + "\n这是当前候选的局部检查经验。\n"
    result = await service.run(
        MockModel(),
        MockEnvironment(),
        RunConfig(mode="evolved", explicit_feedback=False),
        skill_overrides=[override],
    )
    loaded = [
        e["data"]
        for e in service.events.session_events(result["id"])
        if e["kind"] == "skills_loaded"
    ]
    assert len(loaded) == 2 and all(e["injected_into_system_prompt"] for e in loaded)
    assert all(
        e["skills"]
        == [
            {"name": "diagnostic-evidence", "digest": hashlib.sha256(override.encode()).hexdigest()}
        ]
        for e in loaded
    )
