import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import BadRequestError

from opspilot.environments.mock import MockEnvironment
from opspilot.environments.taxonomy import normalize_fault_type, public_fault_types
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.budget import Budget, BudgetedModel, BudgetExceeded
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime
from opspilot.orchestration.master import Master, report_schema
from opspilot.orchestration.scheduler import Scheduler
from opspilot.orchestration.service import RunConfig
from scripts.full_benchmark import BatchModel


def test_catalog_uses_global_contract_without_case_answers(tmp_path):
    contracts = tmp_path / "agents/cloudops_agent/runtime/contracts.py"
    contracts.parent.mkdir(parents=True)
    contracts.write_text("# global public contract")
    knowledge = tmp_path / "fault_knowledge"
    knowledge.mkdir()
    (knowledge / "service_env_var_addr_mismatch.yaml").write_text("public knowledge")
    (tmp_path / "metadata.json").write_text("invalid private answer; must not be read")
    calls = []

    def load(root, module):
        calls.append(module)
        return SimpleNamespace(
            root_cause_list_str=(
                "- cpu_capacity_mismatch (Requires Target: APP): CPU capacity\n"
                "- node_network_packet_loss (Requires Target: NODE): packet loss"
            )
        )

    choices = public_fault_types(tmp_path, load)
    assert set(choices) == {
        "cpu_capacity_mismatch",
        "node_network_packet_loss",
        "service_env_var_address_mismatch",
        "unknown",
    }
    assert calls == ["agents.cloudops_agent.runtime.contracts"]


def test_name_matching_is_full_and_does_not_merge_distinct_causes():
    assert (
        normalize_fault_type("Service-Env-Var-Addr-Mismatch") == "service_env_var_address_mismatch"
    )
    assert normalize_fault_type("pvc_storageclass_mismatch") == "pvc_storage_class_mismatch"
    assert normalize_fault_type("cpu_capacity_mismatch_extra") != "cpu_capacity_mismatch"
    assert normalize_fault_type("incorrect_image_reference") != normalize_fault_type(
        "image_registry_dns_failure"
    )
    schema = report_schema(
        SimpleNamespace(fault_types=("service_env_var_address_mismatch", "unknown"))
    )
    report = {
        "component": "app/cart",
        "fault_type": "service_env_var_addr_mismatch",
        "summary": "observed",
        "evidence": ["configuration"],
    }
    assert schema.model_validate(report).fault_type == "service_env_var_address_mismatch"
    with pytest.raises(ValueError):
        schema.model_validate({**report, "fault_type": "anything_service_env_var_addr_mismatch"})


async def test_unlimited_tokens_still_counts_usage_and_limits_model_calls(tmp_path):
    config = RunConfig(max_tokens=None, worker_max_tokens=None)
    assert config.max_tokens is config.worker_max_tokens is None
    client = AsyncMock()
    client.model = "mock"
    reply = response("done")
    reply.usage.total_tokens = 1_000_000
    client.chat.return_value = reply
    ledger = {"tokens": 0, "requests": 0, "unknown_usage": False}
    batch = BatchModel(client, ledger, tmp_path / "usage.json", None)
    budget = Budget(max_tokens=None, max_model_calls=2)
    model = BudgetedModel(batch, budget)
    await model.chat([])
    await model.chat([])
    assert ledger["tokens"] == budget.tokens == 2_000_000
    with pytest.raises(BudgetExceeded):
        await model.chat([])
    master = Master(model, MockEnvironment(), None, worker_max_tokens=None, feedback=True)
    assert master.scheduler.convergence_reason() is None
    assert master.budget_state()["tokens_remaining"] is None


async def test_subtask_receives_expectation_and_returns_validated_response():
    reply = {
        "task_completion": "partial",
        "hypothesis_status": "CONTRADICTED",
        "summary": "CPU normal; suspect downstream",
        "actual_vs_expected": "Expected high CPU, observed low CPU",
        "evidence": ["query_metrics CPU=12%"],
        "gaps": ["Need downstream logs"],
    }
    client = AsyncMock()
    client.chat.return_value = response(json.dumps(reply))
    scheduler = Scheduler(client, MockEnvironment().registry(), None)
    scheduler.spawn(
        AgentSpec(name="worker", system_prompt="test", max_tokens=None),
        AgentTask(description="Check CPU"),
        "CPU saturated",
        "CPU above 90%",
    )
    results = await scheduler.wait([])
    assert results["worker"]["task_response"] == {
        **reply,
        "critical_findings": [],
        "decision_gaps": [],
    }
    sent = client.chat.call_args.kwargs["messages"]
    assert "CPU above 90%" in str(sent) and "CPU saturated" in str(sent)
    await scheduler.close()


async def test_unlimited_worker_does_not_summarize_due_to_token_usage():
    client = AsyncMock()
    first = response(name="query_metrics", arguments={"service": "checkout"})
    first.usage.total_tokens = 1_000_000
    client.chat.side_effect = [first, response("observed")]
    result = await AgentRuntime(client, MockEnvironment().registry()).run(
        AgentSpec(
            name="worker",
            system_prompt="test",
            tools=("query_metrics",),
            max_tokens=None,
            max_steps=4,
            summarize_at_fraction=0.75,
        ),
        AgentTask(description="diagnose"),
    )
    assert result.state == "completed"
    assert client.chat.call_args.kwargs["tools"]
    assert result.usage.total_tokens > 1_000_000


