"""移除旧入口后的配置边界与静态 Skill CLI 回归。"""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from opspilot.api.app import create_app
from opspilot.cli import async_main, parser
from opspilot.orchestration.service import DiagnosisService, RunConfig


@pytest.mark.parametrize("command", ["evolve", "validate-skill", "rollback", "learning-feedback"])
def test_removed_commands_rejected_before_creating_database(tmp_path, command):
    db = tmp_path / "never-created.sqlite3"
    with pytest.raises(SystemExit) as error:
        parser().parse_args(["--db", str(db), command])
    assert error.value.code == 2
    assert not db.exists()


async def test_cli_static_catalog_without_version_tables(tmp_path):
    db = tmp_path / "cli.sqlite3"
    result = await async_main(parser().parse_args(["--db", str(db), "skills"]))
    assert {s["kind"] for s in result["catalog"]} == {"diagnostic", "collaboration"}
    with sqlite3.connect(db) as connection:
        tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master")}
    assert not {"skill_versions", "active_skills", "learning_feedback"} & tables


def test_evolved_config_rejected_and_legacy_job_cannot_resume(tmp_path):
    with pytest.raises(ValueError):
        RunConfig(mode="evolved")
    app = create_app(tmp_path / "api.sqlite3")
    app.state.jobs.put("legacy", "failed", {"kind": "validate", "request": {"kind": "validate"}})
    with TestClient(app) as client:
        assert client.post("/api/sessions", json={"config": {"mode": "evolved"}}).status_code == 422
        assert client.post("/api/jobs/legacy/resume").status_code == 409
        assert client.get("/api/jobs/legacy").json()["kind"] == "validate"
        assert client.get("/api/sessions").json() == []


def test_old_benchmark_payload_rejected_without_resuming(tmp_path):
    app = create_app(tmp_path / "api.sqlite3")
    app.state.jobs.put(
        "old-batch",
        "failed",
        {"kind": "benchmark", "request": {"kind": "benchmark", "modes": ["evolved"]}},
    )
    with TestClient(app) as client:
        assert client.post("/api/jobs/old-batch/resume").status_code == 409
        assert client.get("/api/jobs/old-batch").json()["status"] == "failed"
    assert DiagnosisService(app.state.service.db).sessions.list() == []
