import json
from unittest.mock import AsyncMock

import pytest

from opspilot.evaluation.batch import deviation_flags, expectation_records, prepare
from opspilot.harness.budget import BudgetExceeded
from opspilot.harness.mock_model import response
from scripts.full_benchmark import BatchModel


def test_prepare_splits_cover_all_cases_and_lock_prior_development(tmp_path):
    root = tmp_path / "dataset"
    for category in ["startup", "service"]:
        for index in range(1, 11):
            path = root / "benchmark" / "boutique" / category / str(index)
            path.mkdir(parents=True)
            (path / "metadata.json").write_text(
                json.dumps({"namespace": "boutique", "query": "Service unavailable"})
            )
    plan = prepare(root, tmp_path / "batch")
    assert len(plan["cases"]) == 20
    all_ids = [case for group in plan["splits"].values() for case in group]
    assert len(all_ids) == len(set(all_ids)) == 20
    assert "boutique/startup/1" in plan["splits"]["accumulation"]
    assert "boutique/service/1" in plan["splits"]["accumulation"]
    assert plan["nominal_tokens"] is None
    assert plan["config"]["max_model_calls"] is None
    assert plan["config"]["max_tool_calls"] is None
    assert plan["config"]["max_steps"] is None
    assert plan["config"]["timeout"] is None


def test_holdout_not_ranked_and_flags_not_semantic_score():
    row = {"case_id": "c", "session_id": "s", "split": "test", "status": "failed", "feedback": []}
    assert deviation_flags(row) is None
    row["split"] = "validation"
    assert deviation_flags(row) is None
    row["split"] = "accumulation"
    row["evaluation_constraints"] = {"expected_type_in_catalog": False}
    result = deviation_flags(row)
    assert "execution_incomplete" in result["flags"]
    assert "type_catalog_mismatch" in result["flags"]
    assert "not a semantic distance" in result["note"]


async def test_batch_ledger_limits_every_model_request_and_persists_usage(tmp_path):
    client = AsyncMock()
    client.model = "mock"
    client.chat.return_value = response("done")
    ledger = {"tokens": 0, "requests": 0, "unknown_usage": False}
    model = BatchModel(client, ledger, tmp_path / "usage.json", 15)
    await model.chat([])
    with pytest.raises(BudgetExceeded):
        await model.chat([])
    assert client.chat.await_count == 1
    assert json.loads((tmp_path / "usage.json").read_text())["tokens"] == 15


async def test_missing_usage_is_recorded_without_stopping_requests(tmp_path):
    client = AsyncMock()
    client.model = "mock"
    reply = response("done")
    reply.usage = None
    client.chat.return_value = reply
    ledger = {"tokens": 0, "requests": 0, "unknown_usage": False}
    model = BatchModel(client, ledger, tmp_path / "usage.json", 100)
    await model.chat([])
    await model.chat([])
    assert client.chat.await_count == 2
    assert ledger["tokens"] == 0
    assert ledger["unknown_usage"]


def test_expectations_only_export_successful_delegations():
    events = [
        {
            "kind": "tool_requested",
            "run_id": "r",
            "data": {
                "call_id": "c",
                "name": "spawn_agent",
                "arguments": json.dumps(
                    {"name": "a", "task": "t", "hypothesis": "h", "expectation": "e"}
                ),
            },
        },
        {"kind": "tool_finished", "run_id": "r", "data": {"call_id": "c", "result": {"ok": True}}},
    ]
    assert expectation_records(events)[0]["expectation"] == "e"
    events[-1]["data"]["result"]["ok"] = False
    assert expectation_records(events) == []


def test_review_index_excludes_holdout_and_sorts_priority(tmp_path):
    from scripts.full_benchmark import write_review_index

    (tmp_path / "accumulation").mkdir()
    (tmp_path / "test").mkdir()
    for split, case, status in [
        ("accumulation", "a", "completed"),
        ("accumulation", "b", "failed"),
        ("test", "secret", "failed"),
    ]:
        row = {
            "case_id": case,
            "session_id": case,
            "split": split,
            "status": status,
            "feedback": [],
        }
        (tmp_path / split / (case + ".json")).write_text(json.dumps(row))
    write_review_index(tmp_path)
    rows = json.loads((tmp_path / "review_ranked.json").read_text())
    assert [row["case_id"] for row in rows] == ["b", "a"]
    assert "secret" not in str(rows)


