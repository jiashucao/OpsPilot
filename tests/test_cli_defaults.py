"""简化CLI只需案例和描述；通过Mock验证配置及模型选择，不读取真实凭据。"""

import pytest

from opspilot import cli, config
from opspilot.environments.mock import MockEnvironment
from opspilot.harness.mock_model import MockModel


def forbid_real(*args, **kwargs):
    raise AssertionError("Unexpected real model setup")


async def test_plain_run_stays_mock(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "LLMClient", forbid_real)
    monkeypatch.setattr(config, "Settings", forbid_real)
    args = cli.parser().parse_args(["--db", str(tmp_path / "demo.sqlite3"), "run"])
    run = await cli.async_main(args)
    assert run["status"] == "completed" and run["model"] == "MockModel"
    assert run["environment"] == "MockEnvironment"
    assert run["query"] == MockEnvironment.query
    assert run["config"]["mode"] == "dynamic" and not run["feedback"]


@pytest.mark.parametrize("legacy_real_flag", [False, True])
async def test_case_and_query_select_default_dataset_and_real_client(
    tmp_path, monkeypatch, legacy_real_flag
):
    opened = []
    environments = []

    class OfflineClient(MockModel):
        def __init__(self, settings):
            opened.append(settings)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            opened.append("closed")

    class Dataset(MockEnvironment):
        def __init__(self, root, case_id, query):
            environments.append((root, case_id, query))
            self.query = query

    from types import SimpleNamespace

    monkeypatch.setattr(
        config,
        "Settings",
        lambda: SimpleNamespace(
            model_copy=lambda update: (
                "offline-settings" if update == {"llm_timeout": None} else None
            )
        ),
    )
    monkeypatch.setattr(cli, "LLMClient", OfflineClient)
    monkeypatch.setattr(cli, "CloudOpsEnvironment", Dataset)
    args = cli.parser().parse_args(
        [
            "--db",
            str(tmp_path / "case.sqlite3"),
            "run",
            "--case-id",
            "boutique/admission/1",
            "--query",
            "Service unreachable",
            *(["--real"] if legacy_real_flag else []),
        ]
    )
    run = await cli.async_main(args)
    assert opened == ["offline-settings", "closed"]
    assert environments == [
        (str(cli.DEFAULT_BENCHMARK_ROOT), "boutique/admission/1", "Service unreachable")
    ]
    assert run["status"] == "completed" and run["config"]["mode"] == "dynamic"
    assert run["config"]["timeout"] is None and run["config"]["split"] == "demo"
    assert run["config"]["case_id"] == "boutique/admission/1"


def test_advanced_overrides_and_explicit_real_mock_still_supported(tmp_path):
    args = cli.configure_run(
        cli.parser().parse_args(
            [
                "run",
                "--case-id",
                "trainticket/runtime/1",
                "--query",
                "Slow",
                "--benchmark-root",
                str(tmp_path),
                "--mode",
                "dynamic",
                "--timeout",
                "12",
            ]
        )
    )
    assert args.benchmark_root == str(tmp_path) and args.real
    assert args.mode == "dynamic" and args.timeout == 12
    synthetic = cli.configure_run(cli.parser().parse_args(["run", "--real"]))
    assert synthetic.real and synthetic.benchmark_root is None
    assert synthetic.query == MockEnvironment.query


@pytest.mark.parametrize(
    "flags",
    [
        ["--case-id", "boutique/admission/1"],
        ["--case-id", "boutique/admission/1", "--query", "  "],
        ["--benchmark-root", "/missing"],
        ["--mcp-url", "http://127.0.0.1:8001/mcp"],
        [
            "--case-id",
            "boutique/admission/1",
            "--query",
            "Slow",
            "--mcp-url",
            "http://127.0.0.1:8001/mcp",
            "--real",
        ],
    ],
)
async def test_incomplete_or_conflicting_inputs_rejected_before_credentials(
    tmp_path, monkeypatch, flags
):
    monkeypatch.setattr(cli, "LLMClient", forbid_real)
    monkeypatch.setattr(config, "Settings", forbid_real)
    db = tmp_path / "never-created.sqlite3"
    args = cli.parser().parse_args(["--db", str(db), "run", *flags])
    with pytest.raises(ValueError):
        await cli.async_main(args)
    assert not db.exists()
