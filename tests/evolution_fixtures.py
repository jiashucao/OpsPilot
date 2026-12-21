"""静态 Skill 测试数据；保留原辅助文件路径，不再提供进化功能。"""


def write_static_skill(
    directory, name="diagnostic-evidence", kind="diagnostic", body="检查真实观测"
):
    path = directory / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name}\ndescription: 静态测试技能\nkind: {kind}\n---\n{body}\n")
    return path
