"""只读原始结果，生成便于查看的前后对照与学习成本报告，不发模型请求。"""

import argparse
import json
from pathlib import Path


def report(directory):
    directory = Path(directory)
    result = json.loads((directory / "RESULT.json").read_text())
    comparison = result.get("comparison")
    lines = [
        "# Skill 积累案例前后对照",
        "",
        "这是同一积累案例的一次前后复测，不是独立测试集或统计显著性结论。",
        "候选未自动激活；正式激活仍需独立验证及确认。原始失败与不利结果全部保留。",
        "",
    ]
    if comparison:
        before, after = comparison["baseline"], comparison["candidate"]
        if (
            not comparison["all_reports_complete"]
            or not before["usage_complete"]
            or not after["usage_complete"]
        ):
            lines += [
                "**存在失败或用量不完整：下表仍保留全部案例，失败按未正确完成计入；Token是已知消耗。不能据整批资源总量宣称节省，应另看完整配对。**",
                "",
            ]
        lines += ["| 指标 | V0 基线 | V1 候选 |", "|---|---:|---:|"]
        for label, key in (
            ("组件正确率", "component_accuracy"),
            ("类型正确率", "fault_type_accuracy"),
            ("联合正确率", "joint_accuracy"),
        ):
            lines.append(f"| {label} | {before[key]:.1%} | {after[key]:.1%} |")
        lines.append(
            f"| 完成报告 | {before['completed']}/{before['n']} | {after['completed']}/{after['n']} |"
        )
        for label, key in (
            ("累计诊断时间（秒）", "elapsed_seconds"),
            ("Token", "tokens"),
            ("模型调用", "model_calls"),
            ("工具调用", "tool_calls"),
        ):
            lines.append(
                f"| {label} | {before['totals'][key]:,.2f} | {after['totals'][key]:,.2f} |"
            )
        lines += [
            "",
            f"诊断用量完整：V0={before['usage_complete']}，V1={after['usage_complete']}。",
            "时间为逐例elapsed_seconds之和，不能当成统一机器负载下的性能基准。",
            "",
            "## 逐例结果",
            "",
            "| 案例 | V0 组件 / 类型 | V0 联合正确 | V1 组件 / 类型 | V1 联合正确 |",
            "|---|---|---:|---|---:|",
        ]
        rows = result["runs"]
        for old, new in zip(
            [r for r in rows if r["arm"] == "baseline"],
            [r for r in rows if r["arm"] == "candidate"],
            strict=True,
        ):
            old_report, new_report = old.get("report") or {}, new.get("report") or {}
            lines.append(
                f"| {old['case_id']} | {old_report.get('component')} / {old_report.get('fault_type')} | "
                f"{old['evaluation']['joint_accuracy']} | {new_report.get('component')} / {new_report.get('fault_type')} | "
                f"{new['evaluation']['joint_accuracy']} |"
            )
    else:
        lines += ["未产生可复测候选：" + result["reason"], ""]
    learning = result.get("learning_sessions", [])
    lines += [
        "",
        "## 一次性学习开销",
        "",
        "包含离线纠错复核和Skill候选生成，未混入上方诊断Token；没有把学习成本算成免费。",
        "",
    ]
    for key in ("elapsed_seconds", "tokens", "model_calls", "tool_calls"):
        total = sum(r.get("metrics", {}).get(key, 0) for r in learning)
        lines.append(f"- {key}: {total:,.2f}")
    lines += [
        "",
        "## 本地证据",
        "",
        "- versions/v0：原技能集合。",
        "- versions/vN/SKILL.md、version.json、changes.diff：完整候选、来源和变更。",
        "- sessions.sqlite3：完整事件、诊断、复核与候选版本。",
        "- run-N.json、reviews.json、RESULT.json：逐例结果、纠错反馈及汇总。",
        "- source.zip / resume-source-*.zip：运行代码快照；plan.json：原配置。",
        "",
        "部分官方milestone缺description时，过程分标为不可用，最终正确率仍使用原始组件/类型精确匹配。",
        "",
    ]
    (directory / "REPORT.md").write_text("\n".join(lines))
    return directory / "REPORT.md"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory")
    args = parser.parse_args()
    print(report(args.directory))
