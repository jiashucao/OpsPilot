"""真实评分边界与网页闭环，所有模型均使用Mock，无API费用。"""

import json
import sqlite3
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient

from opspilot.api.app import create_app
from opspilot.environments.mock import MockEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.harness.mock_model import MockModel


def benchmark(tmp_path):
    root = tmp_path / "benchmark-root"
    for case in ["a", "v", "c"]:
        p = root / "benchmark" / case
        p.mkdir(parents=True)
        (p / "metadata.json").write_text(
            json.dumps(
                {
                    "query": MockEnvironment.query,
                    "result": {
                        "fault_object": "checkout",
                        "root_cause": "connection_pool_exhaustion",
                        "private_marker": "NEVER_IN_DIAGNOSIS",
                    },
                }
            )
        )
    return root


def seed(app, sid="old", split="demo", state="completed", fault_type="connection_pool_exhaustion"):
    report = {**MockModel.report(), "fault_type": fault_type} if state == "completed" else None
    app.state.service.sessions.put(
        sid,
        state,
        {
            "query": MockEnvironment.query,
            "environment": "CloudOpsEnvironment",
            "config": {"case_id": "a", "split": split, "mode": "dynamic"},
            "report": report,
        },
    )


def wait_job(client, jid):
    for _ in range(150):
        result = client.get("/api/jobs/" + jid).json()
        if result["status"] not in {"queued", "running"}:
            return result
        time.sleep(0.01)
    raise AssertionError("job did not finish")


def fake_model(monkeypatch):
    import opspilot.api.app as api
    from opspilot import config
    from opspilot.api import workflows

    class Environment(MockEnvironment):
        fault_types = ("connection_pool_exhaustion", "unknown")

        def __init__(self, *_):
            pass

    Environment.__name__ = "CloudOpsEnvironment"

    class SkillAware(MockModel):
        good = True

        def report(self):
            result = MockModel.report()
            if not self.good:
                result["fault_type"] = "unknown"
            return result

    class Client:
        calls = 0
        closed = False

        def __init__(self, *_):
            self.inner = SkillAware()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            Client.closed = True

        async def chat(self, messages, tools=None):
            Client.calls += 1
            names = {t["function"]["name"] for t in tools or []}
            if "submit_learning_finding" in names:
                from opspilot.harness.mock_model import response

                if not any(m["role"] == "tool" for m in messages):
                    return response(name="query_logs", arguments={"service": "checkout"})
                return response(
                    name="submit_learning_finding",
                    arguments={
                        "problem_family": "connection_pool_exhaustion",
                        "missed_problem": "连接池耗尽",
                        "failure_kind": "missing_check",
                        "failure_reason": "没有核对错误日志",
                        "corrective_check": "对照日志与连接池占用",
                        "evidence": "connection pool exhausted",
                    },
                )
            # 验证用的模型明确是脚本：只检查真实Skill注入，不提供真实模型效果证据。
            system = messages[0]["content"]
            if "你是微服务诊断 Master" in system:
                self.inner.good = "POOL-CROSS-CHECK" in system
            if "submit_candidate" not in names:
                assert "NEVER_IN_DIAGNOSIS" not in str(messages)
                assert "trusted_correction" not in str(messages)
            return await self.inner.chat(messages, tools)

    monkeypatch.setattr(api, "CloudOpsEnvironment", Environment)
    monkeypatch.setattr(workflows, "CloudOpsEnvironment", Environment)
    monkeypatch.setattr(api, "LLMClient", Client)
    monkeypatch.setattr(workflows, "LLMClient", Client)
    monkeypatch.setattr(
        config, "Settings", lambda: SimpleNamespace(model_copy=lambda **_: object())
    )
    monkeypatch.setattr(
        workflows, "Settings", lambda: SimpleNamespace(model_copy=lambda **_: object())
    )
    return Client


