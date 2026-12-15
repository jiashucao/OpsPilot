import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from test_console_evaluation import benchmark, fake_model, seed

from opspilot.api.app import create_app
from scripts import quota_skill_trial as trial


def test_quota_trial_mock_review_proposal_validation_and_activation(tmp_path, monkeypatch):
    """脚本模型只验证核心链路，不是任何真实效果证据。"""
    Client = fake_model(monkeypatch)
    root = benchmark(tmp_path)
    for case in ["d", "e"]:
        p = root / "benchmark" / case
        p.mkdir()
        (p / "metadata.json").write_text((root / "benchmark/v/metadata.json").read_text())
    hashes = {}
    for case in ["v", "c", "d", "e"]:
        p = root / "benchmark" / case / "tool_cache.json"
        p.write_text("{}")
        hashes[case] = hashlib.sha256(b"{}").hexdigest()
    directory = tmp_path / "trial"
    directory.mkdir()
    app = create_app(directory / "sessions.sqlite3")
    seed(app, "source", split="accumulation", fault_type="unknown")
    original = Client.chat

    async def chat(self, *args, **kwargs):
        result = await original(self, *args, **kwargs)
        for call in result.message.tool_calls or []:
            if call.function.name == "spawn_agent":
                args = json.loads(call.function.arguments)
                args["skills"] = ["diagnostic-evidence", "collaboration-evidence"]
                call.function.arguments = json.dumps(args)
        return result

    monkeypatch.setattr(Client, "chat", chat)
    from opspilot.api import workflows

    monkeypatch.setattr(trial, "LLMClient", Client)
    monkeypatch.setattr(trial, "CloudOpsEnvironment", workflows.CloudOpsEnvironment)
    monkeypatch.setattr(trial, "FAMILY", "connection_pool_exhaustion")
    monkeypatch.setattr(
        trial,
        "Settings",
        lambda: SimpleNamespace(model_copy=lambda **_: SimpleNamespace(llm_model="configured")),
    )
    plan = {
        "root": str(root),
        "source_hash": trial.source_digest(),
        "runner_hash": hashlib.sha256(Path(trial.__file__).read_bytes()).hexdigest(),
        "model": "configured",
        "source_case": "a",
        "source_session": "source",
        "cases": ["v", "c", "d", "e"],
        "discovery": ["v", "c"],
        "confirmation": ["d", "e"],
        "prior_sessions": ["source"],
        "snapshot_hashes": hashes,
        "config": {
            "mode": "evolved",
            "explicit_feedback": False,
            "worker_timeout": 5,
            "timeout": 5,
            "split": "validation",
        },
    }
    trial.save(directory / "plan.json", plan)
    asyncio.run(trial.run(directory))
    result = json.loads((directory / "RESULT.json").read_text())
    assert result["status"] == "completed" and result["completed"] == 8
    assert result["validation"]["accepted"]
    assert result["groups"]["baseline"]["joint_correct"] == 0
    assert result["groups"]["candidate"]["joint_correct"] == 4
    assert all(r["injected_workers"] > 0 for r in result["runs"])
    calls = Client.calls
    import pytest

    with pytest.raises(ValueError, match="No implicit"):
        asyncio.run(trial.run(directory))
    assert Client.calls == calls
