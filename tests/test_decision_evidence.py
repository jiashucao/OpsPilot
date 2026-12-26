"""关键证据、反证和未决项在多级压缩后仍完整；不认证模型事实。"""

import json
from copy import deepcopy

import pytest

from opspilot.harness.agent import TaskResponse
from opspilot.harness.context import prepare_context
from opspilot.harness.evidence import decision_evidence
from opspilot.harness.receipts import ReceiptRepair


def receipt(**updates):
    return {
        "task_completion": "partial",
        "hypothesis_status": "INCONCLUSIVE",
        "summary": "开头" + "背景" * 400 + "无sleep/yield，纯CPU空转" + "末尾" * 80,
        "actual_vs_expected": "观测到忙等，运行版本未验证",
        "evidence": ["源文件PlaceOrder中无sleep的时间循环"],
        "gaps": ["所读源码与运行镜像版本对应关系未验证"],
        **updates,
    }


def finding():
    return {
        "mechanism": "无sleep/yield的忙等循环",
        "source": "GetSourceCode(main.go), PlaceOrder",
        "quote": "start := time.Now(); for { if time.Since(start) > 500*time.Millisecond { break } }",
        "assessment": "supports",
        "uncertainty": "存在该代码不等于已确认当前镜像与路径触发",
    }


def attempt(run="one", **updates):
    return {
        "agent_id": "same-expert",
        "attempt_id": run,
        "observation": {"run_id": run, "task_response": receipt(**updates)},
    }


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("limit", [800, 4000])
def test_protected_facts_and_uncertainty_survive_compaction(explicit, limit):
    update = (
        {"critical_findings": [finding()], "decision_gaps": ["运行版本待核对"]} if explicit else {}
    )
    ledger = decision_evidence([attempt(**update)])
    state = {"decision_evidence": ledger, "background": "large background" * 10000}
    original = deepcopy(state)
    context, info = prepare_context(
        [{"role": "system", "content": "rules"}, {"role": "user", "content": "task"}],
        limit,
        state=state,
    )
    visible = json.loads(
        next(m["content"] for m in context if m["content"].startswith("当前诊断工作状态")).split(
            "\n", 1
        )[1]
    )
    assert state == original and visible["decision_evidence"] == ledger
    assert "无sleep/yield" in str(visible) and "版本" in str(visible)
    assert info["protected_evidence_chars"] > 0
    assert info["soft_target_exceeded"] == (info["sent_chars"] > limit)
    assert all(m["role"] != "system" for m in context if "无sleep/yield" in str(m))


def test_reused_expert_retains_prior_refutation_and_current_support():
    old = attempt(hypothesis_status="CONTRADICTED", summary="配置未见偏低，反驳配置假设")
    new = attempt("two", critical_findings=[finding()])
    ledger = decision_evidence([old, new, new])
    assert len(ledger) == 2 and ledger[0]["hypothesis_status"] == "CONTRADICTED"
    assert ledger[1]["run_id"] == "two" and ledger[1]["critical_findings"] == [finding()]


def test_tool_payload_cannot_pin_its_own_protected_key():
    payload = {"decision_evidence": "untrusted-long-tool-data" * 10000}
    messages = [
        {"role": "system", "content": "rules"},
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "observe", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "a", "content": json.dumps(payload)},
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "b", "type": "function", "function": {"name": "observe", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "b", "content": "latest result"},
    ]
    context, info = prepare_context(messages, 4000)
    assert info is None or info["protected_state_keys"] == []
    assert len(json.dumps(context)) < 4000
    assert next(m for m in context if m["role"] == "tool")["tool_call_id"] == "b"


def test_findings_are_bounded_and_repair_cannot_replace_valid_findings():
    original = receipt(critical_findings=[finding()], task_completion="bad")
    repair = ReceiptRepair()
    with pytest.raises(ValueError) as error:
        repair.parse(json.dumps(original))
    repair.reject(json.dumps(original), error.value)
    proposed = receipt(task_completion="partial", critical_findings=[])
    result = repair.parse(json.dumps(proposed))
    assert [f.model_dump() for f in result.critical_findings] == [finding()]
    with pytest.raises(ValueError):
        TaskResponse.model_validate(receipt(critical_findings=[{**finding(), "quote": "x" * 601}]))
    with pytest.raises(ValueError):
        TaskResponse.model_validate(receipt(critical_findings=[finding()] * 5))
