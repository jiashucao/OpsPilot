"""新批次启动/续跑验收；合成计划与Mock，不读取真实案例工具或发API请求。"""

import fcntl
import json
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest

from opspilot.persistence.sessions import Sessions
from scripts import run_baseline_v2 as batch


@pytest.fixture
def plan_file(tmp_path):
    cases = [
        {
            "case_id": f"synthetic/fixture/{i}",
            "query": "Synthetic slow service.",
            "split": "accumulation",
        }
        for i in range(30)
    ]
    value = {
        "root": str(tmp_path / "not-a-real-benchmark"),
        "cases": cases,
        "splits": {"accumulation": [c["case_id"] for c in cases], "validation": [], "test": []},
    }
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(value))
    return path


def fake_runner(seen, *, status="completed"):
    def run(case, db, root, fd):
        seen.append(case["case_id"])
        Sessions(db).put(
            f"session-{len(seen)}",
            status,
            {
                "config": {"case_id": case["case_id"], "mode": "feedback", "split": "accumulation"},
                "environment": "MockEnvironment",
            },
        )
        return 1 if status == "failed" else 0

    return run


def test_dry_run_checks_thirty_without_creating_database(plan_file, tmp_path, monkeypatch, capsys):
    db = tmp_path / "must-not-exist.sqlite3"
    monkeypatch.setattr(
        sys, "argv", ["launcher", "--dry-run", "--plan", str(plan_file), "--db", str(db)]
    )
    batch.main()
    assert json.loads(capsys.readouterr().out)["count"] == 30
    assert not db.exists() and not db.with_suffix(".sqlite3.lock").exists()


def test_plan_validation_rejects_duplicate_or_wrong_split(plan_file):
    value = json.loads(plan_file.read_text())
    value["cases"][0]["split"] = "test"
    plan_file.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="30"):
        batch.load_plan(plan_file)


def test_mock_thirty_adopts_existing_case_and_resume_changes_no_sessions(
    plan_file, tmp_path, monkeypatch
):
    def forbid(*_, **__):
        raise AssertionError("Real subprocess forbidden in Mock integration")

    monkeypatch.setattr(batch, "real_case", forbid)
    cases = batch.load_plan(plan_file)["cases"]
    db = tmp_path / "mock.sqlite3"
    assert batch.mock_case(cases[0], db, tmp_path, 0) == 0
    first = batch.recorded_sessions(db)[0]
    result = batch.run_batch(plan_file, db, execution="mock")
    assert result["started"] == 29 and result["skipped"] == 1 and result["recorded_cases"] == 30
    rows = batch.recorded_sessions(db)
    assert next(r for r in rows if r["id"] == first["id"]) == first
    assert all(
        r["environment"] == "MockEnvironment" and r["evaluation"]["status"] == "not_applicable"
        for r in rows
    )
    again = batch.run_batch(plan_file, db, execution="mock", runner=forbid)
    assert again["started"] == 0 and again["skipped"] == 30
    assert batch.recorded_sessions(db) == rows


def test_interrupt_preserves_cancelled_case_and_failure_cases_are_never_retried(
    plan_file, tmp_path
):
    db = tmp_path / "resume.sqlite3"
    seen = []
    store = fake_runner(seen, status="cancelled")

    def interrupted(*args):
        store(*args)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        batch.run_batch(plan_file, db, execution="mock", runner=interrupted)
    assert len(seen) == 1
    result = batch.run_batch(
        plan_file, db, execution="mock", runner=fake_runner(seen, status="failed")
    )
    assert result["started"] == 29 and result["skipped"] == 1 and result["nonzero_exits"] == 29
    assert len(seen) == len(set(seen)) == 30

    def forbid(*_):
        raise AssertionError("Failed or cancelled case must not be retried")

    assert batch.run_batch(plan_file, db, execution="mock", runner=forbid)["skipped"] == 30


def test_reserved_without_session_is_not_retried_after_interruption(plan_file, tmp_path):
    db = tmp_path / "reservation.sqlite3"

    def interrupted(*_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        batch.run_batch(plan_file, db, execution="mock", runner=interrupted)
    seen = []
    result = batch.run_batch(plan_file, db, execution="mock", runner=fake_runner(seen))
    assert result["started"] == 29 and result["recorded_cases"] == 29
    assert result["attempts_without_session"] == ["synthetic/fixture/0"]
    assert "synthetic/fixture/0" not in seen


def test_no_session_stops_batch_instead_of_launching_thirty_failures(plan_file, tmp_path):
    db = tmp_path / "no-session.sqlite3"
    seen = []

    def fail(case, *_):
        seen.append(case["case_id"])
        return 1

    with pytest.raises(RuntimeError, match="未生成会话"):
        batch.run_batch(plan_file, db, execution="mock", runner=fail)
    assert len(seen) == 1
    with closing(sqlite3.connect(db)) as connection:
        assert (
            connection.execute("SELECT state FROM baseline_v2_attempts").fetchone()[0]
            == "no_session"
        )


def test_same_database_lock_blocks_concurrent_launch(plan_file, tmp_path):
    db = tmp_path / "locked.sqlite3"
    with db.with_suffix(".sqlite3.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match="重复启动"):
            batch.run_batch(plan_file, db, execution="mock")
    assert not db.exists()


def test_version_change_blocks_resume_before_new_work(plan_file, tmp_path, monkeypatch):
    db = tmp_path / "version.sqlite3"
    monkeypatch.setattr(batch, "fingerprint", lambda: {"version": "one"})

    def stop(*_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        batch.run_batch(plan_file, db, execution="mock", runner=stop)
    monkeypatch.setattr(batch, "fingerprint", lambda: {"version": "two"})
    with pytest.raises(ValueError, match="已变"):
        batch.run_batch(plan_file, db, execution="mock", runner=stop)


def test_history_and_real_database_are_protected_from_mock(plan_file):
    with pytest.raises(ValueError, match="历史"):
        batch.run_batch(plan_file, batch.DEFAULT_PLAN.parent / "runs.sqlite3", execution="real")
    with pytest.raises(ValueError, match="Mock不能"):
        batch.run_batch(plan_file, batch.PROJECT / "results/baseline-v2.sqlite3", execution="mock")


def test_real_command_uses_same_interpreter_and_argument_array_only(monkeypatch, tmp_path):
    seen = {}

    def capture(command, **kwargs):
        seen.update(command=command, **kwargs)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(batch.subprocess, "run", capture)
    case = {"case_id": "synthetic/fixture/0", "query": "Literal 'quote' $(not-a-command)"}
    assert batch.real_case(case, tmp_path / "v2.sqlite3", tmp_path, 42) == 0
    assert seen["command"][:3] == [sys.executable, "-m", "opspilot.cli"]
    assert seen["command"][-1] == case["query"]
    assert "--real" in seen["command"] and "feedback" in seen["command"]
    assert seen["pass_fds"] == (42,) and "shell" not in seen
