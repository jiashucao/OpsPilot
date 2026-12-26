"""验证基线记录可追溯、无答案泄漏、保留并发语义；所有执行仅用Mock。"""

import asyncio
import hashlib
import json
import sqlite3
from typing import ClassVar

import pytest

from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.environments.mock import MockEnvironment
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService, RunConfig
from opspilot.persistence.baseline import COST_FIELDS, TRACE_VERSION, provenance
from scripts.export_baseline import export_baseline, load_baseline


def selected(events, kind):
    return [event for event in events if event["kind"] == kind]


@pytest.mark.parametrize("mode", ["single", "fixed", "dynamic", "feedback"])
async def test_episode_costs_match_session_and_decisions_point_to_actual_model_input(
    tmp_path, mode
):
    service = DiagnosisService(tmp_path / "trace.sqlite3")
    row = await service.run(MockModel(), MockEnvironment(), RunConfig(mode=mode))
    assert row["status"] == "completed" and row["baseline_trace_version"] == TRACE_VERSION
    trace = row["baseline_trace"]
    assert trace["cost_reconciliation"] == {
        "admitted_model_calls": True,
        "unadmitted_request_events": 0,
        "known_tokens": True,
        "handler_attempts": True,
        "cache_hits": True,
    }
    assert (
        trace["cost"]["input_tokens"] + trace["cost"]["output_tokens"] == row["metrics"]["tokens"]
    )
    assert trace["cost"]["usage_complete"]
    events = service.events.session_events(row["id"])
    by_id = {event["id"]: event for event in events}
    starts, ends = (
        selected(events, "baseline_decision_started"),
        selected(events, "baseline_decision_closed"),
    )
    assert len(starts) == len(ends) == trace["decisions"]
    assert bool(starts) == (mode in {"dynamic", "feedback"})
    for start, end in zip(starts, ends):
        data = start["data"]
        assert data["decision_id"] == end["data"]["decision_id"]
        request = by_id[data["model_input_event_id"]]
        assert request["kind"] == "llm_requested"
        assert request["run_id"] == start["run_id"] and request["step"] == start["step"]
        assert request["data"]["messages"] and request["data"]["tool_schemas"]
        assert data["action_probability"] is data["action_log_prob"] is None
    for left, right in zip(ends, starts[1:]):
        assert left["data"]["next_state"] == right["data"]["state"]
    if starts:
        for key in COST_FIELDS:
            assert (
                sum(end["data"]["cost_delta"][key] for end in ends)
                == trace["cost"][key] - starts[0]["data"]["cost_before"][key]
            )
    assert DiagnosisService(service.db).sessions.get(row["id"])["baseline_trace"] == trace


async def test_masks_and_concurrent_task_links_do_not_fabricate_serial_actions(tmp_path):
    service = DiagnosisService(tmp_path / "concurrent.sqlite3")
    row = await service.run(MockModel(), MockEnvironment())
    records = load_baseline(service.db, row["id"], include_model_inputs=True)
    decisions = [r for r in records if r["type"] == "decision"]
    first = {a["action"]: a for a in decisions[0]["state"]["action_options"]["actions"]}
    assert first["workload_config"]["allowed"] and first["application_logs"]["allowed"]
    assert not first["source_code"]["allowed"] and not first["STOP"]["allowed"]
    assert not first["node_infrastructure"]["allowed"]
    assert all(not decision["training_transition_ready"] for decision in decisions)
    actions = [action for decision in decisions for action in decision["actions"]]
    dispatch = [action for action in actions if action["name"] == "spawn_agent"]
    links = [link for decision in decisions for link in decision["worker_links"]]
    assert len(dispatch) == len(links) == 2
    attempts = {attempt["attempt_id"] for attempt in row["task_attempts"]}
    for link in links:
        assert link["attempt_id"] in attempts
        assert any(
            action["call_key"] == link["dispatch_call"] and action["accepted"]
            for action in dispatch
        )
    assert actions[-1]["projected_action"] == "STOP" and actions[-1]["accepted"]
    assert all(r["reward"] is None for r in records if r["type"] in {"decision", "outcome"})


async def test_future_labels_and_case_category_are_not_inserted_into_policy_states(tmp_path):
    service = DiagnosisService(tmp_path / "labels.sqlite3")
    row = await service.run(
        MockModel(), MockEnvironment(), RunConfig(case_id="NEVER_USE_CASE_CATEGORY")
    )
    service.sessions.put(
        row["id"],
        row["status"],
        {
            **row,
            "evaluation": {
                "joint_accuracy": 0,
                "reference": {"component": "PRIVATE_GOLD_TARGET"},
                "scoring_version": "test-only",
            },
        },
    )
    records = load_baseline(service.db, row["id"], include_model_inputs=True)
    policy = json.dumps([record for record in records if record["type"] == "decision"])
    assert "PRIVATE_GOLD_TARGET" not in policy and "NEVER_USE_CASE_CATEGORY" not in policy
    assert records[-1]["evaluation"]["reference"]["component"] == "PRIVATE_GOLD_TARGET"
    assert not records[0]["training_split_allowed"]


async def test_read_only_export_is_exclusive_and_unscored_mock_has_no_reward(tmp_path):
    service = DiagnosisService(tmp_path / "export.sqlite3")
    row = await service.run(MockModel(), MockEnvironment())
    before = hashlib.sha256(service.db.read_bytes()).hexdigest()
    output = tmp_path / "trace.jsonl"
    result = export_baseline(service.db, row["id"], output)
    records = [json.loads(line) for line in output.read_text().splitlines()]
    assert result["records"] == len(records)
    assert records[-1]["reward_components"]["joint_accuracy"] is None
    assert "model_input" not in next(r for r in records if r["type"] == "decision")
    with pytest.raises(FileExistsError):
        export_baseline(service.db, row["id"], output)
    assert hashlib.sha256(service.db.read_bytes()).hexdigest() == before


