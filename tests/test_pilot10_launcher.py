"""固定10例启动器；仅Mock，不执行真实模型/Benchmark。"""

import hashlib
import json
import sqlite3
import sys

import pytest

from scripts import run_baseline_v2 as batch
from scripts import run_pilot10 as pilot
from tests.test_baseline_v2_launcher import fake_runner


@pytest.fixture
def pilot_plan(tmp_path, monkeypatch):
    cases = [
        {
            "case_id": f"synthetic/fixture/{i}",
            "query": "Synthetic slow service.",
            "split": "accumulation",
        }
        for i in range(30)
    ]
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(
        json.dumps(
            {
                "root": str(tmp_path / "no-benchmark"),
                "cases": cases,
                "splits": {
                    "accumulation": [c["case_id"] for c in cases],
                    "validation": [],
                    "test": [],
                },
            }
        )
    )
    monkeypatch.setattr(
        pilot, "CASE_IDS", tuple(c["case_id"] for c in batch.load_plan(plan_file)["cases"][:10])
    )
    return plan_file


def test_dry_run_has_ten_without_creating_db(pilot_plan, tmp_path, monkeypatch, capsys):
    db = tmp_path / "absent.sqlite3"
    monkeypatch.setattr(
        sys, "argv", ["pilot", "--dry-run", "--plan", str(pilot_plan), "--db", str(db)]
    )
    pilot.main()
    assert len(json.loads(capsys.readouterr().out)["cases"]) == 10
    assert not db.exists()


def test_plan_rejects_nonaccumulation_subset(pilot_plan, monkeypatch):
    monkeypatch.setattr(pilot, "CASE_IDS", ("not-in-accumulation",) + pilot.CASE_IDS[1:])
    with pytest.raises(ValueError, match="积累集"):
        pilot.selected_cases(pilot_plan)


def test_ten_mock_resume_and_summary_never_start_real(pilot_plan, tmp_path, monkeypatch):
    def forbid(*args):
        raise AssertionError("No real calls")

    monkeypatch.setattr(batch, "real_case", forbid)
    db = tmp_path / "mock.sqlite3"
    result = pilot.run(pilot_plan, db, execution="mock")
    assert result["started"] == result["recorded_cases"] == 10
    rows = batch.recorded_sessions(db)
    assert all(r["environment"] == "MockEnvironment" for r in rows)
    assert all(r["evaluation"]["status"] == "not_applicable" for r in rows)
    result = pilot.run(pilot_plan, db, execution="mock", runner=forbid)
    assert result["started"] == 0 and result["skipped"] == 10
    assert batch.recorded_sessions(db) == rows
    value = pilot.summary(db)
    assert value["reports"] == 10 and value["scored_sessions"] == 0
    assert value["recorded_tokens"] == 1200


def test_interrupted_reservation_and_failed_cases_are_skipped(pilot_plan, tmp_path):
    db = tmp_path / "interrupted.sqlite3"

    def stop(*args):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        pilot.run(pilot_plan, db, execution="mock", runner=stop)
    seen = []
    result = pilot.run(pilot_plan, db, execution="mock", runner=fake_runner(seen, status="failed"))
    assert result["started"] == 9 and result["skipped"] == 1
    assert len(seen) == len(set(seen)) == 9
    assert pilot.summary(db)["attempts_without_session"] == 1
    assert pilot.run(pilot_plan, db, execution="mock", runner=stop)["skipped"] == 10


def test_historical_db_refused_without_writes(pilot_plan, tmp_path):
    db = tmp_path / "old.sqlite3"
    with sqlite3.connect(db) as c:
        c.execute("create table historical(value text)")
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="历史"):
        pilot.run(pilot_plan, db, execution="mock")
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_model_change_refuses_resume(pilot_plan, tmp_path, monkeypatch):
    db = tmp_path / "frozen.sqlite3"
    monkeypatch.setattr(pilot, "fingerprint", lambda execution: {"model": "one"})

    def stop(*args):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        pilot.run(pilot_plan, db, execution="mock", runner=stop)
    monkeypatch.setattr(pilot, "fingerprint", lambda execution: {"model": "two"})
    with pytest.raises(ValueError, match="已变"):
        pilot.run(pilot_plan, db, execution="mock", runner=stop)


def test_mock_cannot_write_real_default(pilot_plan):
    with pytest.raises(ValueError, match="Mock不能"):
        pilot.run(pilot_plan, pilot.DEFAULT_DB, execution="mock")


def test_held_out_overlap_is_rejected(pilot_plan):
    value = json.loads(pilot_plan.read_text())
    value["splits"]["test"] = [pilot.CASE_IDS[0]]
    pilot_plan.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="重叠"):
        pilot.selected_cases(pilot_plan)


def test_explicit_feedback_batch_and_mode_change_refuses_resume(pilot_plan, tmp_path):
    db = tmp_path / "feedback.sqlite3"
    result = pilot.run(pilot_plan, db, execution="mock", mode="feedback")
    assert result["started"] == 10
    rows = batch.recorded_sessions(db)
    assert all(r["config"]["mode"] == "feedback" and r["feedback"] for r in rows)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        pilot.run(pilot_plan, db, execution="mock")
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