def test_process_failure_does_not_discard_correct_answer(tmp_path):
    evaluator = CloudOpsEvaluator(benchmark(tmp_path))
    score = evaluator.evaluate("a", MockModel.report(), [])
    assert score["joint_accuracy"] == 1 and score["process"] is None
    assert score["reference"] == {
        "component": "checkout",
        "fault_type": "connection_pool_exhaustion",
    }
    wrong = evaluator.evaluate("a", {**MockModel.report(), "fault_type": "unknown"}, [])
    assert (
        wrong["component_accuracy"] == 1
        and wrong["fault_type_accuracy"] == 0
        and wrong["joint_accuracy"] == 0
    )


def test_history_grading_is_persistent_append_only_and_reusable(tmp_path):
    root = benchmark(tmp_path)
    db = tmp_path / "api.sqlite3"
    app = create_app(db, benchmark_root=root)
    seed(app)
    original = app.state.service.sessions.get("old")
    with TestClient(app) as client:
        row = client.get("/api/sessions/old").json()
        assert row["evaluation"]["joint_accuracy"] == 1
        assert client.get("/api/sessions").json()[0]["evaluation"]["joint_accuracy"] == 1
        assert (
            client.get("/api/sessions/old").json()["evaluation"]["evaluated_at"]
            == row["evaluation"]["evaluated_at"]
        )
        assert client.post("/api/sessions/old/evaluate").json()["evaluation"]["joint_accuracy"] == 1
    assert app.state.service.sessions.get("old") == original
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM session_evaluations").fetchone()[0] == 2
    with TestClient(create_app(db, benchmark_root=root)) as client:
        assert client.get("/api/sessions/old").json()["evaluation"]["joint_accuracy"] == 1


def test_running_mock_and_failed_are_not_shown_as_success(tmp_path):
    app = create_app(tmp_path / "api.sqlite3", benchmark_root=benchmark(tmp_path))
    with TestClient(app) as client:
        seed(app, "active", state="running")
        assert "evaluation" not in client.get("/api/sessions/active").json()
        assert client.post("/api/sessions/active/evaluate").status_code == 409
        seed(app, "failed", state="failed")
        result = client.get("/api/sessions/failed").json()
        assert result["status"] == "failed" and result["evaluation"]["joint_accuracy"] == 0
        app.state.service.sessions.put(
            "mock",
            "completed",
            {
                "config": {"mode": "dynamic"},
                "report": MockModel.report(),
                "environment": "MockEnvironment",
            },
        )
        assert client.get("/api/sessions/mock").json()["evaluation"]["status"] == "not_applicable"


def test_automatic_grading_and_stream_use_finished_report_only(tmp_path, monkeypatch):
    fake_model(monkeypatch)
    app = create_app(tmp_path / "api.sqlite3", allow_real=True, benchmark_root=benchmark(tmp_path))
    with TestClient(app) as client:
        sid = client.post(
            "/api/sessions",
            json={
                "backend": "real",
                "environment": "cloudops",
                "config": {"case_id": "a", "mode": "dynamic"},
            },
        ).json()["id"]
        for _ in range(100):
            row = client.get("/api/sessions/" + sid).json()
            if row["status"] not in {"running", "queued"}:
                break
            time.sleep(0.01)
        assert row["status"] == "completed" and row["evaluation"]["status"] == "completed"
        with client.stream("GET", "/api/sessions/" + sid + "/stream") as stream:
            text = "".join(stream.iter_text())
        assert "event: done" in text and '"reference"' in text
        assert client.post("/api/sessions/" + sid + "/evaluate").status_code == 200


