import json
from copy import deepcopy
from unittest.mock import AsyncMock

from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.context import prepare_context
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime


def test_large_state_is_structurally_excerpted_without_mutating_archive():
    state = {
        "agents": [
            {
                "agent_id": "a",
                "run_id": "original-evidence",
                "status": "INCONCLUSIVE",
                "summary": "long text" * 10000,
                "gaps": ["DNS未核实"],
            }
        ],
        "evidence": list(range(100)),
    }
    original = deepcopy(state)
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "find cause"}]
    context, info = prepare_context(messages, 4000, state=state, run_id="current-run")
    assert info and state == original
    assert "DNS未核实" in str(context) and "original-evidence" in str(context)
    snapshot = next(m for m in context if m["content"].startswith("当前诊断工作状态"))
    assert (
        json.loads(snapshot["content"].split("\n", 1)[1])["agents"][0]["status"] == "INCONCLUSIVE"
    )
    assert len(json.dumps(context, ensure_ascii=False)) < 4000


def test_large_tool_result_preserves_call_pair_and_json_content():
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "task"},
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "observe", "arguments": "{}"}}
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "a",
            "content": json.dumps({"ok": True, "data": "large" * 10000}),
        },
    ]
    original = deepcopy(messages)
    context, info = prepare_context(messages, 4000, run_id="r")
    assert info and messages == original
    result = next(m for m in context if m["role"] == "tool")
    assert result["tool_call_id"] == "a" and json.loads(result["content"])["ok"]
    assert next(m for m in context if m["role"] == "assistant")["tool_calls"][0]["id"] == "a"


async def test_soft_window_overflow_still_calls_model_and_records_compaction():
    client = AsyncMock()
    client.chat.return_value = response("done")
    system = "mandatory rules " * 500
    runtime = AgentRuntime(
        client, MockEnvironment().registry(), context_provider=lambda: {"summary": "long " * 10000}
    )
    result = await runtime.run(
        AgentSpec(name="master", system_prompt=system, max_context_chars=4000),
        AgentTask(description="find root cause"),
    )
    assert result.state == "completed" and client.chat.await_count == 1
    assert client.chat.call_args.kwargs["messages"][0]["content"] == system
    assert any(e.kind == "context_compacted" for e in result.events)
