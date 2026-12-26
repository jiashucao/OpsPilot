"""默认关闭显式自反馈；五专家动态调度及显式选择反馈模式仍可用。"""

import pytest

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.master import Master
from opspilot.orchestration.service import DiagnosisService, RunConfig


def test_default_master_exposes_no_feedback_protocol():
    master = Master(MockModel(), MockEnvironment(), None)
    assert not master.feedback.enabled
    assert "spawn_agent" in master.available_tools()
    assert "submit_feedback" not in master.registry.names()
    assert "close_feedback" not in master.registry.names()
    continuation = master.protocol_continuation()
    assert "submit_feedback" not in continuation and "close_feedback" not in continuation
    assert "finish_diagnosis" in continuation


@pytest.mark.parametrize(
    "config,enabled",
    [
        (None, False),
        (RunConfig(mode="feedback"), True),
        (RunConfig(explicit_feedback=True), True),
        (RunConfig(mode="feedback", explicit_feedback=False), False),
    ],
)
async def test_default_and_explicit_feedback_are_persisted_and_match_exposed_tools(
    tmp_path, config, enabled
):
    service = DiagnosisService(tmp_path / "mock.sqlite3")
    row = await service.run(MockModel(), MockEnvironment(), config)
    assert row["status"] == "completed" and row["report"]["evidence"]
    assert bool(row["feedback"]) is enabled
    assert row["metrics"]["agents_created"] == 2
    assert row["metrics"]["model_calls"] == (10 if enabled else 8)
    requests = [
        e["data"]
        for e in service.events.session_events(row["id"])
        if e["kind"] == "llm_requested" and e["agent_name"] == "master"
    ]
    names = {t["function"]["name"] for r in requests for t in r["tool_schemas"]}
    assert ("submit_feedback" in names) is enabled
    assert ("close_feedback" in names) is enabled
    assert {"spawn_agent", "wait_agents", "finish_diagnosis"} <= names
