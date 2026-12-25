"""终端摘要不改诊断和数据库记录；查询打印归档，所有执行只用Mock。"""

import asyncio
import json
import sys
from dataclasses import replace

import pytest

from opspilot import cli, config
from opspilot.environments.mock import MockEnvironment
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService


def forbid_real(*_, **__):
    raise AssertionError("No real credentials or model requests")


@pytest.fixture
def noisy_cli(monkeypatch):
    class NoisyEnvironment(MockEnvironment):
        def registry(self):
            registry = super().registry()
            original = registry._tools["query_metrics"]

            async def noisy(args):
                # 模拟第三方同步工具在线程中print；不切换线程内的全局stdout。
                await asyncio.to_thread(print, "SYNTHETIC_QUERY_DEBUG")
                return await original.handler(args)

            registry._tools["query_metrics"] = replace(original, handler=noisy)
            return registry

    monkeypatch.setattr(cli, "MockEnvironment", NoisyEnvironment)
    monkeypatch.setattr(cli, "LLMClient", forbid_real)
    monkeypatch.setattr(config, "Settings", forbid_real)


def test_default_run_prints_short_summary_and_keeps_full_record_and_console(
    tmp_path, monkeypatch, capsys, noisy_cli
):
    db = tmp_path / "summary.sqlite3"
    monkeypatch.setattr(sys, "argv", ["opspilot", "--db", str(db), "run"])
    cli.main()
    terminal = capsys.readouterr()
    assert "会话ID：" in terminal.out and "诊断结论：checkout" in terminal.out
    assert "评分：未评分" in terminal.out and "消耗：" in terminal.out
    assert "SYNTHETIC_QUERY_DEBUG" not in terminal.out
    assert "baseline_trace" not in terminal.out and "task_attempts" not in terminal.out
    assert len(terminal.out) < 4000 and not terminal.err
    stages = ["Master规划", "专家取证", "自反馈", "生成报告", "诊断结束", "本地评分", "评分结束"]
    assert all(stage in terminal.out for stage in stages)
    assert terminal.out.index("诊断结束") < terminal.out.index("本地评分")
    assert "资源消耗" in terminal.out and "会话记录" in terminal.out
    service = DiagnosisService(db)
    row = service.sessions.list()[0]
    assert row["id"] in terminal.out and row["status"] == "completed"
    assert row["report"]["evidence"] and row["feedback"] and row["task_attempts"]
    assert row["baseline_trace"] and row["metrics"]["model_calls"] == 10
    events = service.events.session_events(row["id"])
    console = [event for event in events if event["kind"] == "cli_console"]
    assert len(console) == 1 and "SYNTHETIC_QUERY_DEBUG" in console[0]["data"]["text"]
    assert any(event["kind"] == "llm_requested" and event["data"]["messages"] for event in events)
    assert any(
        event["kind"] == "tool_finished" and event["data"]["result"].get("data") for event in events
    )


def test_json_opt_in_is_parseable_and_retains_full_session(
    tmp_path, monkeypatch, capsys, noisy_cli
):
    db = tmp_path / "json.sqlite3"
    monkeypatch.setattr(sys, "argv", ["opspilot", "--db", str(db), "run", "--json"])
    cli.main()
    terminal = capsys.readouterr()
    row = json.loads(terminal.out)
    assert row["status"] == "completed" and row["baseline_trace"] and row["feedback"]
    assert row == DiagnosisService(db).sessions.get(row["id"])
    assert "SYNTHETIC_QUERY_DEBUG" not in terminal.out
    assert not terminal.err


