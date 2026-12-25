"""答案格式归一化不能借助标准答案猜目标，也不能合并不同故障。"""

import copy
import json
from types import SimpleNamespace

import pytest

from opspilot.environments.mock import MockEnvironment
from opspilot.environments.taxonomy import normalize_component, public_components
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.harness.mock_model import MockModel
from opspilot.harness.reports import report_json_text
from opspilot.orchestration.master import report_schema
from opspilot.orchestration.service import DiagnosisService, RunConfig

CATALOG = ("app/checkout", "app/cart", "node/worker-01", "namespace/boutique")


@pytest.fixture
def evaluator(tmp_path, monkeypatch):
    import opspilot.evaluation.cloudops as module

    contract = tmp_path / "agents/cloudops_agent/runtime/contracts.py"
    contract.parent.mkdir(parents=True)
    contract.write_text("# synthetic public contract; no case answers")
    public = SimpleNamespace(
        SYSTEM_VALID_SERVICES={"boutique": ["checkout", "cart"]},
        VALID_NODES=["worker-01"],
        SYSTEM_VALID_NAMESPACES={"boutique": ["boutique"]},
    )
    monkeypatch.setattr(module, "official_module", lambda *_: public)
    for case, component in [("one", "app/checkout"), ("two", "app/cart")]:
        directory = tmp_path / "benchmark/boutique/runtime" / case
        directory.mkdir(parents=True)
        (directory / "metadata.json").write_text(
            json.dumps(
                {
                    "query": "same public symptom",
                    "result": {
                        "fault_object": component,
                        "root_cause": "connection_pool_exhaustion",
                    },
                }
            )
        )
    result = CloudOpsEvaluator(tmp_path)

    def unavailable(*_):
        raise ValueError("synthetic process labels absent")

    monkeypatch.setattr(result, "_evaluate_process", unavailable)
    return result


@pytest.mark.parametrize(
    "value", ["checkout", "  CHECKOUT  ", "`APP/checkout`", " APP : Checkout ", "app：checkout"]
)
def test_unambiguous_format_variants_score_without_changing_original(evaluator, value):
    report = {
        **MockModel.report(),
        "component": value,
        "fault_type": " Connection-Pool-Exhaustion ",
    }
    before = copy.deepcopy(report)
    score = evaluator.evaluate("boutique/runtime/one", report, [])
    assert report == before and score["prediction"]["component"] == value
    assert score["joint_accuracy"] == 1 and score["strict"]["joint_accuracy"] == 0
    assert score["normalization"]["format_only_match"]
    assert score["normalization"]["prediction"]["component"] == "app/checkout"


def test_normalization_does_not_follow_case_answer(evaluator):
    report = {**MockModel.report(), "component": "checkout"}
    a = evaluator.evaluate("boutique/runtime/one", report, [])
    b = evaluator.evaluate("boutique/runtime/two", report, [])
    assert a["normalization"]["prediction"] == b["normalization"]["prediction"]
    assert a["joint_accuracy"] == 1 and b["joint_accuracy"] == 0


@pytest.mark.parametrize(
    "target",
    [
        "node/worker-01",
        "namespace/boutique",
        "app/cart",
        "app/checkout-extra",
        "checkout-7c8df-abcde",
        "checkout or cart",
        "the root cause is checkout",
    ],
)
def test_wrong_target_or_narrative_is_not_fuzzy_matched(evaluator, target):
    score = evaluator.evaluate(
        "boutique/runtime/one", {**MockModel.report(), "component": target}, []
    )
    assert score["joint_accuracy"] == 0


@pytest.mark.parametrize(
    "fault", ["unknown", "node_network_delay", "connection_pool_exhaustion_extra", "连接池可能满了"]
)
def test_wrong_mechanism_is_not_turned_into_correct_type(evaluator, fault):
    score = evaluator.evaluate(
        "boutique/runtime/one",
        {**MockModel.report(), "component": "checkout", "fault_type": fault},
        [],
    )
    assert score["component_accuracy"] == 1 and score["joint_accuracy"] == 0


def test_ambiguous_bare_name_is_rejected_even_if_one_option_is_expected(evaluator, monkeypatch):
    import opspilot.evaluation.cloudops as module

    candidates = ("app/checkout", "namespace/checkout")
    assert normalize_component("checkout", candidates) == "checkout"
    monkeypatch.setattr(module, "public_components", lambda *_: candidates)
    score = evaluator.evaluate("boutique/runtime/one", MockModel.report(), [])
    assert score["component_accuracy"] == 0
    schema = report_schema(SimpleNamespace(components=candidates))
    with pytest.raises(ValueError):
        schema.model_validate(MockModel.report())


def test_public_catalog_does_not_read_metadata(tmp_path):
    path = tmp_path / "agents/cloudops_agent/runtime/contracts.py"
    path.parent.mkdir(parents=True)
    path.write_text("# public contract")
    (tmp_path / "metadata.json").write_text("invalid private answer must not be read")
    catalog = public_components(
        tmp_path,
        lambda *_: SimpleNamespace(
            SYSTEM_VALID_SERVICES={"train-ticket": ["ts-order-service"]},
            VALID_NODES=["worker-01"],
            SYSTEM_VALID_NAMESPACES={"train-ticket": ["train-ticket"]},
        ),
        "trainticket",
    )
    assert catalog == ("app/ts-order-service", "namespace/train-ticket", "node/worker-01")


