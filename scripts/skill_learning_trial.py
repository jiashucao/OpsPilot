"""历史结果统计兼容入口；Skill 学习与付费复测已移除。"""


def summary(rows):
    if not rows:
        return {"n": 0}
    complete = [r for r in rows if r["status"] == "completed"]
    return {
        "n": len(rows),
        "completed": len(complete),
        **{
            key: sum(r["evaluation"][key] for r in rows) / len(rows)
            for key in ("component_accuracy", "fault_type_accuracy", "joint_accuracy")
        },
        "usage_complete": all(r["metrics"]["usage_complete"] for r in rows),
        "totals": {
            key: sum(r["metrics"][key] for r in rows)
            for key in ("elapsed_seconds", "tokens", "model_calls", "tool_calls")
        },
    }


def compare(before, after):
    if [r["case_id"] for r in before] != [r["case_id"] for r in after]:
        raise ValueError("Paired cases must match, including failures")
    old, new = summary(before), summary(after)
    return {
        "baseline": old,
        "candidate": new,
        "joint_accuracy_delta": new["joint_accuracy"] - old["joint_accuracy"],
        "saving_fraction": {
            key: 1 - new["totals"][key] / old["totals"][key] if old["totals"][key] else None
            for key in old["totals"]
        },
        "all_reports_complete": old["completed"] == new["completed"] == len(before),
        "scope": "same accumulation cases replay; not held-out transfer or causal proof",
    }


def score_run(evaluator, service, result):
    case = result["config"]["case_id"]
    try:
        return evaluator.evaluate(
            case, result.get("report"), service.events.session_events(result["id"])
        )
    except KeyError:
        # 官方部分milestone缺description；过程分不可用，最终答案仍按原exact-match计分。
        reference = evaluator.reference(case)
        report = result.get("report") or {}
        component = int(report.get("component") == reference["fault_object"])
        fault_type = int(report.get("fault_type") == reference["root_cause"])
        return {
            "component_accuracy": component,
            "fault_type_accuracy": fault_type,
            "joint_accuracy": component * fault_type,
            "process": None,
            "process_evaluation_error": "official_annotation_missing_field",
        }


async def review(*args, **kwargs):
    raise RuntimeError("Skill evolution has been removed")


async def run_trial(*args, **kwargs):
    raise RuntimeError("Skill evolution has been removed; historical experiments cannot resume")


if __name__ == "__main__":
    raise SystemExit("Skill 进化已移除；仅保留历史结果统计函数。")
