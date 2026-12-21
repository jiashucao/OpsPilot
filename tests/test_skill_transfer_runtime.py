"""静态目录缺失时通用 Runtime 仍可完成诊断。"""

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService, RunConfig


async def test_dynamic_runtime_without_skill_directory(tmp_path):
    from opspilot.harness.mock_model import response

    class NoSkillModel(MockModel):
        async def chat(self, messages, tools=None):
            result = await super().chat(messages, tools)
            for call in result.message.tool_calls or []:
                if call.function.name == "spawn_agent":
                    import json

                    args = json.loads(call.function.arguments)
                    args["skills"] = []
                    return response(name="spawn_agent", arguments=args)
            return result

    service = DiagnosisService(tmp_path / "db.sqlite3", tmp_path / "absent-skills")
    result = await service.run(NoSkillModel(), MockEnvironment(), RunConfig(mode="feedback"))
    assert result["status"] == "completed" and result["feedback"]
