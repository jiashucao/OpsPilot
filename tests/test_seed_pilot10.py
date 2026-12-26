"""复用迁移与旧版本标注；完全合成记录，不访问模型或真实Benchmark。"""

import hashlib
import json
import sqlite3

import pytest

from opspilot.harness.agent import AgentEvent
from opspilot.persistence.evaluations import EvaluationStore
from opspilot.persistence.events import SQLiteEventStore
from opspilot.persistence.sessions import Sessions
from scripts import run_baseline_v2 as batch
from scripts import run_pilot10 as pilot
from scripts.seed_pilot10 import seed


@pytest.fixture
def source(tmp_path, monkeypatch):
    cases = [
        {"case_id": f"synthetic/fixture/{i}", "query": "Synthetic case", "split": "accumulation"}
        for i in range(30)
    ]
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(
        json.dumps(
            {
                "root": str(tmp_path / "no-dataset"),
                "cases": cases,
                "splits": {
                    "accumulation": [c["case_id"] for c in cases],
                    "validation": [],
                    "test": [],
                },
            }
        )
    )
    monkeypatch.setattr(pilot, "CASE_IDS", tuple(c["case_id"] for c in cases[:10]))
    current = {
        "source_sha256": "synthetic-new",
        "dependencies": {},
        "skill_digests": {},
        "model_settings": {"model": "MockModel"},
        "python": "fixture",
    }
    monkeypatch.setattr(pilot, "fingerprint", lambda execution: current)
    old = {**current, "source_sha256": "synthetic-old"}
    db = tmp_path / "source.sqlite3"
    manifest = {
        "version": "baseline-v2-batch-v1",
        "execution": "mock",
        "cases": cases[:10],
        "benchmark_root": str(tmp_path / "no-dataset"),
        "mode": "feedback",
        "split": "accumulation",
        "fingerprint": old,
        "batch_metadata": pilot.BATCH_METADATA,
    }
    batch.prepare_database(db, cases[:10], manifest)
    sessions, events, scores = Sessions(db), SQLiteEventStore(db), EvaluationStore(db)
    for i, (status, correct) in enumerate(
        [("completed", 1), ("completed", 1), ("completed", 0), ("failed", 0), ("cancelled", None)]
    ):
        sid = f"fixture-{i}"
        payload = {
            "query": cases[i]["query"],
            "config": {
                "case_id": cases[i]["case_id"],
                "split": "accumulation",
                "mode": "feedback",
                "timeout": 600,
            },
            "environment": "MockEnvironment",
            "report": {"synthetic": True} if status == "completed" else None,
            "evaluation": {
                "status": "completed",
                "joint_accuracy": correct,
                "method": "synthetic_fixture",
            },
            "metrics": {"tokens": 100, "usage_complete": True},
        }
        sessions.put(sid, status, payload)
        events.append(
            AgentEvent(
                sid, "master", "baseline_episode_started", 0, {"session_id": sid, "provenance": old}
            )
        )
        scores.append(sid, "synthetic-digest", payload["evaluation"])
    return db, plan_path


def test_seed_preserves_raw_records_and_separates_old_usage(source, tmp_path):
    old, plan = source
    target = tmp_path / "new.sqlite3"
    before = hashlib.sha256(old.read_bytes()).hexdigest()
    result = seed(old, target, plan, execution="mock", allow_previous_version=True)
    assert len(result["reused_cases"]) == 2 and len(result["remaining_cases"]) == 8
    assert hashlib.sha256(old.read_bytes()).hexdigest() == before
    with sqlite3.connect(old) as a, sqlite3.connect(target) as b:
        for table, session_column in [
            ("sessions", "id"),
            ("agent_events", "json_extract(data,'$.session_id')"),
            ("session_evaluations", "session_id"),
        ]:
            for sid in ["fixture-0", "fixture-1"]:
                assert (
                    a.execute(f"SELECT * FROM {table} WHERE {session_column}=?", (sid,)).fetchall()
                    == b.execute(
                        f"SELECT * FROM {table} WHERE {session_column}=?", (sid,)
                    ).fetchall()
                )
        origins = [
            json.loads(r[0]) for r in b.execute("SELECT payload FROM pilot_reused_successes")
        ]
        assert all(not r["same_current_version_and_config"] for r in origins)
    value = pilot.summary(target)
    assert value["reused_success_count"] == 2
    assert value["reused_recorded_tokens"] == 200 and value["recorded_tokens"] == 0
    assert value["scored_sessions"] == 0 and value["current_version_sessions"] == 0


def test_reused_cases_are_skipped_remaining_eight_mock_runs(source, tmp_path, monkeypatch):
    old, plan = source
    target = tmp_path / "new.sqlite3"
    seed(old, target, plan, execution="mock", allow_previous_version=True)

    def forbid(*args):
        raise AssertionError("Real calls forbidden")

    monkeypatch.setattr(batch, "real_case", forbid)
    result = pilot.run(plan, target, execution="mock")
    assert result["started"] == 8 and result["skipped"] == 2
    value = pilot.summary(target)
    assert value["recorded_cases"] == 10
    assert value["current_version_sessions"] == value["reports"] == 8
    assert value["reused_success_count"] == 2 and value["scored_sessions"] == 0
    assert value["recorded_tokens"] == 8 * 150
    assert pilot.run(plan, target, execution="mock", runner=forbid)["skipped"] == 10


def test_prior_version_needs_explicit_opt_in(source, tmp_path):
    old, plan = source
    target = tmp_path / "new.sqlite3"
    with pytest.raises(ValueError, match="版本"):
        seed(old, target, plan, execution="mock")
    assert not target.exists()


def test_existing_database_never_overwritten(source, tmp_path):
    old, plan = source
    before = old.read_bytes()
    with pytest.raises(ValueError, match="覆盖"):
        seed(old, old, plan, execution="mock", allow_previous_version=True)
    assert old.read_bytes() == before


def test_running_source_is_not_copied(source, tmp_path):
    old, plan = source
    with sqlite3.connect(old) as c:
        c.execute("UPDATE sessions SET status='running' WHERE id='fixture-4'")
    with pytest.raises(ValueError, match="仍在运行"):
        seed(old, tmp_path / "new.sqlite3", plan, execution="mock", allow_previous_version=True)


def test_real_mock_mixing_rejected_before_creating_target(source, tmp_path):
    old, plan = source
    target = tmp_path / "new.sqlite3"
    with pytest.raises(ValueError, match="混用"):
        seed(old, target, plan, execution="real", allow_previous_version=True)
    assert not target.exists()
