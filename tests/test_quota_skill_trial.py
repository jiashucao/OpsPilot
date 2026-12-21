"""退役专项不得创建批次或恢复历史付费步骤。"""

import pytest

from scripts import quota_skill_trial as trial


async def test_retired_quota_trial_rejects_without_writing(tmp_path):
    output = tmp_path / "never-created"
    with pytest.raises(RuntimeError, match="removed"):
        trial.prepare(output)
    with pytest.raises(RuntimeError, match="removed"):
        await trial.run(output)
    assert not output.exists()
