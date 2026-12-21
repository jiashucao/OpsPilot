"""已退役的 Skill 进化实验入口；历史结果保留，只读报告仍可查看。"""


def prepare(parent):
    raise RuntimeError("Skill evolution has been removed; historical experiments cannot resume")


async def run(directory):
    raise RuntimeError("Skill evolution has been removed; historical experiments cannot resume")


if __name__ == "__main__":
    raise SystemExit("Skill 进化已移除；此入口不能启动或恢复实验，历史数据未改动。")
