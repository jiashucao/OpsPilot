"""执行期去重和提供方调用格式恢复；全部使用合成模型/工具。"""

import json

import pytest
from openai.types.chat import ChatCompletionMessage
from pydantic import BaseModel

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.mock_model import MockModel, response
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.text_calls import TextCallError, recover_text_calls
from opspilot.harness.tools import Tool, ToolRegistry
from opspilot.orchestration.master import Master
from opspilot.orchestration.reads import read_projection
from tests.test_protocol_progress import receipt


def packet(name="query", arguments=None):
    args = {"service": "checkout"} if arguments is None else arguments
    params = "".join(
        f'<｜｜DSML｜｜ parameter name="{k}" string="{str(isinstance(v, str)).lower()}">'
        f"{v if isinstance(v, str) else json.dumps(v)}</｜｜DSML｜｜ parameter>"
        for k, v in args.items()
    )
    return f'<｜｜DSML｜｜ calls><｜｜DSML｜｜ invoke name="{name}">{params}</｜｜DSML｜｜ invoke></｜｜DSML｜｜ calls>'


def message(text):
    return ChatCompletionMessage(role="assistant", content=text)


def test_projection_advances_repeated_page_without_losing_unread_text():
    raw = "abcdefghi"
    cache = {}
    first = read_projection(raw, ("r", "T", "", 0, 3), cache, ["ref"])
    second = read_projection(raw, ("r", "T", "", 0, 3), cache, ["ref"])
    third = read_projection(raw, ("r", "T", "", 0, 6), cache, ["ref"])
    assert first["excerpt"] + second["excerpt"] + third["excerpt"] == raw
    assert second["offset"] == 3 and second["advanced_over_delivered"]
    assert third["offset"] == 6
    exhausted = read_projection(raw, ("r", "T", "", 0, 3), cache, ["ref"])
    assert exhausted["already_delivered"] and exhausted["next_offset"] is None
    other = read_projection(raw, ("other", "T", "", 0, 3), cache, ["other-ref"])
    assert other["excerpt"] == "abc" and not other.get("already_delivered")


async def test_execution_read_pause_cannot_be_bypassed_by_batch_or_limit_change_and_wait_reopens():
    master = Master(MockModel(), MockEnvironment(), None, feedback=True)
    try:
        spawn = await master.registry.execute(
            "spawn_agent",
            json.dumps(
                {
                    "name": "w",
                    "expert_id": "workload_config",
                    "task": "检查checkout",
                }
            ),
            master.registry.names(),
            1,
        )
        assert spawn["ok"]
        await master.scheduler.workers["w"].future
        assert not master.scheduler.round_closed
        run = master.scheduler.workers["w"].result["run_id"]
        args = {"run_id": run, "tool_name": "query_metrics", "limit": 3000}
        for _ in range(2):
            result = await master.registry.execute(
                "read_observation", json.dumps(args), master.registry.names(), 1
            )
            assert result["ok"]
        assert result["data"]["already_delivered"]
        assert "read_observation" not in master.available_tools()
        assert "wait_agents" in master.available_tools()
        # 同一模型响应里已经排队的后续调用，也不能绕过动态工具可见性。
        changed = await master.registry.execute(
            "read_observation", json.dumps({**args, "limit": 100}), master.registry.names(), 1
        )
        assert changed["data"]["read_paused"]
        await master.registry.execute("wait_agents", "{}", master.available_tools(), 1)
        assert "read_observation" in master.available_tools()
        assert master.feedback_phase()[0] == "review"
        again = await master.registry.execute(
            "read_observation", json.dumps(args), master.registry.names(), 1
        )
        assert again["data"]["already_delivered"]
        # 即使绕过可见工具列表重等同一个回执，也不能冒充新进展释放读取。
        await master.registry.execute("wait_agents", "{}", master.registry.names(), 1)
        assert "read_observation" not in master.available_tools()
    finally:
        await master.scheduler.close()


def test_text_call_types_native_calls_and_embedded_receipt_are_preserved():
    raw = packet(arguments={"service": "checkout", "flag": True, "n": 3, "none": None})
    parsed = recover_text_calls(message("继续查询。\n" + raw), "r")
    assert json.loads(parsed.tool_calls[0].function.arguments) == {
        "service": "checkout",
        "flag": True,
        "n": 3,
        "none": None,
    }
    assert parsed.content == "继续查询。"
    native = response(name="query", arguments={"service": "checkout"}).message
    native.content = raw
    assert recover_text_calls(native, "r") is None
    for text in [
        json.dumps({"summary": raw}),
        "```json\n" + json.dumps({"summary": raw}) + "\n```",
    ]:
        assert recover_text_calls(message(text), "r") is None


