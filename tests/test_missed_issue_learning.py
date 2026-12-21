"""移除跨任务学习入口，不影响任务内自反馈。"""

from fastapi.testclient import TestClient

from opspilot.api.app import create_app


def test_learning_feedback_and_activation_endpoints_are_absent(tmp_path):
    with TestClient(create_app(tmp_path / "api.sqlite3")) as client:
        for path in ("/api/sessions/old/learning-feedback", "/api/skills/1/rollback"):
            assert client.post(path, json={}).status_code == 404
        assert client.get("/api/sessions/old/learning-feedback").status_code == 404
        skills = client.get("/api/skills").json()
        assert {s["kind"] for s in skills["effective"]} == {"diagnostic", "collaboration"}
        assert "active" not in skills and "versions" not in skills
