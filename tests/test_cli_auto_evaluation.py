"""CLI诊断后评分闭环；模型、环境、过程工具均为离线替身，不访问真实API。"""

import json
import sqlite3

import pytest

from opspilot import cli, config
from opspilot.environments.mock import MockEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.evaluation.session import evaluate_run
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService
from opspilot.persistence.evaluations import EvaluationStore, evaluation_digest
from scripts.export_baseline import load_baseline


@pytest.fixture
def offline_case(tmp_path, monkeypatch):
    case_id = "boutique/runtime/offline-fixture"
    root = tmp_path / "synthetic-benchmark"
    case = root / "benchmark" / case_id
    case.mkdir(parents=True)
    (case / "metadata.json").write_text(
        json.dumps(
            {
                "query": "PRIVATE_QUERY_NOT_FOR_AGENT",
                "result": {
                    "fault_object": "app/checkout",
                    "root_cause": "connection_pool_exhaustion",
                    "private_marker": "PRIVATE_GOLD_NOT_FOR_AGENT",
                },
            }
        )
    )
    calls = []

    class Dataset(MockEnvironment):
        components = ("app/checkout", "app/database")
        fault_types = ("connection_pool_exhaustion", "unknown")

        def __init__(self, _root, _case, query):
            self.query = query

    class OfflineClient(MockModel):
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            calls.append("closed")

        def __init__(self, _settings):
            assert _settings.llm_timeout is None

        async def chat(self, messages, tools=None):
            assert "PRIVATE_QUERY_NOT_FOR_AGENT" not in str(messages)
            assert "PRIVATE_GOLD_NOT_FOR_AGENT" not in str(messages)
            calls.append("model")
            return await super().chat(messages, tools)

        @staticmethod
        def report():
            return {
                **MockModel.report(),
                "component": "APP : Checkout",
                "fault_type": "Connection-Pool-Exhaustion",
            }

    def no_process(*_):
        raise ValueError("synthetic process labels missing")

    monkeypatch.setattr(cli, "CloudOpsEnvironment", Dataset)
    monkeypatch.setattr(cli, "LLMClient", OfflineClient)
    offline_settings = config.Settings(
        _env_file=None, llm_api_key="mock-key", llm_model="mock-model", llm_timeout=60
    )
    monkeypatch.setattr(config, "Settings", lambda: offline_settings)
    monkeypatch.setattr(CloudOpsEvaluator, "_evaluate_process", no_process)
    db = tmp_path / "cli.sqlite3"
    args = cli.parser().parse_args(
        [
            "--db",
            str(db),
            "run",
            "--benchmark-root",
            str(root),
            "--case-id",
            case_id,
            "--query",
            "public connection timeout symptom",
        ]
    )
    return args, db, calls


@pytest.mark.parametrize("mode", ["single", "fixed", "dynamic", "feedback"])
async def test_single_cli_auto_scores_only_after_finish_and_persists_both_stores(
    offline_case, monkeypatch, mode
):
    args, db, calls = offline_case
    args.mode = mode
    evaluate = CloudOpsEvaluator.evaluate

    def checked(self, case, report, events):
        sid = events[0]["data"]["session_id"]
        with sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True) as connection:
            status = connection.execute(
                "SELECT status FROM sessions WHERE id=?", (sid,)
            ).fetchone()[0]
        assert status == "completed"
        calls.append("evaluate")
        return evaluate(self, case, report, events)

    monkeypatch.setattr(CloudOpsEvaluator, "evaluate", checked)
    result = await cli.async_main(args)
    assert result["status"] == "completed" and result["error"] is None
    score = result["evaluation"]
    assert score["joint_accuracy"] == 1 and score["strict"]["joint_accuracy"] == 0
    assert score["process_status"] == "unavailable" and score["process"] is None
    assert score["evaluated_at"] and score["diagnosis_status"] == "completed"
    assert result["report_original"]["component"] == "APP : Checkout"
    assert calls == ["model"] * result["metrics"]["model_calls"] + ["evaluate", "closed"]
    service = DiagnosisService(db)
    assert service.sessions.get(result["id"]) == result
    assert EvaluationStore(db).latest(result["id"], evaluation_digest(result)) == score
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT count(*) FROM session_evaluations").fetchone()[0] == 1
    exported = load_baseline(db, result["id"])
    assert exported[-1]["reward_components"]["joint_accuracy"] == 1
    assert exported[-1]["evaluation"] == score
    states = json.dumps([record for record in exported if record["type"] == "decision"])
    assert "PRIVATE_GOLD_NOT_FOR_AGENT" not in states
    assert (
        result["metrics"]["model_calls"]
        == {"single": 3, "fixed": 7, "dynamic": 8, "feedback": 10}[mode]
    )