@pytest.mark.parametrize(
    "text",
    [
        packet()[:-15],
        packet().replace('string="true"', 'string="false"'),
        packet().replace("</｜｜DSML｜｜ invoke>", "<extra/></｜｜DSML｜｜ invoke>"),
        packet().replace(
            "</｜｜DSML｜｜ invoke>",
            '<｜｜DSML｜｜ parameter name="service" string="true">other</｜｜DSML｜｜ parameter></｜｜DSML｜｜ invoke>',
        ),
    ],
)
def test_malformed_text_calls_are_rejected_as_calls(text):
    with pytest.raises(TextCallError):
        recover_text_calls(message(text), "r")


@pytest.mark.parametrize("kind", ["allowed", "wrong_target", "unknown_tool", "malformed"])
async def test_text_calls_use_normal_authorization_and_never_receipt_repair(kind):
    class Args(BaseModel):
        service: str

    executed = []

    async def handler(args):
        executed.append(args.service)
        return {"actual": "synthetic"}

    registry = ToolRegistry()
    registry.register(Tool("query", "query", Args, handler))

    class Model:
        step = 0

        async def chat(self, messages, tools=None):
            self.step += 1
            if self.step == 1:
                if kind == "unknown_tool":
                    return response(packet(name="forbidden"))
                if kind == "wrong_target":
                    return response(packet(arguments={"service": "other"}))
                if kind == "malformed":
                    return response(packet()[:-15])
                return response(packet())
            if kind == "malformed" and self.step == 2:
                assert any("API原生tool_calls" in m.get("content", "") for m in messages)
                return response(name="query", arguments={"service": "checkout"})
            assert self.step <= 3
            return response(receipt("completed" if kind in {"allowed", "malformed"} else "partial"))

    result = await AgentRuntime(Model(), registry).run(
        AgentSpec(
            name="w",
            expert_id="workload_config",
            system_prompt="s",
            tools=("query",),
            output_format="task_json",
            max_steps=5,
        ),
        AgentTask(
            description="只查checkout",
            evidence_request={
                "checks": [{"tool": "query", "arguments": {"service": "checkout"}}],
            },
        ),
    )
    assert result.state == "completed"
    assert executed == (["checkout"] if kind in {"allowed", "malformed"} else [])
    assert not any(e.kind == "receipt_validation_failed" for e in result.events)
    assert any(e.kind.startswith("text_tool_calls_") for e in result.events)
    if kind in {"wrong_target", "unknown_tool"}:
        assert any(e.kind == "tool_finished" and not e.data["result"]["ok"] for e in result.events)


async def test_text_call_during_receipt_repair_cannot_execute_tools():
    class Args(BaseModel):
        pass

    async def forbidden(args):
        raise AssertionError("Tools cannot execute during receipt repair")

    registry = ToolRegistry()
    registry.register(Tool("query", "q", Args, forbidden))

    class Model:
        step = 0

        async def chat(self, messages, tools=None):
            self.step += 1
            if self.step == 1:
                return response("invalid receipt")
            assert not tools
            return response(packet(arguments={}) if self.step == 2 else receipt("partial"))

    result = await AgentRuntime(Model(), registry).run(
        AgentSpec(
            name="w", system_prompt="s", tools=("query",), output_format="task_json", max_steps=4
        ),
        AgentTask(description="q"),
    )
    assert result.state == "completed"
    assert any(e.kind == "receipt_repair_rejected" for e in result.events)
    assert not any(e.kind == "tool_requested" for e in result.events)


async def test_exhausted_plan_text_call_is_not_a_receipt_or_new_execution():
    class Args(BaseModel):
        service: str

    executed = []

    async def handler(args):
        executed.append(args.service)
        return {"actual": "observed"}

    registry = ToolRegistry()
    registry.register(Tool("query", "q", Args, handler))

    class Model:
        step = 0

        async def chat(self, messages, tools=None):
            self.step += 1
            if self.step == 1:
                return response(name="query", arguments={"service": "checkout"})
            assert tools  # checks完成后仍允许围绕目标定向核查。
            if self.step == 2:
                return response(packet(arguments={"service": "other"}))
            assert self.step == 3
            assert any(
                "investigation_scope_expansion_required" in m.get("content", "") for m in messages
            )
            return response(receipt("partial"))

    result = await AgentRuntime(Model(), registry).run(
        AgentSpec(
            name="w",
            expert_id="workload_config",
            system_prompt="s",
            tools=("query",),
            output_format="task_json",
            max_steps=4,
        ),
        AgentTask(
            description="只查checkout",
            evidence_request={
                "checks": [{"tool": "query", "arguments": {"service": "checkout"}}],
            },
        ),
    )
    assert executed == ["checkout"]
    assert result.state == "completed"
    assert json.loads(result.answer)["task_completion"] == "partial"
    assert not any(e.kind == "receipt_validation_failed" for e in result.events)
    assert any(
        e.kind == "tool_finished"
        and e.data["result"].get("error") == "investigation_scope_expansion_required"
        for e in result.events
    )