async def test_cancellation_preserves_open_model_usage_and_truncation(tmp_path):
    started = asyncio.Event()

    class Blocked:
        async def chat(self, **_):
            started.set()
            await asyncio.Event().wait()

    service = DiagnosisService(tmp_path / "cancel.sqlite3")
    task = asyncio.create_task(service.run(Blocked(), MockEnvironment()))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = service.sessions.list()[0]
    trace = row["baseline_trace"]
    assert trace["truncated"] and not trace["terminated"]
    assert trace["termination_reason"] == "cancelled"
    assert trace["cost"]["pending_model_requests"] == 1 and not trace["cost"]["usage_complete"]
    assert trace["cost"]["admitted_model_calls"] == 1
    assert load_baseline(service.db, row["id"])[-1]["trace"]["status"] == "cancelled"


async def test_budget_rejection_is_not_an_extra_paid_request(tmp_path):
    row = await DiagnosisService(tmp_path / "budget.sqlite3").run(
        MockModel(), MockEnvironment(), RunConfig(max_model_calls=1)
    )
    trace = row["baseline_trace"]
    assert row["status"] == "failed" and trace["truncated"]
    assert trace["cost"]["admitted_model_calls"] == 1
    assert trace["cost_reconciliation"]["admitted_model_calls"]
    assert trace["cost_reconciliation"]["unadmitted_request_events"] >= 1
    assert trace["cost"]["pending_model_requests"] == 0 and trace["cost"]["usage_complete"]


async def test_failed_and_reused_dispatches_remain_distinct(tmp_path):
    from tests.test_feedback import ReplanningModel

    service = DiagnosisService(tmp_path / "followup.sqlite3")
    row = await service.run(ReplanningModel(), MockEnvironment(), RunConfig(mode="feedback"))
    records = load_baseline(service.db, row["id"])
    actions = [
        action for record in records if record["type"] == "decision" for action in record["actions"]
    ]
    finishes = [action for action in actions if action["projected_action"] == "STOP"]
    assert [action["accepted"] for action in finishes] == [False, True]
    links = [
        link
        for record in records
        if record["type"] == "decision"
        for link in record["worker_links"]
    ]
    assert len({link["attempt_id"] for link in links}) == 2
    assert records[-1]["feedback"][0]["followup_attempt_id"] == links[1]["attempt_id"]


async def test_multi_action_turn_keeps_rejected_duplicate_separate_from_real_dispatch(tmp_path):
    from copy import deepcopy

    from opspilot.harness.mock_model import response

    class DuplicateDispatchModel(MockModel):
        async def chat(self, messages, tools=None):
            if any(
                m["role"] == "system" and "你是微服务诊断 Master" in m["content"] for m in messages
            ):
                index = getattr(self, "index", 0)
                self.index = index + 1
                if index == 0:
                    reply = response(
                        name="spawn_agent",
                        arguments={
                            "name": "worker",
                            "expert_id": "workload_config",
                            "task": "合成观测",
                            "skills": ["diagnostic-evidence"],
                        },
                    )
                    duplicate = deepcopy(reply.message.tool_calls[0])
                    duplicate.id = "duplicate"
                    reply.message.tool_calls.append(duplicate)
                    return reply
                return response(
                    name="wait_agents" if index == 1 else "finish_diagnosis",
                    arguments={} if index == 1 else self.report(),
                )
            return await super().chat(messages, tools)

    service = DiagnosisService(tmp_path / "multi.sqlite3")
    row = await service.run(DuplicateDispatchModel(), MockEnvironment(), RunConfig(mode="dynamic"))
    assert row["status"] == "completed" and row["metrics"]["agents_created"] == 1
    decisions = [r for r in load_baseline(service.db, row["id"]) if r["type"] == "decision"]
    assert [a["accepted"] for a in decisions[0]["actions"]] == [True, False]
    link = decisions[0]["worker_links"][0]
    assert link["dispatch_call"] == decisions[0]["actions"][0]["call_key"]


def test_provenance_uses_whitelist_and_observation_hashes_not_answers(tmp_path):
    class Model:
        provenance: ClassVar[dict] = {
            "model": "offline",
            "endpoint_host": "example.invalid",
            "api_key": "NEVER_LOG_SECRET",
            "headers": {"authorization": "NEVER_LOG_SECRET"},
        }

    recorded = provenance(Model(), tmp_path / "no-skills")
    assert "NEVER_LOG_SECRET" not in json.dumps(recorded)
    assert len(recorded["source_sha256"]) == 64
    case = tmp_path / "benchmark/boutique/runtime/one"
    case.mkdir(parents=True)
    (case / "tool_cache.json").write_text("synthetic public snapshot")
    (case / "metadata.json").write_text("not valid JSON; must not be read")
    environment = CloudOpsEnvironment(tmp_path, "boutique/runtime/one", "public query")
    assert environment.provenance["observation_files_sha256"] == {
        "tool_cache.json": hashlib.sha256(b"synthetic public snapshot").hexdigest()
    }


def test_missing_or_legacy_database_is_not_created_or_reconstructed(tmp_path):
    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(sqlite3.OperationalError):
        load_baseline(missing, "missing")
    assert not missing.exists()
    service = DiagnosisService(tmp_path / "legacy.sqlite3")
    service.sessions.put(
        "old", "completed", {"config": {"mode": "dynamic"}, "report": MockModel.report()}
    )
    before = hashlib.sha256(service.db.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="Legacy session"):
        load_baseline(service.db, "old")
    assert hashlib.sha256(service.db.read_bytes()).hexdigest() == before