async def test_mock_full_runner_records_results_stops_and_resumes(tmp_path, monkeypatch):

    import scripts.full_benchmark as runner
    from opspilot.environments.mock import MockEnvironment
    from opspilot.harness.mock_model import MockModel

    root = tmp_path / "dataset"
    for index in [1, 2]:
        case = root / "benchmark" / "boutique" / "startup" / str(index)
        case.mkdir(parents=True)
        (case / "metadata.json").write_text(
            json.dumps({"namespace": "boutique", "query": "Synthetic"})
        )
    directory = tmp_path / "batch"
    prepare(root, directory)

    class Settings:
        llm_model = "mock"

        def model_copy(self, **kwargs):
            return self

    class Client:
        model = "mock"

        def __init__(self, settings):
            self.inner = MockModel()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def chat(self, *args, **kwargs):
            return await self.inner.chat(*args, **kwargs)

    class Environment(MockEnvironment):
        fault_types = ("connection_pool_exhaustion", "unknown")

        def __init__(self, root, case_id, query):
            self.query = query

    class Evaluator:
        def __init__(self, root):
            pass

        def evaluate(self, *args):
            return {"joint_accuracy": 1, "process": {"process_complete": True}}

        def reference(self, *args):
            return {"root_cause": "connection_pool_exhaustion"}

    monkeypatch.setattr(runner, "Settings", Settings)
    monkeypatch.setattr(runner, "LLMClient", Client)
    monkeypatch.setattr(runner, "CloudOpsEnvironment", Environment)
    monkeypatch.setattr(runner, "CloudOpsEvaluator", Evaluator)
    (directory / "usage.json").write_text(
        json.dumps(
            {"tokens": 0, "requests": 0, "unknown_usage": True, "cost_micro_cny": 999_000_000}
        )
    )
    await runner.run(directory, 150)
    progress = json.loads((directory / "progress.json").read_text())
    assert progress["completed"] == 1 and progress["state"] == "token_stop_line"
    assert progress["usage_complete"] is False
    assert "max_cost_cny" not in progress and "conservative_cost_cny" not in progress
    await runner.run(directory, 1000)
    progress = json.loads((directory / "progress.json").read_text())
    assert progress["completed"] == 2 and progress["state"] == "completed"
    state = json.loads((directory / "state.json").read_text())
    assert len([k for k in state if not k.startswith("_")]) == 2


async def test_three_concurrent_requests_not_rejected_by_cost_or_reservations(tmp_path):
    import asyncio

    entered = 0
    all_entered = asyncio.Event()
    release = asyncio.Event()

    async def pending(**kwargs):
        nonlocal entered
        entered += 1
        if entered == 3:
            all_entered.set()
        await release.wait()
        return response("done")

    client = AsyncMock()
    client.model = "mock"
    client.chat.side_effect = pending
    # 即使旧账本有很大的历史费用字段，也不参与准入判断。
    ledger = {"tokens": 0, "requests": 0, "unknown_usage": False, "cost_micro_cny": 999_000_000}
    model = BatchModel(client, ledger, tmp_path / "usage.json", 1000)
    tasks = [asyncio.create_task(model.chat([])) for _ in range(3)]
    try:
        await asyncio.wait_for(all_entered.wait(), timeout=1)
        assert ledger["in_flight"] == 3
    finally:
        release.set()
        await asyncio.gather(*tasks)
    assert ledger["in_flight"] == 0
    assert ledger["tokens"] == 45
    assert ledger["cost_micro_cny"] == 999_000_000
    assert client.chat.await_count == 3


async def test_failed_request_preserves_usage_uncertainty_but_allows_next_request(tmp_path):
    client = AsyncMock()
    client.model = "mock"
    client.chat.side_effect = [RuntimeError("network failed"), response("done")]
    ledger = {"tokens": 0, "requests": 0, "unknown_usage": False}
    model = BatchModel(client, ledger, tmp_path / "usage.json", 1000)
    with pytest.raises(RuntimeError):
        await model.chat([])
    assert ledger["unknown_usage"] and ledger["in_flight"] == 0
    await model.chat([])
    saved = json.loads((tmp_path / "usage.json").read_text())
    assert saved["unknown_usage"] and saved["in_flight"] == 0
    assert saved["tokens"] == 15 and saved["requests"] == 2
