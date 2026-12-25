"""阶段监听只读已提交事件；合成事件与Mock验证，不调用真实模型。"""

import asyncio
import io
import json

import pytest

from opspilot.cli_display import CliProgress
from opspilot.environments.mock import MockEnvironment
from opspilot.harness.agent import AgentEvent
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService
from opspilot.persistence.events import SQLiteEventStore


def event(kind, *, run="worker", actor="worker", step=1, **data):
    return AgentEvent(run, actor, kind, step, data)


@pytest.mark.asyncio
async def test_progress_is_visible_while_model_is_still_waiting(tmp_path):
    stream, entered, release = io.StringIO(), asyncio.Event(), asyncio.Event()
    progress = CliProgress(stream)

    class WaitingModel(MockModel):
        async def chat(self, messages, tools=None):
            if not entered.is_set():
                entered.set()
                await release.wait()
            return await super().chat(messages, tools)

    service = DiagnosisService(tmp_path / "live.sqlite3", event_listener=progress.on_event)
    task = asyncio.create_task(service.run(WaitingModel(), MockEnvironment()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert not task.done()
        assert "Master规划" in stream.getvalue() and "诊断结束" not in stream.getvalue()
    finally:
        release.set()
        run = await task
    assert run["status"] == "completed" and "诊断结束" in stream.getvalue()
    assert run["metrics"]["model_calls"] == 10


def test_concurrent_experts_throttle_independently_and_heartbeat_reports_active():
    now, stream = [0], io.StringIO()
    progress = CliProgress(stream, clock=lambda: now[0])
    for run, expert in [("code", "source_code"), ("logs", "application_logs")]:
        progress.on_event(event("run_started", run=run, agent_spec={"expert_id": expert}))
        for number in range(3):
            progress.on_event(
                event(
                    "tool_requested",
                    run=run,
                    call_id=str(number),
                    name="GetSourceCode",
                    arguments="{}",
                )
            )
            progress.on_event(
                event(
                    "tool_finished",
                    run=run,
                    call_id=str(number),
                    result={"ok": True, "cache": {"hit": True}},
                )
            )
    assert stream.getvalue().count("取证进度") == 2
    progress.on_event(event("run_finished", run="code", state="completed"))
    assert "工具请求 3 次，缓存命中 3 次" in stream.getvalue()
    assert "回执已返回，待核对" in stream.getvalue() and "正确" not in stream.getvalue()
    now[0] = 21
    progress.tick()
    last = stream.getvalue().splitlines()[-1]
    assert "仍在进行" in last and "应用日志" in last and "源码" not in last
    before = stream.getvalue()
    progress.tick()
    assert stream.getvalue() == before
    progress.on_event(event("run_finished", run="logs", state="failed"))
    assert "任务未完成" in stream.getvalue()


def test_feedback_and_replanning_show_status_without_raw_content():
    stream = io.StringIO()
    progress = CliProgress(stream)
    progress.on_event(
        event(
            "tool_requested",
            actor="master",
            name="submit_feedback",
            call_id="feedback",
            arguments=json.dumps({"agent_id": "logs", "reflection": "PRIVATE_LONG_DETAIL"}),
        )
    )
    progress.on_event(
        event(
            "tool_finished",
            actor="master",
            name="submit_feedback",
            call_id="feedback",
            result={"ok": True, "data": {"status": "INCONCLUSIVE"}},
        )
    )
    progress.on_event(
        event(
            "llm_requested",
            actor="master",
            supplied_tool_names=["spawn_agent", "assign_task", "close_feedback"],
        )
    )
    assert "证据仍不足" in stream.getvalue() and "补查规划" in stream.getvalue()
    assert "PRIVATE_LONG_DETAIL" not in stream.getvalue()


def test_listener_runs_after_commit_and_display_failure_keeps_events(tmp_path):
    db = tmp_path / "events.sqlite3"
    seen = []

    def broken_listener(item):
        # 另一连接能看到事件，证明显示前已提交；失败不能影响诊断持久化。
        seen.extend(SQLiteEventStore(db).get_events(item.run_id))
        raise OSError("display unavailable")

    store = SQLiteEventStore(db, listener=broken_listener)
    assert store.append(event("first")) == 1
    assert store.listener_failed and store.listener is None
    assert store.append(event("second")) == 2
    assert [item.kind for item in seen] == ["first"]
    assert [item.kind for item in store.get_events("worker")] == ["first", "second"]