def test_report_schema_exposes_full_catalog_preserves_raw_and_rejects_unknown():
    schema = report_schema(
        SimpleNamespace(components=CATALOG, fault_types=("connection_pool_exhaustion", "unknown"))
    )
    original = {
        **MockModel.report(),
        "component": " CHECKOUT ",
        "fault_type": "Connection-Pool-Exhaustion",
    }
    report = schema.model_validate(original)
    assert report.component == "app/checkout"
    assert report._original_report == original
    assert set(schema.model_json_schema()["properties"]["component"]["enum"]) == set(CATALOG)
    with pytest.raises(ValueError):
        schema.model_validate({**original, "component": "unknown-component"})


async def test_mock_end_to_end_stores_raw_and_canonical_report_and_strict_score(
    tmp_path, evaluator
):
    class Environment(MockEnvironment):
        components = CATALOG
        fault_types = ("connection_pool_exhaustion", "unknown")

    class FormatModel(MockModel):
        @staticmethod
        def report():
            return {
                **MockModel.report(),
                "component": "CHECKOUT",
                "fault_type": "Connection-Pool-Exhaustion",
            }

    service = DiagnosisService(tmp_path / "sessions.sqlite3")
    row = await service.run(FormatModel(), Environment())
    assert row["status"] == "completed"
    assert row["report"]["component"] == "app/checkout"
    assert row["report_original"]["component"] == "CHECKOUT"
    events = service.events.session_events(row["id"])
    score = evaluator.evaluate("boutique/runtime/one", row["report"], events)
    assert score["prediction"]["component"] == "CHECKOUT"
    assert score["joint_accuracy"] == 1 and score["strict"]["joint_accuracy"] == 0
    assert score["normalization"]["original_prediction_source"] == "accepted_report_events"
    assert row["metrics"]["model_calls"] == 10  # 格式规范化本身不增加模型请求。


@pytest.mark.parametrize("component,fault", [(None, None), ([], {}), ("", "")])
def test_invalid_fields_do_not_crash_or_score_as_correct(evaluator, component, fault):
    score = evaluator.evaluate(
        "boutique/runtime/one", {"component": component, "fault_type": fault}, []
    )
    assert score["joint_accuracy"] == 0


async def test_fenced_single_report_is_normalized_and_original_fields_retained(tmp_path, evaluator):
    from opspilot.harness.mock_model import response

    class Environment(MockEnvironment):
        components = CATALOG
        fault_types = ("connection_pool_exhaustion", "unknown")

    class FencedModel(MockModel):
        async def chat(self, messages, tools=None):
            reply = await super().chat(messages, tools)
            if reply.message.content:
                body = json.loads(reply.message.content)
                body["component"] = " Checkout "
                return response("```json\n" + json.dumps(body) + "\n```")
            return reply

    service = DiagnosisService(tmp_path / "single.sqlite3")
    row = await service.run(FencedModel(), Environment(), RunConfig(mode="single"))
    assert row["status"] == "completed" and row["report"]["component"] == "app/checkout"
    assert row["report_original"]["component"] == " Checkout "
    score = evaluator.evaluate(
        "boutique/runtime/one", row["report"], service.events.session_events(row["id"])
    )
    assert score["joint_accuracy"] == 1 and score["strict"]["joint_accuracy"] == 0
    assert report_json_text("解释\n```json\n{}\n```").startswith("解释")


async def test_invalid_component_is_rejected_then_valid_submission_can_finish():
    from opspilot.orchestration.master import Master

    class Environment(MockEnvironment):
        components = CATALOG
        fault_types = ("connection_pool_exhaustion", "unknown")

    master = Master(MockModel(), Environment(), None, feedback=False)
    master.scheduler.evidence.append({"observed": True})
    invalid = await master.registry.execute(
        "finish_diagnosis",
        json.dumps({**MockModel.report(), "component": "checkout or cart"}),
        master.registry.names(),
        1,
    )
    assert not invalid["ok"] and invalid["error"] == "invalid_arguments" and master.report is None
    accepted = await master.registry.execute(
        "finish_diagnosis", json.dumps(MockModel.report()), master.registry.names(), 1
    )
    assert accepted["ok"] and master.report["component"] == "app/checkout"


def test_new_scoring_version_does_not_reuse_or_overwrite_old_score(
    evaluator, tmp_path, monkeypatch
):
    import hashlib
    import sqlite3

    from fastapi.testclient import TestClient

    from opspilot.api.app import create_app
    from opspilot.persistence.evaluations import EvaluationStore

    def unavailable(*_):
        raise ValueError("synthetic process labels absent")

    monkeypatch.setattr(CloudOpsEvaluator, "_evaluate_process", unavailable)
    db = tmp_path / "cache.sqlite3"
    app = create_app(db, benchmark_root=evaluator.root)
    case = "boutique/runtime/one"
    payload = {
        "query": "synthetic",
        "config": {"case_id": case, "mode": "dynamic"},
        "environment": "CloudOpsEnvironment",
        "report": MockModel.report(),
    }
    app.state.service.sessions.put("old", "completed", payload)
    digest = hashlib.sha256(
        json.dumps(
            {"case_id": case, "status": "completed", "report": payload["report"]},
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    EvaluationStore(db).append("old", digest, {"method": "exact_match", "joint_accuracy": 0})
    before = app.state.service.sessions.get("old")
    with TestClient(app) as client:
        result = client.get("/api/sessions/old").json()
        assert result["evaluation"]["joint_accuracy"] == 1
        assert result["evaluation"]["strict"]["joint_accuracy"] == 0
    assert app.state.service.sessions.get("old") == before
    with sqlite3.connect(db) as connection:
        rows = connection.execute("SELECT payload FROM session_evaluations ORDER BY id").fetchall()
    assert len(rows) == 2 and json.loads(rows[0][0])["joint_accuracy"] == 0