def test_score_summary_shows_prediction_reference_and_incomplete_usage():
    row = {
        "id": "example-session",
        "status": "completed",
        "report": {
            "component": "app/checkoutservice",
            "fault_type": "unknown",
            "summary": "长诊断说明" * 200,
        },
        "evaluation": {
            "status": "completed",
            "component_accuracy": 1,
            "fault_type_accuracy": 0,
            "joint_accuracy": 0,
            "reference": {"component": "app/checkoutservice", "fault_type": "code_busy_loop"},
        },
        "metrics": {
            "elapsed_seconds": 165.73,
            "model_calls": 24,
            "tokens": 261528,
            "usage_complete": False,
            "tool_calls": 38,
            "diagnostic_executed_calls": 27,
            "diagnostic_cache_hits": 2,
            "agents_created": 2,
            "peak_concurrency": 2,
        },
    }
    summary = cli.run_summary(row)
    assert "unknown（未查明）" in summary and "组件正确；类型错误；联合错误" in summary
    assert "code_busy_loop" in summary and "261,528（仅已知部分） Token" in summary
    assert "165.73秒" in summary and len(summary) < 1000
    assert row["report"]["summary"] == "长诊断说明" * 200  # 只裁剪展示，不改原始内容。


def test_failed_run_still_exits_nonzero_and_prints_diagnostic_status(tmp_path, monkeypatch, capsys):
    db = tmp_path / "failed.sqlite3"
    monkeypatch.setattr(sys, "argv", ["opspilot", "--db", str(db), "run", "--max-model-calls", "1"])
    monkeypatch.setattr(cli, "LLMClient", forbid_real)
    monkeypatch.setattr(config, "Settings", forbid_real)
    with pytest.raises(SystemExit) as exit:
        cli.main()
    assert exit.value.code == 1
    text = capsys.readouterr().out
    assert "未形成报告" in text and "model_budget_exhausted" in text
    assert "会话ID：" in text and DiagnosisService(db).sessions.list()[0]["status"] == "failed"


@pytest.mark.parametrize(
    "score,expected",
    [
        ({"status": "unavailable", "error": "benchmark_evaluation_unavailable"}, "评分：不可用"),
        ({"status": "not_applicable"}, "评分：未评分"),
        (
            {"status": "completed", "joint_accuracy": 1, "persistence_status": "failed"},
            "评分保存：失败",
        ),
    ],
)
def test_scoring_errors_are_visible_without_full_debug_dump(score, expected):
    row = {
        "id": "example",
        "status": "completed",
        "report": MockModel.report(),
        "evaluation": score,
    }
    assert expected in cli.run_summary(row)


def test_console_capture_is_restored_and_archived_on_cancellation(tmp_path, monkeypatch, capsys):
    db = tmp_path / "cancelled.sqlite3"

    async def interrupted(args, *, session_id=None, event_listener=None):
        service = DiagnosisService(args.db)
        service.sessions.put(session_id, "cancelled", {"config": {"mode": "feedback"}})
        print("PARTIAL_QUERY_DEBUG")
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "async_main", interrupted)
    args = cli.parser().parse_args(["--db", str(db), "run"])
    with pytest.raises(KeyboardInterrupt):
        cli.run_command(args)
    print("VISIBLE_AFTER_CANCEL")
    terminal = capsys.readouterr().out
    assert terminal.endswith("VISIBLE_AFTER_CANCEL\n") and "已中断" in terminal
    assert "PARTIAL_QUERY_DEBUG" not in terminal
    service = DiagnosisService(db)
    row = service.sessions.list()[0]
    assert service.events.session_events(row["id"])[0]["data"]["text"] == "PARTIAL_QUERY_DEBUG\n"


def test_summary_removes_terminal_controls_and_multiline_injection():
    row = {
        "id": "session",
        "status": "completed",
        "report": {**MockModel.report(), "summary": "text\x1b[2J\nFORGED\rline\u202e"},
    }
    text = cli.run_summary(row)
    assert "\x1b" not in text and "\u202e" not in text
    assert "\nFORGED" not in text


def test_sessions_command_keeps_json_output(tmp_path, monkeypatch, capsys):
    db = tmp_path / "sessions.sqlite3"
    monkeypatch.setattr(sys, "argv", ["opspilot", "--db", str(db), "sessions"])
    cli.main()
    assert json.loads(capsys.readouterr().out) == []