async def test_provider_failure_keeps_safe_status_without_exception_body():
    secret = "mock-secret-do-not-record"
    request = httpx.Request("POST", "https://mock.invalid/", headers={"Authorization": secret})
    error = BadRequestError(
        secret, response=httpx.Response(400, request=request), body={"key": secret}
    )
    client = AsyncMock()
    client.chat.side_effect = error
    result = await AgentRuntime(client, MockEnvironment().registry()).run(
        AgentSpec(name="test", system_prompt="test"), AgentTask(description="diagnose")
    )
    failure = next(e for e in result.events if e.kind == "llm_failed")
    assert failure.data == {
        "error_category": "provider_http_error",
        "http_status": 400,
        "graph_node": "model",
    }
    assert secret not in str(result.events)


def test_worker_response_only_accepts_json_and_preserves_comparison():
    from opspilot.harness.agent import TaskResponse

    value = {
        "task_completion": "partial",
        "hypothesis_status": "CONTRADICTED",
        "summary": "Observed low CPU",
        "actual_vs_expected": {"expected": "high", "actual": "low"},
        "evidence": ["observation " + str(i) for i in range(14)],
        "gaps": ["Need logs"],
    }
    raw = "任务回执：\n```json\n" + json.dumps(value) + "\n```"
    result = TaskResponse.from_answer(json.dumps(value))
    assert json.loads(result.actual_vs_expected) == value["actual_vs_expected"]
    assert len(result.evidence) == 14
    brief = result.brief()
    assert brief["evidence_count"] == 14 and len(brief["evidence"]) == 3
    assert brief["gaps"] == ["Need logs"]
    assert TaskResponse.from_answer(raw) == result
    with pytest.raises(ValueError):
        TaskResponse.from_answer(json.dumps({**value, "hypothesis_status": "invented_status"}))


def test_extra_structured_fields_do_not_discard_valid_receipt():
    from opspilot.harness.agent import TaskResponse

    value = {
        "task_completion": "completed",
        "hypothesis_status": "SUPPORTED",
        "summary": "Observed abnormal pod",
        "actual_vs_expected": "matches",
        "evidence": ["Pod Pending"],
        "gaps": [],
        "non_ready_restart_abnormal_resources": [{"pod": "test", "ready": False}],
        "summary_note": "Additional observed information",
    }
    result = TaskResponse.from_answer(json.dumps(value))
    assert result.model_dump() == {**value, "critical_findings": [], "decision_gaps": []}
    assert result.brief()["additional_field_count"] == 2
    assert "summary_note" in result.brief()["additional_fields"]
    with pytest.raises(ValueError):
        TaskResponse.from_answer(
            json.dumps({key: v for key, v in value.items() if key != "summary"})
        )


async def test_json_worker_does_not_send_raw_text_to_master(tmp_path):
    from opspilot.orchestration.policy import DelegationPolicy
    from opspilot.persistence.events import SQLiteEventStore

    value = {
        "task_completion": "completed",
        "hypothesis_status": "SUPPORTED",
        "summary": "Observed",
        "actual_vs_expected": "matches",
        "evidence": ["real observation"],
        "gaps": [],
    }
    client = AsyncMock()
    client.budget = None
    client.chat.side_effect = [
        response(json.dumps(value)),
        response("UNSTRUCTURED_PROSE"),
        response(json.dumps(value)),
    ]
    store = SQLiteEventStore(tmp_path / "events.sqlite3")
    master = Master(
        client, MockEnvironment(), store, policy=DelegationPolicy(enabled=False), feedback=True
    )
    master.scheduler.spawn(
        AgentSpec(name="valid", system_prompt="s", output_format="task_json"),
        AgentTask(description="t"),
    )
    valid = (await master.scheduler.wait([]))["valid"]
    assert valid["state"] == "completed" and valid["answer"] is None
    assert valid["task_response"] == {**value, "critical_findings": [], "decision_gaps": []}
    assert master.working_state()["agents"][0]["answer_excerpt"] is None
    master.scheduler.assign("valid", AgentTask(description="new task"), evidence_gap="Need logs")
    invalid = (await master.scheduler.wait([]))["valid"]
    assert invalid["state"] == "completed" and invalid["task_response"] == {
        **value,
        "critical_findings": [],
        "decision_gaps": [],
    }
    assert invalid["answer"] is None
    assert "UNSTRUCTURED_PROSE" not in str(master.working_state())
    assert "UNSTRUCTURED_PROSE" in str(store.get_events(invalid["run_id"]))
    await master.scheduler.close()


def test_structured_state_survives_oversized_recent_turn():
    from opspilot.harness.context import compact, prepare_context

    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "task"},
        {"role": "assistant", "content": "long narrative" * 1000},
        {"role": "tool", "tool_call_id": "x", "content": "raw text" * 1000},
    ]
    state = {"task_response": {"hypothesis_status": "CONTRADICTED", "gaps": ["Check DNS"]}}
    result, info = prepare_context(messages, 1000, state=state, recent_blocks=1)
    assert info["soft_target_exceeded"] and "Check DNS" in str(result)
    assert "CONTRADICTED" in str(result)
    assert next(m for m in result if m["role"] == "tool")["content"] == messages[-1]["content"]
    assert compact(messages, 1000) is None
