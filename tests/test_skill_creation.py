"""静态 Skill 仍校验格式与目录边界。"""

import pytest

from opspilot.evolution.skills import SkillLoader, parse_skill
from tests.evolution_fixtures import write_static_skill


@pytest.mark.parametrize(
    "markdown",
    [
        "正文缺少frontmatter",
        "---\nname: ../escape\ndescription: test\nkind: diagnostic\n---\nbody",
        "---\nname: valid\ndescription: test\nkind: executable\n---\nbody",
        "---\nname: valid\ndescription: test\nkind: diagnostic\n---\n",
    ],
)
def test_invalid_static_skill_rejected(markdown):
    with pytest.raises(ValueError):
        parse_skill(markdown)


def test_symlink_outside_skill_root_rejected(tmp_path):
    outside = write_static_skill(tmp_path / "outside")
    root = tmp_path / "skills"
    (root / "escape").mkdir(parents=True)
    (root / "escape" / "SKILL.md").symlink_to(outside)
    with pytest.raises(ValueError, match="escapes"):
        SkillLoader(root)
