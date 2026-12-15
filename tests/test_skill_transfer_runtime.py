"""通过真实Runtime执行的合成迁移；策略模型是脚本，不把它当真实LLM进化效果。"""

import pytest

from scripts.mock_skill_transfer import run_demo


@pytest.mark.parametrize("existing_skill", [True, False])
async def test_new_skill_changes_evidence_acquisition_on_different_cases(tmp_path, existing_skill):
    result = await run_demo(tmp_path / "demo", existing_skill=existing_skill)
    assert result["source"]["answer"] == "unknown"
    assert result["source"]["tools"] == ["read_status"]
    assert result["witness"]["tools"] == ["read_probe"]
    assert result["operation"] == ("append" if existing_skill else "create")
    assert result["original_preserved"]
    assert result["validation"]["accepted"] and result["version"]["status"] == "validated"
    for pair in result["validation"]["pairs"]:
        if pair["case_id"].startswith("probe"):
            assert pair["baseline"]["score"] == 0 and pair["candidate"]["score"] == 1
            assert pair["baseline"]["tools"] == ["read_status"]
            assert pair["candidate"]["tools"] == ["read_probe"]
            assert pair["candidate"]["service"] != result["source"]["service"]
            assert pair["candidate"]["port"] != result["source"]["port"]
        else:
            assert pair["baseline"]["score"] == pair["candidate"]["score"] == 1
            assert pair["candidate"]["answer"] == "no_mismatch"
    assert result["followup"]["tools"] == ["read_probe"]
    assert result["followup"]["answer"] == "probe_protocol_mismatch"
