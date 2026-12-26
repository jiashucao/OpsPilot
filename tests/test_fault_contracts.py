"""公开类型目标契约：拒绝不匹配，不根据参考答案纠正组件。"""

import json
from types import SimpleNamespace

import pytest

from opspilot.environments.mock import MockEnvironment
from opspilot.environments.taxonomy import public_fault_contracts
from opspilot.harness.mock_model import MockModel, response
from opspilot.orchestration.master import report_schema
from opspilot.orchestration.service import DiagnosisService, RunConfig

RULES = {
    "node_cordon_mismatch": {
        "target": "app",
        "description": "Pod cannot be scheduled because the node is cordoned",
    },
    "taint_toleration_mismatch": {"target": "app", "description": "taint and toleration mismatch"},
    "node_network_delay": {"target": "node", "description": "node network delay"},
    "namespace_service_quota_exceeded": {
        "target": "namespace",
        "description": "service quota exceeded",
    },
}


@pytest.mark.parametrize(
    "fault,wrong,right",
    [
        ("node_cordon_mismatch", "node/worker-01", "app/checkout"),
        ("taint_toleration_mismatch", "node/worker-01", "app/checkout"),
        ("node_network_delay", "app/checkout", "node/worker-01"),
        ("namespace_service_quota_exceeded", "app/checkout", "namespace/boutique"),
    ],
)
def test_wrong_scope_rejected_and_observed_target_required(fault, wrong, right):
    schema = report_schema(SimpleNamespace(fault_contracts=RULES))
    with pytest.raises(ValueError) as error:
        schema.model_validate({**MockModel.report(), "component": wrong, "fault_type": fault})
    assert error.value.errors()[0]["type"] == "fault_target_scope_mismatch"
    assert (
        schema.model_validate(
            {**MockModel.report(), "component": right, "fault_type": fault}
        ).component
        == right
    )


def test_global_rules_parse_without_reading_case_answer(tmp_path):
    contract = tmp_path / "agents/cloudops_agent/runtime/contracts.py"
    contract.parent.mkdir(parents=True)
    contract.write_text("# global contract")
    (tmp_path / "metadata.json").write_text("PRIVATE_DO_NOT_READ")
    rules = public_fault_contracts(
        tmp_path,
        lambda *_: SimpleNamespace(
            root_cause_list_str="- cordoned_nodes (Requires Target: APP): cordon\n- node_network_delay (Requires Target: NODE): delay"
        ),
    )
    assert rules["node_cordon_mismatch"]["target"] == "app"
    assert rules["node_network_delay"]["target"] == "node"
    # 缺失公开契约时不猜目标规则；unknown也不被强行映射。
    assert public_fault_contracts(tmp_path / "missing", None) == {}
    schema = report_schema(SimpleNamespace(fault_contracts=rules))
    assert (
        schema.model_validate({**MockModel.report(), "fault_type": "unknown"}).fault_type
        == "unknown"
    )


async def test_rejected_terminal_submission_can_be_corrected_with_mock(tmp_path):
    class Environment(MockEnvironment):
        fault_contracts = RULES
        fault_types = ("node_cordon_mismatch", "unknown")
        components = ("app/checkout", "node/worker-01")

    class Model(MockModel):
        submissions = 0

        async def chat(self, messages, tools=None):
            if {t["function"]["name"] for t in tools or []} == {"finish_diagnosis"}:
                self.submissions += 1
                return response(
                    name="finish_diagnosis",
                    arguments={
                        **self.report(),
                        "fault_type": "node_cordon_mismatch",
                        "component": "node/worker-01" if self.submissions == 1 else "app/checkout",
                    },
                )
            return await super().chat(messages, tools)

    service = DiagnosisService(tmp_path / "mock.sqlite3")
    model = Model()
    run = await service.run(model, Environment(), RunConfig(mode="feedback"))
    assert run["status"] == "completed" and model.submissions == 2
    assert run["report"]["component"] == "app/checkout"
    events = service.events.session_events(run["id"])
    results = [
        e["data"]["result"]
        for e in events
        if e["kind"] == "tool_finished" and e["data"].get("name") == "finish_diagnosis"
    ]
    assert not results[0]["ok"] and results[1]["ok"]
    assert "fault_target_scope_mismatch" in json.dumps(results[0])
    assert all("reference" not in e["data"] for e in events if e["kind"] == "llm_requested")
