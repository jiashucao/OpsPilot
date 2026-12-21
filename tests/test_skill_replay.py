"""历史已激活版本保留在原表，但不再参与诊断加载。"""

import sqlite3

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService, RunConfig
from tests.evolution_fixtures import write_static_skill


async def test_legacy_active_version_is_preserved_and_not_injected(tmp_path):
    db = tmp_path / "db.sqlite3"
    with sqlite3.connect(db) as connection:
        connection.executescript(
            "CREATE TABLE skill_versions(id INTEGER, markdown TEXT); CREATE TABLE active_skills(name TEXT, version INTEGER);"
        )
        connection.execute("INSERT INTO skill_versions VALUES(1, 'LEGACY_PRIVATE_MARKER')")
        connection.execute("INSERT INTO active_skills VALUES('diagnostic-evidence', 1)")
    root = tmp_path / "skills"
    write_static_skill(root)
    service = DiagnosisService(db, root)
    result = await service.run(MockModel(), MockEnvironment(), RunConfig(mode="feedback"))
    assert result["status"] == "completed"
    events = service.events.session_events(result["id"])
    assert "LEGACY_PRIVATE_MARKER" not in str(events)
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT * FROM skill_versions").fetchall() == [
            (1, "LEGACY_PRIVATE_MARKER")
        ]
        assert connection.execute("SELECT * FROM active_skills").fetchall() == [
            ("diagnostic-evidence", 1)
        ]
