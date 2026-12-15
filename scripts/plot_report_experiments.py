"""从冻结实验结果生成汇报图，不调用模型；用已安装Matplotlib的Python运行。"""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager


def draw(directory):
    directory = Path(directory)
    result = json.loads((directory / "RESULT.json").read_text())
    font = next(
        (
            p
            for p in [
                Path("/System/Library/Fonts/PingFang.ttc"),
                Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
                Path("/System/Library/Fonts/STHeiti Medium.ttc"),
            ]
            if p.exists()
        ),
        Path("missing-font"),
    )
    if font.exists():
        font_manager.fontManager.addfont(str(font))
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=font).get_name()
    plt.rcParams.update({"axes.unicode_minus": False, "font.size": 11})
    out = directory / "figures"
    out.mkdir(exist_ok=True)
    colors = ["#9ca9a1", "#26765d"]
    labels = {"off": "关闭自反馈", "on": "开启自反馈", "baseline": "V0", "candidate": "V1候选"}
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.5), constrained_layout=True)
    for ax, study, title in zip(
        axes, ["feedback", "skill"], ["任务内自反馈", "Skill 独立案例验证"], strict=True
    ):
        summary = result["comparisons"][study]
        for i, (arm, data) in enumerate(summary["arms"].items()):
            values = [
                100 * (data[k] or 0)
                for k in ("component_accuracy", "fault_type_accuracy", "joint_accuracy")
            ]
            bars = ax.bar(
                [x - 0.18 + i * 0.36 for x in range(3)],
                values,
                0.34,
                label=f"{labels[arm]}（n={data['n']}）",
                color=colors[i],
            )
            ax.bar_label(bars, labels=[f"{v:.1f}%" for v in values], padding=3, fontsize=10)
        ax.set_xticks(range(3), ["组件", "故障类型", "联合"])
        ax.set_ylim(0, 112)
        ax.set_ylabel("精确匹配正确率（%）")
        ax.set_title(title)
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.13), ncol=2, frameon=False)
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y", alpha=0.15)
        ax.set_axisbelow(True)
    fig.suptitle(
        f"真实模型对照 · {result['completed']}/{result['planned']} 次诊断 · {result['status']}\n每例一次重复，失败保留；两个实验的案例集合不同，分别比较",
        fontsize=12,
    )
    fig.savefig(out / "accuracy.png", dpi=180)
    fig.savefig(out / "accuracy.pdf")
    plt.close(fig)
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.5), constrained_layout=True)
    for ax, study, title in zip(
        axes, ["feedback", "skill"], ["任务内自反馈", "Skill 候选"], strict=True
    ):
        summary = result["comparisons"][study]
        arms = list(summary["arms"])
        totals = summary["complete_resource_totals"]
        values = [
            100 * totals[arms[1]][k] / totals[arms[0]][k] if totals[arms[0]][k] else 0
            for k in ("tokens", "model_calls", "elapsed_seconds")
        ]
        ax.bar(range(3), values, color=colors[1], width=0.5)
        ax.axhline(100, color=colors[0], linestyle="--", label="旧组 = 100%")
        for i, v in enumerate(values):
            ax.text(i, v + 3, f"{v:.1f}%", ha="center")
        ax.set_xticks(range(3), ["Token", "模型调用", "耗时"])
        ax.set_ylim(0, max(125, max(values, default=100) + 25))
        ax.set_ylabel("新组 / 旧组资源消耗（%）")
        ax.set_title(f"{title} · 完整资源配对 n={summary['complete_resource_pairs']}")
        ax.legend(frameon=False)
        ax.spines[["top", "right"]].set_visible(False)
    fig.suptitle(
        "资源比较仅包含两组均完成且用量齐全的配对；不是全体案例节省结论\n不能把失败或缺失用量当作节省；正确性同时查看上图与逐例表",
        fontsize=12,
    )
    fig.savefig(out / "resources.png", dpi=180)
    fig.savefig(out / "resources.pdf")
    plt.close(fig)
    print(out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    draw(parser.parse_args().directory)
