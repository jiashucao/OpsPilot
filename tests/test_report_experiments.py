import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.mock_model import MockModel
from scripts import report_experiments as batch


def test_selection_is_stratified_and_excludes_prior_cases():
    pool = ["a/x/1", "a/x/2", "a/x/3", "b/y/1", "b/y/2"]
    chosen = batch.select_cases(pool, {"a/x/1"}, 1)
    assert len(chosen) == 2 and "a/x/1" not in chosen
    assert chosen == batch.select_cases(list(reversed(pool)), {"a/x/1"}, 1)


def test_failed_or_incomplete_pair_cannot_claim_resource_saving():
    def row(arm, state, score, tokens, complete):
        return {
            "study": "skill",
            "case_id": "a",
            "arm": arm,
            "status": state,
            "score": score,
            "evaluation": {
                "component_accuracy": score,
                "fault_type_accuracy": score,
                "joint_accuracy": score,
            },
            "metrics": {"tokens": tokens, "usage_complete": complete},
            "skill_injection": {"matching_worker_count": 1},
        }

    result = batch.comparisons(
        [row("baseline", "completed", 1, 100, True), row("candidate", "failed", 0, 1, False)]
    )["skill"]
    assert result["losses"] == 1
    assert result["complete_resource_pairs"] == 0
    assert result["complete_resource_savings"]["tokens"] is None


def test_mock_full_batch_persists_results_and_skips_all_completed_arms(tmp_path, monkeypatch):
    directory = tmp_path / "batch"
    directory.mkdir()
    (directory / "versions").mkdir()
    baseline = [p.read_text() for p in sorted(Path("skills").glob("*/SKILL.md"))]
    name = "diagnostic-evidence"
    old = next(m for m in baseline if batch.parse_skill(m)["name"] == name)
    markdown = old + "\nMock learning marker\n"
    candidate = {
        "name": name,
        "markdown": markdown,
        "digest": hashlib.sha256(markdown.encode()).hexdigest(),
        "provenance": json.dumps(
            {"missed_issues": [{"problem_family": "connection_pool_exhaustion"}]}
        ),
    }
    batch.save(directory / "versions/candidate.json", candidate)
    batch.save(directory / "versions/baseline.json", baseline)
    root = tmp_path / "benchmark-root"
    hashes = {}
    for case in ["a", "b"]:
        p = root / "benchmark" / case
        p.mkdir(parents=True)
        (p / "tool_cache.json").write_text("{}")
        hashes[case] = hashlib.sha256(b"{}").hexdigest()
        batch.save(
            p / "metadata.json",
            {
                "query": MockEnvironment.query,
                "result": {"fault_object": "checkout", "root_cause": "connection_pool_exhaustion"},
            },
        )
    plan = {
        "model": "test-model",
        "source_hash": batch.source_digest(),
        "runner_hash": hashlib.sha256(Path(batch.__file__).read_bytes()).hexdigest(),
        "config": {"timeout": 5, "worker_timeout": 5},
        "root": str(root),
        "snapshot_hashes": hashes,
        "skill_cases": ["b"],
        "discovery": ["b"],
        "confirmation": [],
        "planned": 4,
        "scope": "Mock wiring test",
        "tasks": [
            {"study": study, "case_id": case, "arm": arm}
            for study, case, arms in [
                ("feedback", "a", ["off", "on"]),
                ("skill", "b", ["baseline", "candidate"]),
            ]
            for arm in arms
        ],
    }
    batch.save(directory / "plan.json", plan)

    class Client(MockModel):
        calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def chat(self, *args, **kwargs):
            Client.calls += 1
            return await super().chat(*args, **kwargs)

    class Environment(MockEnvironment):
        def __init__(self, *_):
            pass

    monkeypatch.setattr(batch, "LLMClient", lambda _: Client())
    monkeypatch.setattr(batch, "CloudOpsEnvironment", Environment)
    monkeypatch.setattr(
        batch,
        "Settings",
        lambda: SimpleNamespace(model_copy=lambda **_: SimpleNamespace(llm_model="test-model")),
    )
    asyncio.run(batch.run(directory))
    result = json.loads((directory / "RESULT.json").read_text())
    assert result["status"] == "completed" and len(result["runs"]) == 4
    assert all(r["score"] == 1 for r in result["runs"])
    assert result["runs"][0]["feedback_effect"]["feedback_count"] == 0
    assert result["runs"][1]["feedback_effect"]["feedback_count"] > 0
    calls = Client.calls
    asyncio.run(batch.run(directory))
    assert Client.calls == calls
