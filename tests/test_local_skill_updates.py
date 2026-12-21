"""静态 Skill 不会被诊断流程自动改写。"""

import hashlib

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService, RunConfig
from tests.evolution_fixtures import write_static_skill


async def test_feedback_diagnosis_keeps_static_markdown_unchanged(tmp_path):
    root = tmp_path / "skills"
    path = write_static_skill(root)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    service = DiagnosisService(tmp_path / "db.sqlite3", root)
    run = await service.run(MockModel(), MockEnvironment(), RunConfig(mode="feedback"))
    assert run["status"] == "completed" and run["feedback"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert list(root.glob("*/*")) == [path]