def test_web_review_evolve_validate_pipeline_and_isolation(tmp_path, monkeypatch):
    Client = fake_model(monkeypatch)
    app = create_app(tmp_path / "api.sqlite3", allow_real=True, benchmark_root=benchmark(tmp_path))
    with TestClient(app) as client:
        seed(app, "source", split="accumulation", fault_type="unknown")
        seed(app, "final-test", split="test", fault_type="unknown")
        blocked = client.post(
            "/api/jobs", json={"kind": "review", "backend": "real", "session_ids": ["final-test"]}
        )
        assert blocked.status_code == 422 and Client.calls == 0
        review = wait_job(
            client,
            client.post(
                "/api/jobs", json={"kind": "review", "backend": "real", "session_ids": ["source"]}
            ).json()["id"],
        )
        assert review["status"] == "completed" and review["result"]["accepted"]
        assert client.get("/api/sessions/source/learning-feedback").json()
        evolved = wait_job(
            client,
            client.post(
                "/api/jobs", json={"kind": "evolve", "backend": "mock", "session_ids": ["source"]}
            ).json()["id"],
        )
        assert evolved["status"] == "completed" and evolved["result"]["versions"] == [1]
        assert not client.get("/api/skills").json()["active"]
        response = client.post(
            "/api/jobs",
            json={
                "kind": "validate",
                "backend": "real",
                "version": 1,
                "case_ids": ["v", "c"],
                "confirmation_ids": ["c"],
                "config": {"timeout": 5, "worker_timeout": 5},
            },
        )
        assert response.status_code == 202
        validation = wait_job(client, response.json()["id"])
        assert validation["status"] == "completed", validation
        assert validation["result"]["accepted"] and len(validation["rows"]) == 4
        assert all(r["status"] == "completed" for r in validation["rows"])
        assert client.get("/api/skills").json()["active"][0]["id"] == 1
        assert client.get("/api/skills/1/export").status_code == 200


def test_web_benchmark_modes_and_cancel_do_not_start_real_calls(tmp_path):
    app = create_app(tmp_path / "api.sqlite3")
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/jobs", json={"kind": "benchmark", "backend": "real", "case_ids": ["a"]}
            ).status_code
            == 403
        )
        jid = client.post(
            "/api/jobs",
            json={
                "kind": "benchmark",
                "case_ids": ["a"],
                "modes": ["dynamic", "feedback"],
                "config": {"split": "validation"},
            },
        ).json()["id"]
        result = wait_job(client, jid)
        assert result["status"] == "completed" and len(result["rows"]) == 2
        ids = {r["arm"]: r["session_id"] for r in result["rows"]}
        assert not app.state.service.sessions.get(ids["dynamic"]).get("feedback")
        assert app.state.service.sessions.get(ids["feedback"])["feedback"]
        assert client.post("/api/skills/999/rollback").status_code == 422
        assert client.get("/api/experiment?archive=../../.env").status_code == 404


def test_mcp_configuration_is_local_and_never_calls_llm(tmp_path):
    with TestClient(create_app(tmp_path / "api.sqlite3")) as client:
        assert client.put("/api/mcp", json={"url": "https://example.com/mcp"}).status_code == 422
        assert (
            client.put(
                "/api/mcp", json={"url": "http://user:secret@127.0.0.1:8001/mcp"}
            ).status_code
            == 422
        )
        assert client.put("/api/mcp", json={"url": "http://127.0.0.1:8001/mcp"}).status_code == 200
        assert client.get("/api/mcp").json()["url"] == "http://127.0.0.1:8001/mcp"
        assert client.get("/api/environment?kind=mcp").status_code == 200