async def test_evaluator_failure_is_saved_without_losing_completed_diagnosis(
    offline_case, monkeypatch
):
    args, db, calls = offline_case

    def fail(*_):
        raise RuntimeError("PRIVATE_PROVIDER_DETAILS")

    monkeypatch.setattr(CloudOpsEvaluator, "evaluate", fail)
    result = await cli.async_main(args)
    assert result["status"] == "completed" and result["report"] and result["error"] is None
    assert result["evaluation"]["status"] == "unavailable"
    assert result["evaluation"]["error"] == "benchmark_evaluation_unavailable"
    assert "joint_accuracy" not in result["evaluation"]
    assert "PRIVATE_PROVIDER_DETAILS" not in json.dumps(result)
    assert DiagnosisService(db).sessions.get(result["id"])["evaluation"] == result["evaluation"]
    assert calls.count("model") == 10


async def test_plain_mock_run_saves_not_applicable_instead_of_fake_score(tmp_path, monkeypatch):
    def forbidden(*_):
        raise AssertionError("Do not read a reference or real credentials for plain Mock")

    monkeypatch.setattr(CloudOpsEvaluator, "evaluate", forbidden)
    monkeypatch.setattr(config, "Settings", forbidden)
    db = tmp_path / "mock.sqlite3"
    result = await cli.async_main(cli.parser().parse_args(["--db", str(db), "run"]))
    assert result["status"] == "completed"
    assert result["evaluation"]["status"] == "not_applicable"
    assert "joint_accuracy" not in result["evaluation"]
    assert DiagnosisService(db).sessions.get(result["id"])["evaluation"] == result["evaluation"]
    assert load_baseline(db, result["id"])[-1]["reward_components"]["joint_accuracy"] is None


async def test_failed_diagnosis_without_report_is_retained_and_scored(offline_case):
    args, db, _ = offline_case
    args.max_model_calls = 1
    result = await cli.async_main(args)
    assert result["status"] == "failed" and result["error"] == "model_budget_exhausted"
    assert result["report"] is None
    assert result["evaluation"]["status"] == "completed"
    assert result["evaluation"]["joint_accuracy"] == 0
    assert result["evaluation"]["diagnosis_status"] == "failed"
    assert DiagnosisService(db).sessions.get(result["id"])["status"] == "failed"


async def test_scoring_write_failure_does_not_erase_saved_report(offline_case, monkeypatch):
    args, db, _ = offline_case

    def fail(*_, **__):
        raise sqlite3.OperationalError("PRIVATE_DATABASE_DETAILS")

    monkeypatch.setattr(EvaluationStore, "append", fail)
    result = await cli.async_main(args)
    assert result["status"] == "completed" and result["report"]
    assert result["evaluation"]["persistence_status"] == "failed"
    assert "PRIVATE_DATABASE_DETAILS" not in json.dumps(result)
    saved = DiagnosisService(db).sessions.get(result["id"])
    assert saved["status"] == "completed" and saved["report"] == result["report"]
    assert "evaluation" not in saved  # 明确保存失败，不能冒充已入库。


async def test_atomic_score_attach_rolls_back_when_report_changed(tmp_path):
    service = DiagnosisService(tmp_path / "atomic.sqlite3")
    run = await service.run(MockModel(), MockEnvironment())
    digest = evaluation_digest(run)
    updated = {**run, "report": {**run["report"], "component": "database"}}
    service.sessions.put(run["id"], run["status"], updated)
    store = EvaluationStore(service.db)
    with pytest.raises(ValueError, match="changed"):
        store.append(
            run["id"], digest, {"status": "completed", "joint_accuracy": 1}, attach_to_session=True
        )
    assert store.latest(run["id"], digest) is None
    assert service.sessions.get(run["id"])["report"]["component"] == "database"


async def test_running_session_is_not_scored(tmp_path):
    service = DiagnosisService(tmp_path / "running.sqlite3")
    service.sessions.put("pending", "running", {"config": {"case_id": "case"}})
    with pytest.raises(ValueError, match="finish"):
        await evaluate_run(service, service.sessions.get("pending"), "unused")