def test_cancel_resume_preserves_paid_steps_and_rejects_code_drift(tmp_path, monkeypatch):
    import asyncio
    import threading

    from opspilot.api import workflows

    app = create_app(tmp_path / "api.sqlite3")
    service = app.state.service
    original_run = service.run
    original_chat = MockModel.chat
    entered = threading.Event()
    attempts = []
    paused = [True]

    async def tracked_run(model, environment, config=None, **kwargs):
        attempts.append(config.case_id)
        model.pause_this_case = paused[0] and config.case_id == "b"
        return await original_run(model, environment, config, **kwargs)

    async def slow_chat(model, *args, **kwargs):
        if getattr(model, "pause_this_case", False):
            entered.set()
            await asyncio.sleep(600)
        return await original_chat(model, *args, **kwargs)

    monkeypatch.setattr(service, "run", tracked_run)
    monkeypatch.setattr(MockModel, "chat", slow_chat)
    with TestClient(app) as client:
        jid = client.post(
            "/api/jobs",
            json={
                "kind": "benchmark",
                "case_ids": ["a", "b", "c"],
                "config": {"split": "validation"},
            },
        ).json()["id"]
        assert entered.wait(3)
        stopped = client.post(f"/api/jobs/{jid}/cancel").json()
        assert stopped["status"] == "cancelled"
        assert len(stopped["rows"]) == 1
        pending_id = stopped["active_session_id"]
        assert service.sessions.get(pending_id)["status"] == "cancelled"
        fingerprint = workflows.workflow_fingerprint
        monkeypatch.setattr(workflows, "workflow_fingerprint", lambda _: "changed-code")
        assert client.post(f"/api/jobs/{jid}/resume").status_code == 409
        assert attempts == ["a", "b"]
        monkeypatch.setattr(workflows, "workflow_fingerprint", fingerprint)
        paused[0] = False
        assert client.post(f"/api/jobs/{jid}/resume").status_code == 202
        resumed = wait_job(client, jid)
        assert resumed["status"] == "completed"
        assert attempts == ["a", "b", "c"]  # 失败/取消的付费步骤也不重跑。
        assert [r["status"] for r in resumed["rows"]] == ["completed", "cancelled", "completed"]
        detail = client.get(f"/api/jobs/{jid}/sessions/{pending_id}").json()
        assert detail["session"]["status"] == "cancelled" and detail["events"]
        assert client.get(f"/api/jobs/{jid}/sessions/other").status_code == 404
        assert client.post(f"/api/jobs/{jid}/resume").status_code == 409


def test_restart_marks_jobs_interrupted_without_auto_execution(tmp_path):
    app = create_app(tmp_path / "api.sqlite3")
    app.state.jobs.put("unfinished", "running", {"kind": "benchmark", "rows": []})
    with TestClient(app) as client:
        result = client.get("/api/jobs/unfinished").json()
        assert result["status"] == "interrupted" and result["error"] == "server_restarted"
        assert not app.state.service.sessions.list()


def test_mcp_readonly_registration_excludes_mutations():
    import asyncio
    from unittest.mock import AsyncMock

    from mcp import types

    from opspilot.harness.mcp import MCPConnection
    from opspilot.harness.tools import ToolRegistry

    connection = MCPConnection("unused")
    connection.session = SimpleNamespace(
        list_tools=AsyncMock(
            return_value=types.ListToolsResult(
                tools=[
                    types.Tool(
                        name="custom_read",
                        inputSchema={"type": "object"},
                        annotations=types.ToolAnnotations(readOnlyHint=True),
                    ),
                    types.Tool(
                        name="delete_pod",
                        inputSchema={"type": "object"},
                        annotations=types.ToolAnnotations(readOnlyHint=False),
                    ),
                    types.Tool(name="unknown_action", inputSchema={"type": "object"}),
                    types.Tool(name="GetResources", inputSchema={"type": "object"}),
                ]
            )
        )
    )
    registry = ToolRegistry()
    asyncio.run(connection.register(registry, prefix="", read_only=True))
    assert set(registry.names()) == {"custom_read", "GetResources"}


def test_historical_archive_debug_grades_locally_without_modifying_source(tmp_path, monkeypatch):
    import hashlib

    from opspilot.api import workflows

    root = benchmark(tmp_path)
    archive = tmp_path / "results" / "archive" / "sessions.sqlite3"
    archive.parent.mkdir(parents=True)
    original = create_app(archive, benchmark_root=root)
    seed(original)
    before = hashlib.sha256(archive.read_bytes()).hexdigest()
    monkeypatch.setattr(workflows, "__file__", str(tmp_path / "opspilot/api/workflows.py"))
    app = create_app(tmp_path / "current.sqlite3", benchmark_root=root)
    with TestClient(app) as client:
        data = client.get("/api/experiment/sessions/old?archive=archive/sessions.sqlite3").json()
        assert data["session"]["evaluation"]["joint_accuracy"] == 1
        assert data["events"] == []
        assert client.get("/api/experiment/sessions/old?archive=../../.env").status_code == 404
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == before
